"""偵測結果的評估：對照已知的異常時間窗，算 recall、precision 與誤報。

以「事件」為單位，因為值班的人收到的是事件通知，不是一個個資料點：
- recall：已知異常（時間窗）裡，有幾個被至少一個偵測事件碰到
- precision：偵測到的事件裡，有幾個和某個已知異常時間窗重疊
- 誤報（每條指標每天）：沒有碰到任何已知異常的事件，除以所有序列天數的總和
- 正常點誤標率：已知異常時間窗以外的資料點，被標成異常的比例。
  門檻的統計意義在這一層：殘差若接近常態，|z| > 4 只有約 0.006% 的點會超過

這是簡化的評分方式，不是 NAB 官方計分（官方會依偵測時間的早晚給不同分數）。
"""

import json
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from app.services.detector import DetectionResult

Window = tuple[pd.Timestamp, pd.Timestamp]


def load_labels(path: Path) -> dict[str, list[Window]]:
    """讀標註檔：{"檔名.csv": [["開始", "結束"], ...]}，NAB 與模擬資料用同一種格式。"""
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {name: [(pd.Timestamp(a), pd.Timestamp(b)) for a, b in windows] for name, windows in raw.items()}


def overlaps(start: pd.Timestamp, end: pd.Timestamp, window: Window) -> bool:
    """事件 [start, end] 和時間窗有任何重疊（碰到邊界也算）。"""
    return start <= window[1] and end >= window[0]


@dataclass
class Score:
    windows: int  # 已知異常數
    windows_hit: int  # 其中被偵測到的
    incidents: int  # 偵測到的事件數
    true_incidents: int  # 其中和已知異常重疊的
    days: float  # 資料涵蓋幾天
    normal_points: int  # 已知異常以外的資料點數
    flagged_normal_points: int  # 其中被標成異常的

    @property
    def recall(self) -> float | None:
        return self.windows_hit / self.windows if self.windows else None

    @property
    def precision(self) -> float | None:
        return self.true_incidents / self.incidents if self.incidents else None

    @property
    def false_alarms(self) -> int:
        return self.incidents - self.true_incidents

    @property
    def false_alarms_per_day(self) -> float:
        return self.false_alarms / self.days if self.days else 0.0

    @property
    def point_fpr(self) -> float:
        return self.flagged_normal_points / self.normal_points if self.normal_points else 0.0


def score_detection(result: DetectionResult, windows: list[Window]) -> Score:
    """一條序列的偵測結果 vs 它的已知異常。"""
    incidents = result.incidents
    ts = result.points["timestamp"]

    in_window = pd.Series(False, index=result.points.index)
    for start, end in windows:
        in_window |= ts.between(start, end)
    normal = ~in_window

    return Score(
        windows=len(windows),
        windows_hit=sum(any(overlaps(i.start, i.end, w) for i in incidents) for w in windows),
        incidents=len(incidents),
        true_incidents=sum(any(overlaps(i.start, i.end, w) for w in windows) for i in incidents),
        days=(ts.iloc[-1] - ts.iloc[0]) / pd.Timedelta(days=1),
        normal_points=int(normal.sum()),
        flagged_normal_points=int((result.points["is_anomaly"] & normal).sum()),
    )


def combine(scores: list[Score]) -> Score:
    """把多條序列的結果加總成一個資料集的結果（各項計數相加，不是平均比例）。"""
    return Score(
        windows=sum(s.windows for s in scores),
        windows_hit=sum(s.windows_hit for s in scores),
        incidents=sum(s.incidents for s in scores),
        true_incidents=sum(s.true_incidents for s in scores),
        days=sum(s.days for s in scores),
        normal_points=sum(s.normal_points for s in scores),
        flagged_normal_points=sum(s.flagged_normal_points for s in scores),
    )
