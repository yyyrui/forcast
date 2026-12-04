"""假的 LLM client，介面和 anthropic.Anthropic() 一樣：client.messages.create(...)。

什麼時候用：
- CI 跑測試：不花錢、結果固定，不會因為 LLM 回答不同而測試時好時壞
- 沒有 ANTHROPIC_API_KEY 時：照 README 跑起來的人也能看到完整流程

它照固定劇本走，但會「真的」經過 agent 迴圈與工具：
  第 1 回合：同時呼叫 get_metrics（每個指標）、search_logs、list_deployments
  第 2 回合（有知識庫時）：用指標名稱與最常見的錯誤 log 當關鍵字，呼叫 search_runbooks
  最後一回合：讀工具結果，用簡單規則寫出報告，呼叫 submit_report
所以測試能驗證迴圈、工具執行、tool_result 格式都正確，只是「推理」換成規則。
"""

import json
import re
from datetime import datetime, timedelta
from itertools import count
from types import SimpleNamespace

MOCK_MODEL = "mock"
SEARCH_RUNBOOKS = "search_runbooks"
_ids = count(1)


def _tool_use(name: str, tool_input: dict) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=f"toolu_mock_{next(_ids)}", name=name, input=tool_input)


def _response(blocks: list) -> SimpleNamespace:
    return SimpleNamespace(
        stop_reason="tool_use",
        content=blocks,
        usage=SimpleNamespace(input_tokens=0, output_tokens=0),
    )


class _Messages:
    def create(self, *, messages: list[dict], tools: list[dict], **_kwargs) -> SimpleNamespace:
        incident = _parse_incident(messages[0]["content"])
        if not _called_tools(messages):
            return _response(_investigation_calls(incident, tools))

        results = _tool_results(messages)
        tool_names = {t["name"] for t in tools}
        if SEARCH_RUNBOOKS in tool_names and SEARCH_RUNBOOKS not in _called_tools(messages):
            return _response([_tool_use(SEARCH_RUNBOOKS, {"query": _runbook_query(incident, results)})])

        submit = next(t for t in tools if t["name"] == "submit_report")
        with_references = "references" in submit["input_schema"]["properties"]
        return _response([_tool_use("submit_report", _write_report(incident, results, with_references))])


class MockAnthropic:
    def __init__(self) -> None:
        self.messages = _Messages()


FMT = "%Y-%m-%d %H:%M:%S"


def _parse_incident(content: str) -> dict:
    match = re.search(r"```json\n(.*?)\n```", content, re.S)
    return json.loads(match.group(1))


def _investigation_calls(incident: dict, tools: list[dict]) -> list:
    start = datetime.strptime(incident["start"], FMT)
    end = datetime.strptime(incident["end"], FMT)
    window = {
        "start": (start - timedelta(hours=1)).strftime(FMT),
        "end": (end + timedelta(minutes=30)).strftime(FMT),
    }
    metric_tool = next(t for t in tools if t["name"] == "get_metrics")
    metric_names = metric_tool["input_schema"]["properties"]["metric"].get("enum", [])
    calls = [_tool_use("get_metrics", {"metric": m, **window}) for m in metric_names]
    calls.append(_tool_use("search_logs", {**window, "min_level": "WARN", "keyword": ""}))
    calls.append(
        _tool_use(
            "list_deployments",
            {"start": (start - timedelta(hours=3)).strftime(FMT), "end": incident["end"]},
        )
    )
    return calls


def _called_tools(messages: list[dict]) -> set[str]:
    """之前的回合呼叫過哪些工具。"""
    return {
        block.name
        for m in messages
        if m["role"] == "assistant"
        for block in m["content"]
        if getattr(block, "type", None) == "tool_use"
    }


def _tool_results(messages: list[dict]) -> dict[str, list[dict]]:
    """把所有回合的 tool_use 與 tool_result 依 id 配對，回傳 {工具名稱: [結果, ...]}。"""
    calls = {}
    results: dict[str, list[dict]] = {}
    for m in messages:
        if m["role"] == "assistant":
            calls.update({b.id: b for b in m["content"] if getattr(b, "type", None) == "tool_use"})
        elif isinstance(m["content"], list):  # 字串內容是事件描述或提醒，不是工具結果
            for item in m["content"]:
                if item.get("type") != "tool_result" or item.get("is_error"):
                    continue
                call = calls[item["tool_use_id"]]
                results.setdefault(call.name, []).append(json.loads(item["content"]))
    return results


def _runbook_query(incident: dict, results: dict[str, list[dict]]) -> str:
    """搜尋關鍵字：指標名稱 + 方向 + 最常見的兩種警告/錯誤 log（數字拿掉，每次都不同，對搜尋沒幫助）。

    沒有 log 可用、但事件前有部署時（即時事件：log 工具只有模擬資料），改用「部署後 回滾」當關鍵字。
    """
    direction = "升高" if incident["direction"].startswith("spike") else "下降"
    patterns = (results.get("search_logs") or [{}])[0].get("patterns", [])
    examples = [re.sub(r"\d+", "", p["example"]) for p in patterns[:2]]
    if not examples and _deployments(results):
        examples = ["部署後 異常 回滾"]
    return " ".join([incident["metric"], direction, *examples])


def _deployments(results: dict[str, list[dict]]) -> list[dict]:
    return (results.get("list_deployments") or [{}])[0].get("deployments", [])


def _write_report(incident: dict, results: dict[str, list[dict]], with_references: bool) -> dict:
    evidence, recommendations = [], []

    # 規則 1：其他指標是否也明顯偏離前一天同時段
    for m in results.get("get_metrics", []):
        prev = m.get("same_window_previous_day")
        if not prev or "stats" not in m or not prev["max"]:
            continue
        ratio = m["stats"]["max"] / prev["max"]
        if ratio > 1.5 or ratio < 0.67:
            evidence.append(
                f"{m['metric']} 在 {m['start']}~{m['end']} 最大值 {m['stats']['max']}，"
                f"前一天同時段最大值 {prev['max']}（約 {ratio:.1f} 倍）"
            )

    # 規則 2：同時段的錯誤與警告 log
    log_result = (results.get("search_logs") or [{}])[0]
    top_logs = [p for p in log_result.get("patterns", []) if p["count"] >= 2][:3]
    for p in top_logs:
        evidence.append(f"{p['first_seen']}~{p['last_seen']} {p['level']} log 出現 {p['count']} 次：{p['example']}")

    # 規則 3：事件前的部署
    deployments = _deployments(results)
    suspect = deployments[-1] if deployments else None
    if suspect:
        evidence.append(
            f"{suspect['timestamp']} 部署 {suspect['service']} {suspect['version']}：{suspect['description']}"
        )

    has_errors = any(p["level"] == "ERROR" for p in top_logs)
    if suspect and has_errors:
        cause = (
            f"可能與 {suspect['timestamp']} 部署的 {suspect['service']} {suspect['version']} 有關"
            f"（{suspect['description']}），部署後出現大量錯誤 log。"
        )
        confidence = "medium"
        recommendations.append(f"確認 {suspect['version']} 的變更內容，考慮回滾到前一版")
    elif suspect and not top_logs:
        # 即時事件常見的情況：只有部署紀錄，沒有 log 可以佐證 → 只說時間吻合，信心 low
        cause = (
            f"事件前 {suspect['timestamp']} 部署了 {suspect['service']} {suspect['version']}，時間上吻合，"
            "但沒有 log 或其他指標可以佐證，只能列為懷疑對象。"
        )
        confidence = "low"
        recommendations.append(f"確認 {suspect['version']} 的變更內容；如果錯誤持續，考慮回滾到前一版")
    elif top_logs:
        cause = f"同時段的 log 顯示：{top_logs[0]['example']}，可能與此有關。"
        confidence = "low"
        recommendations.append("依上述 log 追查相關服務的狀態")
    else:
        cause = "目前蒐集到的證據不足以判斷原因。"
        confidence = "low"

    # 規則 4：只引用搜尋結果第 1 名的 runbook
    # （取前 2 名的話，查詢裡混到背景的 Slow query 警告時，會把不相關的慢查詢 runbook 也引用進來）
    hits = (results.get(SEARCH_RUNBOOKS) or [{}])[0].get("results", [])
    references = [hits[0]["doc_id"]] if hits else []
    if hits:
        recommendations.append(f"依 runbook《{hits[0]['title']}》（{hits[0]['doc_id']}）的確認步驟與處理方式處理")
    recommendations.append("設定 ANTHROPIC_API_KEY 讓真正的 LLM 進行交叉比對，取得更完整的分析")

    direction = "升高" if incident["direction"].startswith("spike") else "下降"
    summary = (
        f"【模擬模式，未呼叫 LLM】{incident['metric']} 在 {incident['start']}~{incident['end']}（UTC）"
        f"異常{direction}，峰值 {incident['peak_value']}，正常值約 {incident['expected_value_at_peak']}。"
    )
    report = {
        "summary": summary,
        "probable_cause": cause,
        "evidence": evidence or ["工具結果中沒有找到明顯的佐證"],
        "recommendations": recommendations,
        "confidence": confidence,
    }
    if with_references:  # 和真的 LLM 一樣：schema 有這個欄位才填
        report["references"] = references
    return report
