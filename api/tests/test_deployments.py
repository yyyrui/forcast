"""規則式部署關聯的測試。"""

from datetime import UTC, datetime

import pandas as pd
import pytest

from app.config import settings
from app.services import detector
from app.services.deployments import get_deployments, load_deployments, related_deployment

DEPLOYMENTS = [
    {"timestamp": "2026-10-06 05:40:00", "service": "worker", "version": "v1", "description": "較早的部署"},
    {"timestamp": "2026-10-06 06:00:00", "service": "api", "version": "v2", "description": "連線池 50 -> 10"},
]


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        ("06:05", ("v2", 5.0)),  # 5 分鐘前有部署
        ("06:00", ("v2", 0.0)),  # 部署當下開始異常也算
        ("06:15", ("v2", 15.0)),  # 剛好 15 分鐘：邊界算在內
        ("06:16", None),  # 超過 15 分鐘就不標
        ("05:30", None),  # 異常在部署之前：部署不可能是原因
    ],
)
def test_related_deployment_window(start, expected):
    found = related_deployment(DEPLOYMENTS, pd.Timestamp(f"2026-10-06 {start}"))
    if expected is None:
        assert found is None
    else:
        assert (found["version"], found["minutes_after_deploy"]) == expected


def test_picks_the_latest_deployment_in_window():
    # 06:00 與 06:08 都在 06:10 的前 15 分鐘內：標出離事件最近的 06:08
    deployments = [*DEPLOYMENTS, {"timestamp": "2026-10-06 06:08:00", "service": "frontend", "version": "v3"}]
    found = related_deployment(deployments, pd.Timestamp("2026-10-06 06:10"))
    assert (found["service"], found["minutes_after_deploy"]) == ("frontend", 2.0)


def test_accepts_timezone_aware_start():
    # MongoDB 讀回來的時間帶 UTC 時區，要和部署紀錄（不帶時區的 UTC）比得起來
    found = related_deployment(DEPLOYMENTS, datetime(2026, 10, 6, 6, 5, tzinfo=UTC))
    assert found["version"] == "v2"
    assert found["timestamp"] == datetime(2026, 10, 6, 6, 0, tzinfo=UTC)


def test_missing_file_means_no_deployments(tmp_path):
    assert load_deployments(tmp_path / "nope.json") == []


def test_simulated_incidents_are_linked_correctly():
    """模擬資料的三個事件：只有 A（部署 api v2.3.0 後 5 分鐘）要標出部署。
    B（排程作業）與 C（行銷推播）前面沒有部署；兩筆「部署後沒出事」的正常部署也不能被標上。"""
    found = {}
    for metric in ["latency_p95_ms", "cpu_utilization"]:
        df = pd.read_csv(settings.data_dir / "simulated" / "metrics" / f"{metric}.csv", parse_dates=["timestamp"])
        for inc in detector.detect(df).incidents:
            d = related_deployment(get_deployments(), inc.start)
            found[(metric, inc.start.strftime("%m-%d %H:%M"))] = d and (d["version"], d["minutes_after_deploy"])

    assert found == {
        ("latency_p95_ms", "10-05 12:00"): None,  # C：行銷推播
        ("latency_p95_ms", "10-06 06:05"): ("v2.3.0", 5.0),  # A：部署造成
        ("cpu_utilization", "10-05 12:00"): None,  # C
        ("cpu_utilization", "10-07 03:10"): None,  # B：排程作業
    }
