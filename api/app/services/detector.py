"""異常偵測：STL 分解 + 殘差的 robust z-score。

設計原則：「是不是異常」由統計方法決定，LLM agent 只負責調查原因。
統計方法結果可重現、門檻說得清楚；LLM 判斷異常不穩定，也講不出依據。

做法：
1. 把資料整理成等間隔（例如每 5 分鐘一點），缺的點用內插補上
2. STL 把序列拆成 趨勢 + 季節性（每日週期）+ 殘差；趨勢 + 季節性 = 「正常該有的值」
3. 殘差用 median / MAD 標準化成 robust z-score（不會被異常值本身拉偏）
4. |score| 超過門檻的點標為異常；時間上相鄰的異常點合併成一個「事件」

這是「換應用時主要改這裡」的檔案。對外只有 `detect()`，API 層不知道內部用什麼方法。
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd
from statsmodels.tsa.seasonal import STL

METHOD_NAME = "STL + robust z-score"

# 以下參數用 data/simulated（6 個已知事件）與 NAB（8 個已知異常）掃描比較後選定：
#   seasonal=7（預設）  模擬資料誤報 34 個，每條序列 STL 要 11 秒
#   seasonal=31 + jump  模擬資料 6/6 抓到、0 誤報，NAB 8/8 抓到，每條序列 0.6 秒
DEFAULT_THRESHOLD = 4.0
# 季節平滑視窗（奇數，單位是「週期數」）：越大季節性越平滑，
# 某一天的事件比較不會被「學進」季節性，造成隔天同時段的假異常
STL_SEASONAL = 31
MIN_INCIDENT_POINTS = 2  # 事件至少要有 2 個異常點（5 分鐘資料 = 10 分鐘），過濾單點雜訊
MERGE_GAP_POINTS = 3  # 兩個異常點之間隔不超過 3 個間隔，就算同一個事件
MAX_INCIDENTS = 10  # 每次偵測最多回報幾個事件：每個事件都會觸發 agent（要花 LLM 費用）
# 即時資料（Prometheus）：用「過去 20 個點」的中位數當正常值，30 秒一點 = 過去 10 分鐘
LIVE_WINDOW = 20


@dataclass
class Incident:
    start: pd.Timestamp
    end: pd.Timestamp
    peak_time: pd.Timestamp
    peak_value: float
    expected: float  # 峰值那個時間點「正常該有的值」
    score: float  # 峰值的 robust z-score，絕對值越大越異常
    direction: str  # "spike"（突然升高）或 "drop"（突然下降）
    points: int  # 事件包含幾個異常點


@dataclass
class DetectionResult:
    points: pd.DataFrame  # timestamp, value, expected, score, is_anomaly
    incidents: list[Incident]
    step_seconds: int  # 資料間隔
    period: int | None  # 季節週期（幾個點），None 表示資料太短沒用季節性


def _infer_step(ts: pd.Series) -> pd.Timedelta:
    """用相鄰時間差的中位數推斷資料間隔，少數缺漏或抖動不影響。"""
    return ts.diff().dropna().median()


MIN_CYCLES = 4  # 至少幾個完整週期才用 STL


def _season_period(step: pd.Timedelta, n: int) -> int | None:
    """季節週期：小於一天的資料用「一天」，日資料用「一週」。

    週期數太少時 STL 會過度擬合：例如 3 天的 5 分鐘資料，每個時段只有 3 個點可以估季節性，
    殘差幾乎都是 0，MAD 變得極小，一點點偏差就被放大成很高的分數（實測誤報整天）。
    所以至少要 MIN_CYCLES 個週期才用 STL，不夠就退回滾動中位數。
    """
    period = 7 if step >= pd.Timedelta(days=1) else round(pd.Timedelta(days=1) / step)
    return period if period >= 2 and n >= MIN_CYCLES * period else None


def _fit_expected(y: pd.Series, period: int | None) -> pd.Series:
    """估計「正常該有的值」。"""
    if period is None:
        # 資料太短：退回用滾動中位數當「正常值」
        return y.rolling(window=min(25, len(y)), center=True, min_periods=1).median()
    # robust=True：估計趨勢與季節性時降低離群值的權重，異常不會被「學進」正常模式
    # *_jump：LOESS 每隔幾個點才實際計算、中間用內插，速度快約 20 倍，結果幾乎不變
    jump = max(1, period // 20)
    fit = STL(
        y,
        period=period,
        seasonal=STL_SEASONAL,
        robust=True,
        seasonal_jump=jump,
        trend_jump=jump,
        low_pass_jump=jump,
    ).fit()
    return fit.trend + fit.seasonal


def _trailing_score(y: pd.Series, min_scale: float) -> tuple[pd.Series, pd.Series]:
    """即時資料：正常值與正常的波動幅度，都只看「過去」LIVE_WINDOW 個點。

    - 正常值 = 過去 10 分鐘的中位數。不用前後各取一段（centered）：部署壞版本後錯誤率會
      「一直」維持在高點，前後各取一段時高點佔一半以上，中位數跟著變高，整段都偵測不到
    - 波動幅度 = 過去 10 分鐘的 MAD。不用整條序列的 MAD：錯誤率平常一直是 0，整條算出來的
      MAD 很小，壞版本期間 30% ± 3% 的正常抖動也會被放大成異常
    - min_scale：MAD 的下限。錯誤率是 0 的時候 MAD 也是 0，沒有下限會除以 0
    最前面還沒有足夠歷史的點，分數當成 0（不判斷）。
    """
    past = y.shift(1).rolling(window=LIVE_WINDOW, min_periods=LIVE_WINDOW // 2)
    expected = past.median()
    mad = (y.shift(1) - expected).abs().rolling(window=LIVE_WINDOW, min_periods=LIVE_WINDOW // 2).median()
    scale = (1.4826 * mad).clip(lower=min_scale) if min_scale > 0 else 1.4826 * mad
    score = ((y - expected) / scale.replace(0, np.nan)).fillna(0.0)
    return expected.fillna(y), score


def _robust_score(resid: pd.Series, min_scale: float = 0.0) -> pd.Series:
    """robust z-score：用中位數與 MAD（中位數絕對離差）取代平均與標準差，
    不會被異常值本身拉偏。1.4826 讓常態分布下 MAD 換算成標準差。

    min_scale：分母的下限。錯誤率平常一直是 0，MAD 也是 0，沒有下限會除以 0。"""
    center = float(np.median(resid))
    scale = max(1.4826 * float(np.median(np.abs(resid - center))), min_scale)
    if scale == 0:
        scale = float(resid.std()) or 1.0
    return (resid - center) / scale


def detect(
    history: pd.DataFrame,
    threshold: float = DEFAULT_THRESHOLD,
    max_incidents: int = MAX_INCIDENTS,
    *,
    seasonal: bool = True,
    two_pass: bool = True,
    live: bool = False,
    min_scale: float = 0.0,
) -> DetectionResult:
    """偵測異常。

    參數：
        history: 欄位 timestamp（datetime）、value（數字），依時間排序
        threshold: robust z-score 的門檻，越大越嚴格（誤報少、但可能漏抓）
        seasonal: False = 不估季節性，一律用滾動中位數（等於資料少於 4 個週期時的備用方法）
        two_pass: False = 只做一輪，不挖掉異常點重估
    seasonal 與 two_pass 是給 scripts/evaluate.py 比較方法用的，API 一律用預設值。
        live: True = 即時資料（Prometheus）：只有幾小時、沒有每日週期，正常值改用過去一段時間的中位數
        min_scale: robust z-score 分母的下限，見 _robust_score
    """
    step = _infer_step(history["timestamp"])
    # origin="start"：以第一筆的時間為基準切格子，NAB 那種 00:04、00:09 的時間不會被挪動
    y = (
        history.set_index("timestamp")["value"]
        .astype(float)
        .resample(step, origin="start")
        .mean()
        .interpolate(method="linear")
    )

    period = _season_period(step, len(y)) if seasonal and not live else None
    if live:
        expected, score = _trailing_score(y, min_scale)
    else:
        expected = _fit_expected(y, period)
        score = _robust_score(y - expected, min_scale)

    # 第二輪：把第一輪找到的異常點挖掉（用前後內插補上）再估一次「正常值」。
    # 實測只做一輪時，10-06 06:00 的 900ms 尖峰會滲進季節性，讓每一天 06:00 的正常值都被墊高。
    first_pass = score.abs() > threshold
    if two_pass and period is not None and first_pass.any():
        cleaned = y.mask(first_pass).interpolate(method="linear").bfill().ffill()
        expected = _fit_expected(cleaned, period)
        score = _robust_score(y - expected, min_scale)

    points = pd.DataFrame(
        {
            "timestamp": y.index,
            "value": y.to_numpy(),
            "expected": expected.to_numpy(),
            "score": score.to_numpy(),
        }
    )
    points["is_anomaly"] = points["score"].abs() > threshold

    incidents = _group_incidents(points, step)
    # 只留最嚴重的幾個，再依時間排序
    incidents = sorted(incidents, key=lambda i: abs(i.score), reverse=True)[:max_incidents]
    incidents.sort(key=lambda i: i.start)

    return DetectionResult(
        points=points,
        incidents=incidents,
        step_seconds=int(step.total_seconds()),
        period=period,
    )


def _group_incidents(points: pd.DataFrame, step: pd.Timedelta) -> list[Incident]:
    """把時間上相鄰的異常點合併成事件。"""
    anomalies = points[points["is_anomaly"]]
    if anomalies.empty:
        return []

    # 和前一個異常點相隔超過 MERGE_GAP_POINTS 個間隔 → 開始新的一組
    gaps = anomalies["timestamp"].diff() > step * MERGE_GAP_POINTS
    group_ids = gaps.cumsum()

    incidents = []
    for _, group in anomalies.groupby(group_ids):
        if len(group) < MIN_INCIDENT_POINTS:
            continue
        peak = group.loc[group["score"].abs().idxmax()]
        incidents.append(
            Incident(
                start=group["timestamp"].iloc[0],
                end=group["timestamp"].iloc[-1],
                peak_time=peak["timestamp"],
                peak_value=float(peak["value"]),
                expected=float(peak["expected"]),
                score=float(peak["score"]),
                direction="spike" if peak["score"] > 0 else "drop",
                points=len(group),
            )
        )
    return incidents
