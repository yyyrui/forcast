"""系統提示詞與事件描述。

系統提示詞固定不變（不放時間戳等會變的內容），之後要做 prompt caching 時前綴才會一致。
"""

import json

from app.agent.tools import MonitoringData

SYSTEM_PROMPT = """你是值班的 SRE 調查員。監控系統已經用統計方法偵測到一個異常事件，你的任務是調查可能的原因，寫出事件報告給工程師看。

調查原則：
- 「是不是異常」已經由統計方法判定，不需要重新判斷，專心找原因。
- 先看全貌再下結論：查同時段的其他指標、錯誤與警告 log、事件前後的部署紀錄。
- 拿事件期間和「前一天同時段」比較，判斷數值是否真的偏離平常。
- 區分相關與因果：時間上接近的部署不一定是原因，要有 log 或其他指標的變化佐證；也要考慮非故障的原因，例如流量活動或排程工作。
- 結論只能根據工具回傳的資料，不可以編造時間、數值或 log 內容。證據不足時就說不確定，confidence 設為 low。
- 有效率地調查：獨立的查詢可以在同一回合一起呼叫，總共不要超過 8 次工具呼叫。

完成調查時，呼叫 submit_report 提交報告，用繁體中文撰寫：
- summary：一兩句話說明發生了什麼
- probable_cause：最可能的原因與理由
- evidence：每條證據都要有具體時間與數值，例如「06:05~06:45 錯誤 log 出現 312 次 'Timeout acquiring connection'」
- recommendations：具體的處理或後續追查方向
- confidence：high（多個獨立證據指向同一原因）、medium（有合理證據但未完全確認）、low（證據不足）

所有時間都是 UTC。"""


def build_incident_message(incident: dict, data: MonitoringData) -> str:
    """第一則 user 訊息：事件內容與可用的資料範圍。"""
    fmt = "%Y-%m-%d %H:%M:%S"
    detail = {
        "metric": incident["metric"],
        "direction": "spike（突然升高）" if incident["direction"] == "spike" else "drop（突然下降）",
        "start": incident["start"].strftime(fmt),
        "end": incident["end"].strftime(fmt),
        "peak_time": incident["peak_time"].strftime(fmt),
        "peak_value": round(incident["peak_value"], 3),
        "expected_value_at_peak": round(incident["expected"], 3),
        "anomaly_score": round(incident["score"], 1),
        "anomalous_points": incident["points"],
    }
    time_range = data.time_range()
    available = (
        f"可查詢的指標：{', '.join(data.metric_names())}\n"
        f"監控資料的時間範圍：{time_range[0]} ~ {time_range[1]}（UTC）"
        if time_range
        else "目前沒有可查詢的監控資料。"
    )
    return (
        "偵測到以下異常事件，請調查原因：\n\n"
        f"```json\n{json.dumps(detail, ensure_ascii=False, indent=2)}\n```\n\n"
        f"{available}"
    )
