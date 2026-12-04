"""系統提示詞與事件描述。

系統提示詞固定不變（不放時間戳等會變的內容），之後要做 prompt caching 時前綴才會一致。
RAG 開啟時在後面接上 RAG_GUIDANCE：兩種模式各自都是固定字串，一樣可以快取。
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

RAG_GUIDANCE = """

知識庫（runbook）：
- search_runbooks 可以搜尋團隊的維運手冊，內容是各類問題的症狀、常見原因、確認步驟與處理方式。
- 看到錯誤或警告 log、或心中有懷疑的原因時，用 log 的錯誤訊息原文或現象描述去搜尋。
- runbook 是通用手冊，不是這次事件的證據：原因仍然要由指標、log、部署紀錄證明，evidence 不可以引用 runbook 的內容。
- 用 runbook 的確認步驟檢查你的推論有沒有漏掉什麼，recommendations 參考它的處理方式。
- references 填你實際查到、而且報告有參考到的 runbook id；沒有參考就給空陣列。"""


def build_system_prompt(rag_enabled: bool) -> str:
    return SYSTEM_PROMPT + RAG_GUIDANCE if rag_enabled else SYSTEM_PROMPT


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
        f"可查詢的指標：{', '.join(data.metric_names())}\n監控資料的時間範圍：{time_range[0]} ~ {time_range[1]}（UTC）"
        if time_range
        else "目前沒有可查詢的監控資料。"
    )
    if incident["metric"] not in data.metric_names():
        # 即時事件（Prometheus）：指標與 log 工具只有模擬資料，先講清楚，免得 LLM 把「查不到」當成證據
        available += (
            "\n\n注意：這個事件來自即時監控（Prometheus），get_metrics 與 search_logs 只有上面範圍的模擬資料，"
            "查不到這個事件的時段；list_deployments 是 K8s 上的真實部署紀錄。"
            "請以部署紀錄和事件本身的數據為主要依據，並在報告裡說明證據有限。"
        )
    return (
        "偵測到以下異常事件，請調查原因：\n\n"
        f"```json\n{json.dumps(detail, ensure_ascii=False, indent=2)}\n```\n\n"
        f"{available}"
    )
