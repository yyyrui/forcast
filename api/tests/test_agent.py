"""agent 迴圈與工具的測試。全部用假的 LLM，不呼叫真正的 API（不花錢、結果固定）。"""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.agent.mock_llm import MockAnthropic
from app.agent.prompts import build_incident_message
from app.agent.runner import MAX_TURNS, InvestigationError, investigate
from app.agent.tools import MonitoringData, ToolError, execute_tool, search_logs, tool_definitions
from app.config import settings
from app.rag.retriever import RunbookRetriever


@pytest.fixture(scope="module")
def data() -> MonitoringData:
    return MonitoringData(settings.data_dir)


@pytest.fixture(scope="module")
def retriever() -> RunbookRetriever:
    return RunbookRetriever(settings.runbook_dir)


@pytest.fixture
def incident() -> dict:
    """模擬資料裡埋的事件 A：部署 v2.3.0 造成延遲飆升。"""
    return {
        "metric": "latency_p95_ms",
        "direction": "spike",
        "start": datetime(2026, 10, 6, 6, 5, tzinfo=UTC),
        "end": datetime(2026, 10, 6, 6, 45, tzinfo=UTC),
        "peak_time": datetime(2026, 10, 6, 6, 20, tzinfo=UTC),
        "peak_value": 916.9,
        "expected": 155.7,
        "score": 147.4,
        "points": 9,
    }


# ---------- 工具 ----------


def test_search_logs_groups_repeated_messages(data):
    result = search_logs(data, "2026-10-06 06:00:00", "2026-10-06 07:00:00", "ERROR", "")
    top = result["patterns"][0]
    # 同樣的錯誤合併成一筆並計數，而不是把幾十行原文都送給 LLM
    assert top["level"] == "ERROR"
    assert top["count"] > 20
    assert "pool" in top["example"]


def test_tools_reject_too_long_window(data):
    with pytest.raises(ToolError, match="48 小時"):
        execute_tool(data, "list_deployments", {"start": "2026-09-24 00:00:00", "end": "2026-10-07 00:00:00"})


def test_tools_reject_unknown_metric(data):
    with pytest.raises(ToolError, match="沒有這個指標"):
        execute_tool(
            data, "get_metrics", {"metric": "nope", "start": "2026-10-06 05:00:00", "end": "2026-10-06 07:00:00"}
        )


def test_search_runbooks_tool(data, retriever):
    result = json.loads(
        execute_tool(data, "search_runbooks", {"query": "Timeout acquiring connection from pool"}, retriever)
    )
    assert result["results"][0]["doc_id"] == "rb-conn-pool-exhaustion"
    assert len(result["results"]) <= 3


def test_search_runbooks_rejects_empty_query_and_missing_knowledge(data, retriever):
    with pytest.raises(ToolError, match="空字串"):
        execute_tool(data, "search_runbooks", {"query": "  "}, retriever)
    with pytest.raises(ToolError, match="知識庫沒有啟用"):
        execute_tool(data, "search_runbooks", {"query": "timeout"}, None)


def test_rag_tools_only_offered_when_knowledge_enabled(retriever):
    def names(tools):
        return [t["name"] for t in tools]

    def report_fields(tools):
        return set(tools[-1]["input_schema"]["properties"])

    without = tool_definitions(["cpu"], None)
    assert "search_runbooks" not in names(without)
    assert "references" not in report_fields(without)

    with_rag = tool_definitions(["cpu"], retriever.doc_ids())
    assert "search_runbooks" in names(with_rag)
    assert "references" in report_fields(with_rag)
    # references 只能填知識庫裡有的 id：strict 模式下 LLM 編不出不存在的 runbook
    assert with_rag[-1]["input_schema"]["properties"]["references"]["items"]["enum"] == retriever.doc_ids()
    # strict 模式要求所有欄位都列在 required
    assert set(with_rag[-1]["input_schema"]["required"]) == report_fields(with_rag)


# ---------- 迴圈（mock LLM）----------


def test_mock_investigation_finds_deployment(data, incident):
    report = investigate(incident, MockAnthropic(), "mock", data)

    assert "v2.3.0" in report["probable_cause"]
    assert report["confidence"] == "medium"
    assert report["references"] == []  # 沒有知識庫：不會搜尋，也不會有引用
    called = {c["name"] for c in report["tool_calls"]}
    assert {"get_metrics", "search_logs", "list_deployments", "submit_report"} <= called
    assert "search_runbooks" not in called


def test_mock_investigation_with_rag_cites_runbook(data, incident, retriever):
    report = investigate(incident, MockAnthropic(), "mock", data, retriever)

    called = [c["name"] for c in report["tool_calls"]]
    assert called.index("search_logs") < called.index("search_runbooks")  # 先看 log，再用 log 去搜
    assert "v2.3.0" in report["probable_cause"]  # 原因仍然來自部署與 log，不是 runbook
    assert report["references"][0] == {
        "doc_id": "rb-conn-pool-exhaustion",
        "title": retriever.titles["rb-conn-pool-exhaustion"],
    }
    assert any("rb-conn-pool-exhaustion" in r for r in report["recommendations"])


LIVE_DEPLOYMENTS = [
    {"timestamp": "2026-12-04 12:00:00", "service": "demo-app", "version": "v1.0", "revision": 1,
     "commit": None, "author": None, "description": "v1.0 初始版本"},
    {"timestamp": "2026-12-04 13:41:41", "service": "demo-app", "version": "v1.1", "revision": 3,
     "commit": None, "author": None, "description": "v1.1 新的訂單流程"},
]  # fmt: skip


@pytest.fixture
def live_incident() -> dict:
    """即時事件（Prometheus）：時段落在模擬資料範圍外，只有部署紀錄是真的。"""
    return {
        "metric": "demo_app_error_rate",
        "direction": "spike",
        "start": datetime(2026, 12, 4, 13, 42, 2, tzinfo=UTC),
        "end": datetime(2026, 12, 4, 13, 47, 2, tzinfo=UTC),
        "peak_time": datetime(2026, 12, 4, 13, 45, tzinfo=UTC),
        "peak_value": 0.337,
        "expected": 0.0,
        "score": 33.7,
        "points": 10,
    }


def test_deployments_come_from_source_on_every_call():
    calls = []

    def source():
        calls.append(1)
        return LIVE_DEPLOYMENTS[: len(calls)]  # 每次多一筆：模擬中間有人部署

    live = MonitoringData(settings.data_dir, source)
    window = {"start": "2026-12-04 11:00:00", "end": "2026-12-04 14:00:00"}
    assert len(json.loads(execute_tool(live, "list_deployments", window))["deployments"]) == 1
    # 不快取：剛部署的版本下一次查就看得到
    assert len(json.loads(execute_tool(live, "list_deployments", window))["deployments"]) == 2


def test_deployments_sorted_by_time_after_rollback(live_incident):
    # 回滾後：v1.0 的 ReplicaSet 變成 revision 4，排在最後，但時間是 12:00（當初建立的時間）
    rolled_back = {**LIVE_DEPLOYMENTS[0], "revision": 4, "description": "AIOps 回滾：revision 3 → 1"}
    live = MonitoringData(settings.data_dir, lambda: [LIVE_DEPLOYMENTS[1], rolled_back])
    report = investigate(live_incident, MockAnthropic(), "mock", live)
    assert "v1.1" in report["probable_cause"]  # 事件前最近的部署是 v1.1，不是回滾那筆


def test_mock_live_incident_points_to_k8s_deployment(live_incident, retriever):
    live = MonitoringData(settings.data_dir, lambda: LIVE_DEPLOYMENTS)
    report = investigate(live_incident, MockAnthropic(), "mock", live, retriever)

    assert "v1.1" in report["probable_cause"]
    assert report["confidence"] == "low"  # 只有時間吻合，沒有 log 佐證
    assert any("13:41:41" in e and "v1.1" in e for e in report["evidence"])
    assert any("回滾" in r for r in report["recommendations"])
    # 沒有 log 可用時改用部署當關鍵字，不會推薦到不相干的 runbook
    assert report["references"][0]["doc_id"] == "rb-deploy-regression"


def test_live_incident_message_warns_metric_tools_are_simulated(live_incident, data):
    assert "即時監控" in build_incident_message(live_incident, data)


def test_simulated_incident_message_has_no_live_note(incident, data):
    assert "即時監控" not in build_incident_message(incident, data)


# ---------- 迴圈（劇本式假 client，檢查邊界情況）----------


class ScriptedClient:
    """依序回傳事先寫好的回應，並記錄每次收到的 messages。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.messages = self

    def create(self, **kwargs):
        self.calls.append([dict(m) for m in kwargs["messages"]])
        return self.responses.pop(0)


def tool_use(name, tool_input, block_id="t1"):
    return SimpleNamespace(type="tool_use", id=block_id, name=name, input=tool_input)


def response(blocks, stop_reason="tool_use"):
    return SimpleNamespace(
        stop_reason=stop_reason, content=blocks, usage=SimpleNamespace(input_tokens=10, output_tokens=5)
    )


REPORT = {
    "summary": "s",
    "probable_cause": "c",
    "evidence": ["e"],
    "recommendations": ["r"],
    "confidence": "low",
}


def test_tool_error_is_sent_back_to_llm(data, incident):
    # 第 1 回合：LLM 傳了錯的時間格式 → 不能讓整個調查失敗，要回 is_error 讓它自己修正
    client = ScriptedClient(
        [
            response([tool_use("list_deployments", {"start": "yesterday", "end": "today"})]),
            response([tool_use("submit_report", REPORT, block_id="t2")]),
        ]
    )
    report = investigate(incident, client, "test-model", data)

    tool_result = client.calls[1][-1]["content"][0]
    assert tool_result["tool_use_id"] == "t1"
    assert tool_result["is_error"] is True
    assert report["confidence"] == "low"
    assert report["input_tokens"] == 20  # 兩個回合的用量有累加


def test_references_must_be_retrieved_in_this_investigation(data, incident, retriever):
    # LLM 引用了兩份 runbook，但只搜尋過其中一份 → 沒查過的那份要被拿掉
    client = ScriptedClient(
        [
            response([tool_use("search_runbooks", {"query": "Timeout acquiring connection from pool"})]),
            response(
                [
                    tool_use(
                        "submit_report",
                        {**REPORT, "references": ["rb-conn-pool-exhaustion", "rb-disk-full"]},
                        block_id="t2",
                    )
                ]
            ),
        ]
    )
    report = investigate(incident, client, "test-model", data, retriever)
    assert [r["doc_id"] for r in report["references"]] == ["rb-conn-pool-exhaustion"]


def test_text_reply_gets_nudged_to_submit(data, incident):
    client = ScriptedClient(
        [
            response([SimpleNamespace(type="text", text="我認為是部署造成的")], stop_reason="end_turn"),
            response([tool_use("submit_report", REPORT)]),
        ]
    )
    investigate(incident, client, "test-model", data)
    assert "submit_report" in client.calls[1][-1]["content"]


def test_refusal_raises(data, incident):
    client = ScriptedClient([response([], stop_reason="refusal")])
    with pytest.raises(InvestigationError, match="拒絕"):
        investigate(incident, client, "test-model", data)


def test_stops_after_max_turns(data, incident):
    # LLM 一直查、不提交報告 → 達到上限就停止，避免無止盡燒錢
    endless = [
        response([tool_use("list_deployments", {"start": "2026-10-06 05:00:00", "end": "2026-10-06 07:00:00"})])
        for _ in range(MAX_TURNS)
    ]
    client = ScriptedClient(endless)
    with pytest.raises(InvestigationError, match="回合"):
        investigate(incident, client, "test-model", data)
    assert len(client.calls) == MAX_TURNS
