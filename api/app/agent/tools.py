"""agent 可以呼叫的工具。

資料來源：
- 指標、log：data/simulated/ 底下的模擬監控資料
- 部署紀錄：和規則式部署關聯同一個來源。在 K8s 裡讀 demo-app 的真實版本歷史，docker compose 時讀模擬資料
換成真實環境時，只要把這裡的函式改成查 Prometheus、Loki 等，agent 其他部分不用改。

設計重點：工具回傳的內容會整段送進 LLM，每個 token 都要錢，所以
- 指標：降採樣成最多 36 段，附上「前一天同時段」當比較基準
- log：數字換成 <n> 後依訊息樣式分組計數，100 筆同樣的錯誤只佔一行
- 時間窗最多 48 小時，避免 agent 一次把所有資料拉進來
- runbook：一次只回傳最相關的 3 段，每段最多 600 字

RAG：search_runbooks 讓 agent 搜尋團隊的維運手冊（runbook）。知識庫關閉時（retriever 為 None），
這個工具與報告的 references 欄位都不會出現在給 LLM 的工具清單裡。
"""

import json
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from app.config import settings
from app.rag.retriever import RunbookRetriever
from app.services.deployments import get_deployments, load_deployments

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
MAX_WINDOW = pd.Timedelta(hours=48)
MAX_METRIC_BINS = 36
MAX_LOG_PATTERNS = 20
LEVEL_RANK = {"INFO": 0, "WARN": 1, "ERROR": 2}
RUNBOOK_TOP_K = 3
MAX_RUNBOOK_CHARS = 600

SUBMIT_REPORT = "submit_report"
SEARCH_RUNBOOKS = "search_runbooks"


class ToolError(ValueError):
    """工具參數錯誤。訊息會以 is_error 的 tool_result 回給 LLM，讓它自己修正後重試。"""


class MonitoringData:
    """監控系統：指標、log（模擬資料）與部署紀錄。"""

    def __init__(self, data_dir: Path, deployment_source: Callable[[], list[dict]] | None = None) -> None:
        base = data_dir / "simulated"
        self.metrics: dict[str, pd.Series] = {}
        for path in sorted((base / "metrics").glob("*.csv")):
            df = pd.read_csv(path, parse_dates=["timestamp"])
            self.metrics[path.stem] = df.set_index("timestamp")["value"]

        log_path = base / "logs" / "app.log"
        if log_path.exists():
            self.logs = pd.read_json(log_path, lines=True, convert_dates=False)
            self.logs["timestamp"] = pd.to_datetime(self.logs["timestamp"])
        else:
            self.logs = pd.DataFrame(columns=["timestamp", "level", "service", "message"])

        self._simulated_deployments = load_deployments(base / "deployments.json")
        # deployment_source：每次查詢都重新讀（K8s 上剛部署的版本才看得到）；沒給就用模擬資料
        self._deployment_source = deployment_source

    @property
    def deployments(self) -> list[dict]:
        if self._deployment_source is None:
            return self._simulated_deployments
        return self._deployment_source()

    def metric_names(self) -> list[str]:
        return list(self.metrics)

    def time_range(self) -> tuple[str, str] | None:
        if not self.metrics:
            return None
        first = min(s.index.min() for s in self.metrics.values())
        last = max(s.index.max() for s in self.metrics.values())
        return first.strftime(TIME_FORMAT), last.strftime(TIME_FORMAT)


@lru_cache
def get_monitoring_data() -> MonitoringData:
    # get_deployments：和規則式部署關聯同一個來源，agent 和規則看到的部署紀錄一定一致
    return MonitoringData(settings.data_dir, get_deployments)


def _parse_window(start: str, end: str) -> tuple[pd.Timestamp, pd.Timestamp]:
    try:
        t0, t1 = pd.Timestamp(start), pd.Timestamp(end)
    except ValueError as exc:
        raise ToolError(f"時間格式錯誤，請用 YYYY-MM-DD HH:MM:SS：{exc}") from exc
    if t0.tzinfo is not None:  # 帶時區的話換成 UTC 再去掉時區，和資料一致
        t0 = t0.tz_convert("UTC").tz_localize(None)
    if t1.tzinfo is not None:
        t1 = t1.tz_convert("UTC").tz_localize(None)
    if t1 <= t0:
        raise ToolError("end 必須晚於 start")
    if t1 - t0 > MAX_WINDOW:
        raise ToolError("時間窗最多 48 小時，請縮小範圍")
    return t0, t1


def _fmt(ts: pd.Timestamp) -> str:
    return ts.strftime(TIME_FORMAT)


def get_metrics(data: MonitoringData, metric: str, start: str, end: str) -> dict:
    if metric not in data.metrics:
        raise ToolError(f"沒有這個指標：{metric}。可用的指標：{', '.join(data.metric_names())}")
    t0, t1 = _parse_window(start, end)
    series = data.metrics[metric]
    window = series[t0:t1]
    if window.empty:
        return {"metric": metric, "start": start, "end": end, "message": "這個時段沒有資料"}

    # 降採樣：切成最多 36 段，每段給平均與最大值（最大值保留尖峰，平均看整體水位）
    bins = np.array_split(np.arange(len(window)), min(MAX_METRIC_BINS, len(window)))
    points = [
        {
            "time": _fmt(window.index[idx[0]]),
            "mean": round(float(window.iloc[idx].mean()), 3),
            "max": round(float(window.iloc[idx].max()), 3),
        }
        for idx in bins
    ]

    previous = series[t0 - pd.Timedelta(days=1) : t1 - pd.Timedelta(days=1)]
    return {
        "metric": metric,
        "start": _fmt(window.index[0]),
        "end": _fmt(window.index[-1]),
        "stats": {
            "min": round(float(window.min()), 3),
            "max": round(float(window.max()), 3),
            "mean": round(float(window.mean()), 3),
        },
        # 前一天同時段：判斷「現在這個數值算不算高」的基準
        "same_window_previous_day": (
            {"mean": round(float(previous.mean()), 3), "max": round(float(previous.max()), 3)}
            if not previous.empty
            else None
        ),
        "points": points,
    }


def search_logs(data: MonitoringData, start: str, end: str, min_level: str, keyword: str) -> dict:
    t0, t1 = _parse_window(start, end)
    logs = data.logs[(data.logs["timestamp"] >= t0) & (data.logs["timestamp"] <= t1)]
    counts_by_level = logs["level"].value_counts().to_dict()

    logs = logs[logs["level"].map(LEVEL_RANK).fillna(0) >= LEVEL_RANK.get(min_level, 0)]
    if keyword:
        logs = logs[logs["message"].str.contains(keyword, case=False, regex=False)]

    # 數字換成 <n> 當作「訊息樣式」，相同樣式的 log 合併計數
    patterns = logs.assign(pattern=logs["message"].str.replace(r"\d+", "<n>", regex=True))
    groups = []
    for (level, service, pattern), g in patterns.groupby(["level", "service", "pattern"]):
        groups.append(
            {
                "level": level,
                "service": service,
                "count": len(g),
                "first_seen": _fmt(g["timestamp"].min()),
                "last_seen": _fmt(g["timestamp"].max()),
                "example": g["message"].iloc[0],
                "_pattern": pattern,
            }
        )
    groups.sort(key=lambda x: (-LEVEL_RANK.get(x["level"], 0), -x["count"]))
    for g in groups:
        g.pop("_pattern")

    return {
        "start": start,
        "end": end,
        "total_by_level_in_window": counts_by_level,
        "matched": int(len(logs)),
        "patterns": groups[:MAX_LOG_PATTERNS],
        "truncated": len(groups) > MAX_LOG_PATTERNS,
    }


def list_deployments(data: MonitoringData, start: str, end: str) -> dict:
    t0, t1 = _parse_window(start, end)
    found = [d for d in data.deployments if t0 <= pd.Timestamp(d["timestamp"]) <= t1]
    # 依時間排序，最後一筆就是最近的部署（和規則式部署關聯的判斷一致）。
    # K8s 的紀錄是依 revision 排：回滾後舊的 ReplicaSet 會拿到最大的 revision，但時間還是當初建立的時間
    found.sort(key=lambda d: pd.Timestamp(d["timestamp"]))
    return {"start": start, "end": end, "deployments": found}


def search_runbooks(retriever: RunbookRetriever, query: str) -> dict:
    query = query.strip()
    if not query:
        raise ToolError("query 不能是空字串，請用錯誤訊息或現象的關鍵字搜尋")
    hits = retriever.search(query, top_k=RUNBOOK_TOP_K)
    result = {
        "query": query,
        "results": [
            {
                "doc_id": hit.chunk.doc_id,
                "title": hit.chunk.title,
                "section": hit.chunk.section,
                "score": hit.score,
                "text": hit.chunk.text[:MAX_RUNBOOK_CHARS],
            }
            for hit in hits
        ],
    }
    if not hits:
        result["message"] = "知識庫裡沒有相關的 runbook，可以換個關鍵字（英文 log 原文或中文現象）再試一次"
    return result


def tool_definitions(metric_names: list[str], runbook_ids: list[str] | None = None) -> list[dict]:
    """給 LLM 看的工具說明。strict=True：保證 LLM 傳來的參數完全符合 schema。

    runbook_ids 有值時（知識庫開啟）才加上 search_runbooks，
    並在 submit_report 加上 references 欄位，值只能是這些 id（enum），LLM 編不出不存在的 runbook。
    """
    time_desc = "UTC 時間，格式 YYYY-MM-DD HH:MM:SS"
    metric_schema = {"type": "string", "enum": metric_names} if metric_names else {"type": "string"}
    window_props = {
        "start": {"type": "string", "description": f"開始時間（{time_desc}）"},
        "end": {"type": "string", "description": f"結束時間（{time_desc}），和 start 相差最多 48 小時"},
    }
    report_props = {
        "summary": {"type": "string", "description": "一兩句話說明發生了什麼"},
        "probable_cause": {"type": "string", "description": "最可能的原因；證據不足時直說不確定"},
        "evidence": {
            "type": "array",
            "items": {"type": "string"},
            "description": "支持結論的證據，每條都要有具體時間與數值，且來自指標、log 或部署紀錄的工具結果",
        },
        "recommendations": {
            "type": "array",
            "items": {"type": "string"},
            "description": "建議的處理方式或後續追查方向",
        },
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
    }
    rag_tools = []
    if runbook_ids:
        report_props["references"] = {
            "type": "array",
            "items": {"type": "string", "enum": runbook_ids},
            "description": "報告有參考到的 runbook id，只能填這次用 search_runbooks 查到的；沒有參考就給空陣列",
        }
        rag_tools.append(
            {
                "name": SEARCH_RUNBOOKS,
                "description": (
                    "搜尋團隊的維運手冊（runbook）知識庫，內容是各類問題的症狀、常見原因、確認步驟與處理方式。"
                    f"回傳最相關的 {RUNBOOK_TOP_K} 段。用 log 的錯誤訊息原文或現象描述當關鍵字，中英文都可以，"
                    "例如 'Timeout acquiring connection from pool' 或「CPU 飆高 流量正常」。"
                    "runbook 是通用手冊，不是這次事件的證據。"
                ),
                "strict": True,
                "input_schema": {
                    "type": "object",
                    "properties": {"query": {"type": "string", "description": "搜尋關鍵字"}},
                    "required": ["query"],
                    "additionalProperties": False,
                },
            }
        )

    return [
        {
            "name": "get_metrics",
            "description": (
                "查詢某個監控指標在一段時間內的數值。回傳統計摘要、降採樣後的數列（每段的平均與最大值），"
                "以及前一天同時段的平均與最大值，用來判斷數值是否偏離平常。"
                "用來確認其他指標在事件期間是否也有變化。"
            ),
            "strict": True,
            "input_schema": {
                "type": "object",
                "properties": {"metric": {**metric_schema, "description": "指標名稱"}, **window_props},
                "required": ["metric", "start", "end"],
                "additionalProperties": False,
            },
        },
        {
            "name": "search_logs",
            "description": (
                "搜尋一段時間內的應用程式 log。相同樣式的訊息會合併並附上次數、首次與最後出現時間。"
                "min_level 設 WARN 會回傳 WARN 與 ERROR；keyword 留空字串表示不過濾關鍵字。"
            ),
            "strict": True,
            "input_schema": {
                "type": "object",
                "properties": {
                    **window_props,
                    "min_level": {"type": "string", "enum": ["INFO", "WARN", "ERROR"]},
                    "keyword": {"type": "string", "description": "不分大小寫的關鍵字，空字串表示不過濾"},
                },
                "required": ["start", "end", "min_level", "keyword"],
                "additionalProperties": False,
            },
        },
        {
            "name": "list_deployments",
            "description": "列出一段時間內的部署紀錄（服務、版本、作者、commit、變更說明）。",
            "strict": True,
            "input_schema": {
                "type": "object",
                "properties": window_props,
                "required": ["start", "end"],
                "additionalProperties": False,
            },
        },
        *rag_tools,
        {
            "name": SUBMIT_REPORT,
            "description": "調查完成時呼叫，提交事件報告。呼叫後調查即結束。",
            "strict": True,
            "input_schema": {
                "type": "object",
                "properties": report_props,
                "required": list(report_props),
                "additionalProperties": False,
            },
        },
    ]


def execute_tool(data: MonitoringData, name: str, tool_input: dict, retriever: RunbookRetriever | None = None) -> str:
    """執行工具，回傳 JSON 字串（tool_result 的內容）。參數有問題丟 ToolError。"""
    if name == SEARCH_RUNBOOKS:
        if retriever is None:
            raise ToolError("知識庫沒有啟用，不能搜尋 runbook")
        return json.dumps(search_runbooks(retriever, tool_input["query"]), ensure_ascii=False)
    if name == "get_metrics":
        result = get_metrics(data, tool_input["metric"], tool_input["start"], tool_input["end"])
    elif name == "search_logs":
        result = search_logs(
            data, tool_input["start"], tool_input["end"], tool_input["min_level"], tool_input["keyword"]
        )
    elif name == "list_deployments":
        result = list_deployments(data, tool_input["start"], tool_input["end"])
    else:
        raise ToolError(f"沒有這個工具：{name}")
    return json.dumps(result, ensure_ascii=False)
