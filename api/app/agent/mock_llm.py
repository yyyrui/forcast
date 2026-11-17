"""假的 LLM client，介面和 anthropic.Anthropic() 一樣：client.messages.create(...)。

什麼時候用：
- CI 跑測試：不花錢、結果固定，不會因為 LLM 回答不同而測試時好時壞
- 沒有 ANTHROPIC_API_KEY 時：照 README 跑起來的人也能看到完整流程

它照固定劇本走，但會「真的」經過 agent 迴圈與工具：
  第 1 回合：同時呼叫 get_metrics（每個指標）、search_logs、list_deployments
  第 2 回合：讀工具結果，用簡單規則寫出報告，呼叫 submit_report
所以測試能驗證迴圈、工具執行、tool_result 格式都正確，只是「推理」換成規則。
"""

import json
import re
from datetime import datetime, timedelta
from itertools import count
from types import SimpleNamespace

MOCK_MODEL = "mock"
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
        assistant_turns = sum(1 for m in messages if m["role"] == "assistant")
        if assistant_turns == 0:
            return _response(_investigation_calls(incident, tools))
        return _response([_tool_use("submit_report", _write_report(incident, messages))])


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


def _tool_results(messages: list[dict]) -> dict[str, list[dict]]:
    """把上一回合的 tool_use 與 tool_result 依 id 配對，回傳 {工具名稱: [結果, ...]}。"""
    calls = {b.id: b for b in messages[-2]["content"] if getattr(b, "type", None) == "tool_use"}
    results: dict[str, list[dict]] = {}
    for item in messages[-1]["content"]:
        if item.get("is_error"):
            continue
        call = calls[item["tool_use_id"]]
        results.setdefault(call.name, []).append(json.loads(item["content"]))
    return results


def _write_report(incident: dict, messages: list[dict]) -> dict:
    results = _tool_results(messages)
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
        evidence.append(
            f"{p['first_seen']}~{p['last_seen']} {p['level']} log 出現 {p['count']} 次：{p['example']}"
        )

    # 規則 3：事件前的部署
    deployments = (results.get("list_deployments") or [{}])[0].get("deployments", [])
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
    elif top_logs:
        cause = f"同時段的 log 顯示：{top_logs[0]['example']}，可能與此有關。"
        confidence = "low"
        recommendations.append("依上述 log 追查相關服務的狀態")
    else:
        cause = "目前蒐集到的證據不足以判斷原因。"
        confidence = "low"
    recommendations.append("設定 ANTHROPIC_API_KEY 讓真正的 LLM 進行交叉比對，取得更完整的分析")

    direction = "升高" if incident["direction"].startswith("spike") else "下降"
    summary = (
        f"【模擬模式，未呼叫 LLM】{incident['metric']} 在 {incident['start']}~{incident['end']}（UTC）"
        f"異常{direction}，峰值 {incident['peak_value']}，正常值約 {incident['expected_value_at_peak']}。"
    )
    return {
        "summary": summary,
        "probable_cause": cause,
        "evidence": evidence or ["工具結果中沒有找到明顯的佐證"],
        "recommendations": recommendations,
        "confidence": confidence,
    }
