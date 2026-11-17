"""下載 NAB（Numenta Anomaly Benchmark）的 AWS CloudWatch 指標與已知異常標籤。

NAB 是公開的異常偵測基準資料集：https://github.com/numenta/NAB
它的授權是 AGPL-3.0，和本專案（MIT）不同，所以資料不放進 Git，
需要時用這個腳本下載到 data/nab/（已在 .gitignore 排除）。

下載後可以直接在前端上傳 data/nab/*.csv（欄位 timestamp、value），
用 data/nab/labels.json 對照偵測結果是否抓到已知異常。

執行：python scripts/download_nab.py
"""

import json
import urllib.request
from pathlib import Path

BASE = "https://raw.githubusercontent.com/numenta/NAB/master"
FILES = [
    "ec2_cpu_utilization_5f5533.csv",
    "ec2_cpu_utilization_825cc2.csv",
    "ec2_cpu_utilization_ac20cd.csv",
    "elb_request_count_8c0756.csv",
    "rds_cpu_utilization_cc0c53.csv",
]
OUT = Path(__file__).resolve().parent.parent / "data" / "nab"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        url = f"{BASE}/data/realAWSCloudwatch/{name}"
        urllib.request.urlretrieve(url, OUT / name)
        print("已下載", name)

    # 已知異常的時間窗，只保留我們下載的檔案
    with urllib.request.urlopen(f"{BASE}/labels/combined_windows.json") as resp:
        windows = json.load(resp)
    labels = {name: windows[f"realAWSCloudwatch/{name}"] for name in FILES}
    (OUT / "labels.json").write_text(json.dumps(labels, indent=2) + "\n")
    print("已寫入 labels.json")


if __name__ == "__main__":
    main()
