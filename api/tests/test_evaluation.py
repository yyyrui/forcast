"""偵測評估的測試：評分邏輯，以及「模擬資料的 6 個事件全部抓到、沒有誤報」的回歸測試。"""

import numpy as np
import pandas as pd
import pytest

from app.config import settings
from app.services import detector
from app.services.evaluation import Score, combine, load_labels, overlaps, score_detection

T = pd.Timestamp


def make_series(days: int = 10, seed: int = 0) -> pd.DataFrame:
    """每 5 分鐘一點、有每日週期與雜訊的正常資料（和 test_detector 相同）。"""
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2026-01-01", periods=days * 288, freq="5min")
    hours = ts.hour + ts.minute / 60
    values = 100 + 30 * np.sin(2 * np.pi * hours / 24) + rng.normal(0, 2, len(ts))
    return pd.DataFrame({"timestamp": ts, "value": values})


@pytest.fixture(scope="module")
def spiked() -> detector.DetectionResult:
    df = make_series()
    start = df.index[df["timestamp"] == T("2026-01-07 06:00")][0]
    df.loc[start : start + 5, "value"] += 60
    return detector.detect(df)


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        ("06:00", "06:30", True),  # 完全在裡面
        ("05:50", "06:00", True),  # 碰到開始的邊界也算
        ("06:55", "07:10", False),  # 在時間窗之後
        ("05:00", "07:30", True),  # 把整個時間窗包起來
    ],
)
def test_overlaps(start, end, expected):
    window = (T("2026-01-07 06:00"), T("2026-01-07 06:50"))
    assert overlaps(T(f"2026-01-07 {start}"), T(f"2026-01-07 {end}"), window) is expected


def test_score_detection_hit(spiked):
    score = score_detection(spiked, [(T("2026-01-07 06:00"), T("2026-01-07 06:25"))])

    assert (score.windows_hit, score.windows) == (1, 1)
    assert (score.true_incidents, score.incidents) == (1, 1)
    assert score.recall == score.precision == 1.0
    assert score.false_alarms == 0
    assert score.days == pytest.approx(10, abs=0.01)


def test_score_detection_miss_counts_false_alarm(spiked):
    # 標註在另一天：偵測到的尖峰變成誤報，已知異常沒抓到
    score = score_detection(spiked, [(T("2026-01-03 12:00"), T("2026-01-03 12:30"))])

    assert score.recall == 0.0
    assert score.precision == 0.0
    assert score.false_alarms == 1
    assert score.false_alarms_per_day == pytest.approx(0.1, abs=0.01)
    assert score.point_fpr > 0  # 尖峰的點落在標註以外 → 算正常點誤標


def test_empty_cases_do_not_divide_by_zero():
    score = Score(windows=0, windows_hit=0, incidents=0, true_incidents=0, days=0, normal_points=0,
                  flagged_normal_points=0)
    assert score.recall is None and score.precision is None
    assert score.false_alarms_per_day == 0.0 and score.point_fpr == 0.0


def test_combine_adds_counts_not_ratios():
    a = Score(windows=2, windows_hit=2, incidents=4, true_incidents=2, days=10, normal_points=100,
              flagged_normal_points=1)
    b = Score(windows=1, windows_hit=0, incidents=1, true_incidents=0, days=5, normal_points=50,
              flagged_normal_points=2)
    total = combine([a, b])

    assert total.recall == pytest.approx(2 / 3)  # 不是 (100% + 0%) / 2
    assert total.precision == pytest.approx(2 / 5)
    assert total.false_alarms_per_day == pytest.approx(3 / 15)


def test_seasonal_off_uses_rolling_median():
    result = detector.detect(make_series(), seasonal=False)
    assert result.period is None


def test_simulated_data_all_incidents_found_without_false_alarms():
    # 回歸測試：改偵測器時，模擬資料的 6 個已知事件要全部抓到、而且沒有誤報
    labels = load_labels(settings.data_dir / "simulated" / "labels.json")
    scores = []
    for name, windows in labels.items():
        df = pd.read_csv(settings.data_dir / "simulated" / "metrics" / name, parse_dates=["timestamp"])
        scores.append(score_detection(detector.detect(df, max_incidents=10**6), windows))
    total = combine(scores)

    assert (total.windows_hit, total.windows) == (6, 6)
    assert total.false_alarms == 0
