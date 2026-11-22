"""評估異常偵測：在 NAB 與模擬資料上算 recall、precision、誤報，結果寫成表格。

執行（在 repo 根目錄）：
    python scripts/download_nab.py   # 第一次要先下載 NAB（AGPL 授權，不放進 Git）
    python scripts/evaluate.py       # 結果寫到 docs/evaluation.md

比較三件事：
1. 門檻：robust z-score 門檻 3～6，看「抓到多少」與「誤報多少」的取捨，說明門檻 4 怎麼來的
2. 方法：兩輪 STL（目前）、一輪 STL、滾動中位數（資料少於 4 天時的備用方法）
3. 資料集：NAB（AWS 真實指標，人工標註）與模擬資料（自己埋的 6 個事件）

評分的定義寫在 api/app/services/evaluation.py。
"""

import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "api"))  # 讓腳本能 import app.*（和 API 用同一份偵測程式）

from app.services import detector  # noqa: E402
from app.services.evaluation import Score, combine, load_labels, score_detection  # noqa: E402

OUT = ROOT / "docs" / "evaluation.md"

# 資料集名稱 → (CSV 所在資料夾, 標註檔)
DATASETS = {
    "NAB": (ROOT / "data" / "nab", ROOT / "data" / "nab" / "labels.json"),
    "模擬資料": (ROOT / "data" / "simulated" / "metrics", ROOT / "data" / "simulated" / "labels.json"),
}
METHODS = {
    "兩輪 STL（目前）": {},
    "一輪 STL": {"two_pass": False},
    "滾動中位數（不估季節性）": {"seasonal": False},
}
CURRENT = "兩輪 STL（目前）"
THRESHOLDS = [3.0, 3.5, 4.0, 5.0, 6.0]

_cache: dict[tuple, Score] = {}


def evaluate(dataset: str, method: str, threshold: float) -> Score:
    """對一個資料集的每條序列跑偵測、評分，再加總。同樣的組合只算一次。"""
    key = (dataset, method, threshold)
    if key not in _cache:
        csv_dir, labels_path = DATASETS[dataset]
        scores = []
        for name, windows in load_labels(labels_path).items():
            df = pd.read_csv(csv_dir / name, parse_dates=["timestamp"])
            # 評估時不限制事件數：API 只回報最嚴重的 10 個，但那樣會把多出來的誤報藏起來
            result = detector.detect(df, threshold=threshold, max_incidents=10**6, **METHODS[method])
            scores.append(score_detection(result, windows))
        _cache[key] = combine(scores)
    return _cache[key]


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x:.0%}"


def _cells(s: Score) -> str:
    return (
        f"{s.windows_hit}/{s.windows} | {_pct(s.recall)} | {s.true_incidents}/{s.incidents} | "
        f"{_pct(s.precision)} | {s.false_alarms} | {s.false_alarms_per_day:.2f} | {s.point_fpr:.3%}"
    )


HEADER = "抓到的異常 | recall | 正確事件/偵測事件 | precision | 誤報 | 誤報（每條指標每天） | 正常點誤標率"
SEPARATOR = " --- |" * 7


def build_report(datasets: list[str], skipped: list[str], seconds: float) -> str:
    lines = [
        "# 異常偵測評估",
        "",
        f"> 由 `scripts/evaluate.py` 產生（{datetime.now():%Y-%m-%d}，耗時 {seconds:.0f} 秒），請勿手動修改。",
        "",
    ]
    for name in datasets:
        days = evaluate(name, CURRENT, detector.DEFAULT_THRESHOLD).days
        lines.append(f"- {name}：{len(load_labels(DATASETS[name][1]))} 條序列，共 {days:.0f} 天")
    for name in skipped:
        lines.append(f"- {name}：找不到資料，略過（先執行 `python scripts/download_nab.py`）")

    lines += [
        "",
        f"## 1. 目前的方法（兩輪 STL，門檻 {detector.DEFAULT_THRESHOLD:g}）",
        "",
        f"| 資料集 | {HEADER} |",
        f"| --- |{SEPARATOR}",
    ]
    lines += [f"| {n} | {_cells(evaluate(n, CURRENT, detector.DEFAULT_THRESHOLD))} |" for n in datasets]

    lines += ["", "## 2. 門檻怎麼選（兩輪 STL）", ""]
    for name in datasets:
        lines += [f"**{name}**", "", f"| 門檻 | {HEADER} |", f"| --- |{SEPARATOR}"]
        lines += [f"| {t:g} | {_cells(evaluate(name, CURRENT, t))} |" for t in THRESHOLDS]
        lines.append("")

    lines += [
        f"## 3. 方法比較（門檻 {detector.DEFAULT_THRESHOLD:g}）",
        "",
        f"| 資料集 | 方法 | {HEADER} |",
        f"| --- | --- |{SEPARATOR}",
    ]
    for name in datasets:
        lines += [
            f"| {name} | {m} | {_cells(evaluate(name, m, detector.DEFAULT_THRESHOLD))} |" for m in METHODS
        ]

    lines += [
        "",
        "## 定義",
        "",
        "- **抓到的異常 / recall**：已知異常時間窗裡，有幾個被至少一個偵測事件碰到",
        "- **正確事件 / precision**：偵測到的事件裡，有幾個和某個已知異常時間窗重疊",
        "- **誤報**：沒有碰到任何已知異常的事件；「每條指標每天」是除以所有序列天數的總和",
        "- **正常點誤標率**：已知異常時間窗以外的資料點，被標成異常的比例",
        "- 評估時不限制每次偵測的事件數（API 只回報最嚴重的 10 個）",
        "- 這是簡化的評分方式，不是 NAB 官方計分（官方會依偵測時間的早晚給不同分數）",
        "- NAB 的標註時間窗很寬（約 16 小時），模擬資料的時間窗就是事件本身（20～40 分鐘）",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    started = time.monotonic()
    datasets = [n for n, (_, labels) in DATASETS.items() if labels.exists()]
    skipped = [n for n in DATASETS if n not in datasets]
    for name in datasets:  # 先把所有組合算完，報告裡的耗時才準
        for method in METHODS:
            evaluate(name, method, detector.DEFAULT_THRESHOLD)
        for threshold in THRESHOLDS:
            evaluate(name, CURRENT, threshold)
            print(f"{name} 門檻 {threshold:g} 完成", flush=True)

    report = build_report(datasets, skipped, time.monotonic() - started)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(report, encoding="utf-8", newline="\n")  # Windows 上也寫 LF，和 .gitattributes 一致
    print(report)
    print(f"已寫入 {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
