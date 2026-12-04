"""從 Prometheus 查即時指標，當成偵測器的另一個資料來源（另一個是上傳 CSV）。

Prometheus 每 15 秒抓一次 demo-app 的 /metrics，存的是「累計請求數」這種一直往上加的計數器。
要變成「每個時間點的錯誤率」，靠 PromQL 的 rate()：算最近 1 分鐘每秒增加多少。

查詢用 /api/v1/query_range：給起訖時間與間隔，回傳一條時間序列。
"""

import json
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pandas as pd

LOOKBACK = timedelta(hours=3)  # 每次偵測查最近 3 小時
STEP_SECONDS = 30  # 每 30 秒一個點，3 小時 = 360 個點
TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class LiveMetric:
    promql: str
    description: str
    # 「最小有意義的變化」：分數 = 偏離量 / max(MAD, min_scale)。
    # 錯誤率平常是 0，MAD 也是 0，沒有下限的話一點點錯誤就會變成無限大的分數
    min_scale: float


# 只看升高：錯誤率、回應時間都是越高越糟；回滾後「降回正常」不該算成異常
METRICS: dict[str, LiveMetric] = {
    "demo_app_error_rate": LiveMetric(
        # or vector(0)：還沒有任何 500 時，5xx 這條序列不存在，查出來是空的；補 0 才算得出 0% 錯誤率
        promql=(
            '(sum(rate(http_requests_total{handler="/orders",status="5xx"}[1m])) or vector(0))'
            ' / sum(rate(http_requests_total{handler="/orders"}[1m]))'
        ),
        description="demo-app /orders 的錯誤率（5xx 佔全部請求的比例）",
        min_scale=0.01,  # 錯誤率至少變動 1 個百分點才有意義；門檻 4 ≈ 升高 4 個百分點
    ),
    "demo_app_latency_p95_ms": LiveMetric(
        promql="1000 * histogram_quantile(0.95, sum by (le) (rate(http_request_duration_highr_seconds_bucket[1m])))",
        description="demo-app 回應時間的第 95 百分位（毫秒）",
        min_scale=20.0,  # 20 毫秒以內的波動不算；門檻 4 ≈ 升高 80 毫秒
    ),
}

# 測試時換成假的，不用真的連 Prometheus：(url) → 回應內容
Fetcher = Callable[[str], bytes]


class PrometheusError(Exception):
    pass


def _fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as res:
        return res.read()


def query_range(
    base_url: str,
    metric: str,
    end: datetime | None = None,
    fetch: Fetcher = _fetch,
) -> pd.DataFrame:
    """查最近 LOOKBACK 的資料，回傳 timestamp（不帶時區的 UTC）、value 兩欄，和上傳 CSV 的格式一樣。"""
    end = end or datetime.now(UTC)
    params = urllib.parse.urlencode(
        {
            "query": METRICS[metric].promql,
            "start": (end - LOOKBACK).timestamp(),
            "end": end.timestamp(),
            "step": STEP_SECONDS,
        }
    )
    try:
        body = json.loads(fetch(f"{base_url.rstrip('/')}/api/v1/query_range?{params}"))
    except (OSError, ValueError) as exc:  # 連不上、逾時、回應不是 JSON
        raise PrometheusError(f"無法查詢 Prometheus：{exc}") from exc
    if body.get("status") != "success":
        raise PrometheusError(f"Prometheus 查詢失敗：{body.get('error', body)}")

    result = body["data"]["result"]
    if not result:
        raise PrometheusError("Prometheus 沒有資料：demo-app 沒有流量，或剛啟動還沒抓到指標")
    # 回傳格式：[[unix 秒數, "數值字串"], ...]；沒有請求的時段（0/0）會是 NaN，跳過
    rows = [(float(ts), float(v)) for ts, v in result[0]["values"] if v not in ("NaN", "+Inf", "-Inf")]
    df = pd.DataFrame(rows, columns=["timestamp", "value"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="s")  # unix 秒數就是 UTC
    return df
