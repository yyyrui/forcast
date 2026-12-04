"""異常偵測的測試：用合成資料，事先知道異常在哪裡。"""

import numpy as np
import pandas as pd
import pytest

from app.services import detector


def make_series(days: int = 10, seed: int = 0) -> pd.DataFrame:
    """每 5 分鐘一點、有每日週期與雜訊的正常資料。"""
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2026-01-01", periods=days * 288, freq="5min")
    hours = ts.hour + ts.minute / 60
    values = 100 + 30 * np.sin(2 * np.pi * hours / 24) + rng.normal(0, 2, len(ts))
    return pd.DataFrame({"timestamp": ts, "value": values})


def inject(df: pd.DataFrame, start: str, points: int, delta: float) -> pd.DataFrame:
    df = df.copy()
    idx = df.index[df["timestamp"] == pd.Timestamp(start)][0]
    df.loc[idx : idx + points - 1, "value"] += delta
    return df


def test_detects_injected_spike():
    df = inject(make_series(), "2026-01-07 06:00", points=6, delta=60)
    result = detector.detect(df)

    assert result.period == 288  # 5 分鐘資料 → 每日週期 288 點
    assert len(result.incidents) == 1
    inc = result.incidents[0]
    assert inc.direction == "spike"
    assert pd.Timestamp("2026-01-07 06:00") <= inc.peak_time <= pd.Timestamp("2026-01-07 06:25")
    assert inc.peak_value > inc.expected


def test_detects_drop():
    df = inject(make_series(), "2026-01-05 12:00", points=4, delta=-50)
    result = detector.detect(df)

    assert [i.direction for i in result.incidents] == ["drop"]


def test_clean_data_has_no_incidents():
    result = detector.detect(make_series(seed=1))
    assert result.incidents == []


def test_single_point_noise_is_not_an_incident():
    # 只有 1 個點超標：視為雜訊，不成立事件（每個事件都會觸發 agent，要花錢）
    df = inject(make_series(), "2026-01-06 03:00", points=1, delta=60)
    assert detector.detect(df).incidents == []


def test_short_data_falls_back_without_stl():
    # 少於 4 個週期不用 STL（會過度擬合），改用滾動中位數，也要能正常回傳
    df = inject(make_series(days=2), "2026-01-02 06:00", points=5, delta=80)
    result = detector.detect(df)

    assert result.period is None
    assert len(result.incidents) >= 1


def test_points_cover_whole_series():
    df = make_series()
    result = detector.detect(df)
    assert len(result.points) == len(df)
    assert set(result.points.columns) == {"timestamp", "value", "expected", "score", "is_anomaly"}


@pytest.mark.parametrize("threshold", [3.0, 6.0])
def test_higher_threshold_is_stricter(threshold):
    df = inject(make_series(), "2026-01-07 06:00", points=6, delta=60)
    loose = detector.detect(df, threshold=3.0).points["is_anomaly"].sum()
    current = detector.detect(df, threshold=threshold).points["is_anomaly"].sum()
    assert current <= loose


# ---------- 即時資料（Prometheus）：只有幾小時、沒有每日週期 ----------


def make_error_rate(bad_from: int | None = 300, seed: int = 0) -> pd.DataFrame:
    """每 30 秒一點、3 小時的錯誤率：平常幾乎是 0；bad_from 之後部署壞版本，一直維持在 30% 左右。"""
    rng = np.random.default_rng(seed)
    n = 360
    values = np.zeros(n)
    values[rng.random(n) < 0.05] = 0.004  # 偶爾一兩個錯誤
    if bad_from is not None:
        values[bad_from:] = 0.3 + rng.normal(0, 0.03, n - bad_from)
    ts = pd.date_range("2026-12-04 00:00", periods=n, freq="30s")
    return pd.DataFrame({"timestamp": ts, "value": values})


@pytest.mark.parametrize("seed", range(3))
def test_live_detects_sustained_error_rate_once(seed):
    result = detector.detect(make_error_rate(seed=seed), live=True, min_scale=0.01)
    # 壞版本之後錯誤率一直很高：只算一個事件，開始時間就是部署的時間點
    assert len(result.incidents) == 1
    incident = result.incidents[0]
    assert incident.start == pd.Timestamp("2026-12-04 02:30")
    assert incident.direction == "spike"


def test_live_quiet_series_has_no_incidents():
    # 錯誤率一直接近 0：MAD 是 0，靠 min_scale 才不會把 0.4% 的零星錯誤當成異常
    result = detector.detect(make_error_rate(bad_from=None), live=True, min_scale=0.01)
    assert result.incidents == []
