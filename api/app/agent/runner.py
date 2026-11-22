"""agent 主迴圈：用 Anthropic 官方 SDK 的 tool use，自己寫迴圈，不用 LangChain 等框架。

一個回合（turn）：
1. 把對話（事件描述 + 之前的工具結果）送給 LLM
2. LLM 回應裡如果有 tool_use → 我們執行工具，把結果當成 tool_result 送回去
3. LLM 呼叫 submit_report → 拿到報告，結束
迴圈有上限（MAX_TURNS），避免 LLM 一直查下去燒錢。

client 由外部傳入（依賴注入）：正式環境是 anthropic.Anthropic()，
測試與沒有 API key 時是 MockAnthropic，迴圈本身的程式碼完全一樣。
retriever 也是外部傳入：傳 None 就是「沒有知識庫」的模式，用來比較 RAG 的效果。
"""

import json
import logging
from datetime import UTC, datetime

from app.agent.prompts import build_incident_message, build_system_prompt
from app.agent.tools import (
    SEARCH_RUNBOOKS,
    SUBMIT_REPORT,
    MonitoringData,
    ToolError,
    execute_tool,
    tool_definitions,
)
from app.rag.retriever import RunbookRetriever

logger = logging.getLogger(__name__)

MAX_TURNS = 8
MAX_TOKENS = 16000  # 單次回應的上限；只會依實際產生的 token 計費


class InvestigationError(RuntimeError):
    """agent 沒有產出報告（拒絕回應、超過回合數等）。"""


def investigate(
    incident: dict,
    client,
    model: str,
    data: MonitoringData,
    retriever: RunbookRetriever | None = None,
) -> dict:
    """調查一個事件，回傳報告（dict，欄位對應 schemas.Report）。"""
    tools = tool_definitions(data.metric_names(), retriever.doc_ids() if retriever else None)
    system = build_system_prompt(rag_enabled=retriever is not None)
    messages: list[dict] = [{"role": "user", "content": build_incident_message(incident, data)}]
    tool_calls: list[dict] = []
    retrieved: set[str] = set()  # 這次調查中 search_runbooks 真的回傳過的 runbook id
    input_tokens = output_tokens = 0

    for turn in range(1, MAX_TURNS + 1):
        response = client.messages.create(
            model=model,
            max_tokens=MAX_TOKENS,
            system=system,
            tools=tools,
            messages=messages,
        )
        input_tokens += response.usage.input_tokens
        output_tokens += response.usage.output_tokens
        logger.info("turn %d: stop_reason=%s", turn, response.stop_reason)

        # 先檢查停止原因，再讀內容
        if response.stop_reason == "refusal":
            raise InvestigationError("模型拒絕回應這個請求")
        if response.stop_reason == "max_tokens":
            raise InvestigationError("回應超過長度上限，報告被截斷")

        # 整個回應（含 tool_use 區塊）原封不動放回對話，下一輪 LLM 才知道自己呼叫過什麼
        messages.append({"role": "assistant", "content": response.content})
        tool_uses = [block for block in response.content if block.type == "tool_use"]

        if not tool_uses:
            # LLM 用文字回答而沒有呼叫 submit_report：提醒它用工具提交
            messages.append(
                {"role": "user", "content": "請根據目前蒐集到的證據，呼叫 submit_report 提交報告。"}
            )
            continue

        tool_results = []
        for block in tool_uses:
            tool_calls.append({"name": block.name, "input": dict(block.input)})

            if block.name == SUBMIT_REPORT:
                report = dict(block.input)
                # 只保留這次真的查到過的 runbook：schema 的 enum 只保證 id 存在，
                # 不保證 LLM 讀過內容。dict.fromkeys 去掉重複、保留順序
                cited = [d for d in dict.fromkeys(report.get("references", [])) if d in retrieved]
                return {
                    "summary": report["summary"],
                    "probable_cause": report["probable_cause"],
                    "evidence": list(report["evidence"]),
                    "recommendations": list(report["recommendations"]),
                    "confidence": report["confidence"],
                    "references": [{"doc_id": d, "title": retriever.titles[d]} for d in cited],
                    "model": model,
                    "tool_calls": tool_calls,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "generated_at": datetime.now(UTC),
                }

            try:
                content = execute_tool(data, block.name, block.input, retriever)
                is_error = False
                if block.name == SEARCH_RUNBOOKS:
                    retrieved.update(r["doc_id"] for r in json.loads(content)["results"])
            except ToolError as exc:
                # 參數錯誤回給 LLM（is_error=True），讓它自己修正後重試，而不是整個調查失敗
                content = f"錯誤：{exc}"
                is_error = True
            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": block.id,  # 必須對應到 tool_use 的 id
                    "content": content,
                    "is_error": is_error,
                }
            )

        # 同一回合的所有工具結果放在「同一則」user 訊息送回去
        messages.append({"role": "user", "content": tool_results})

    raise InvestigationError(f"超過 {MAX_TURNS} 個回合仍未提交報告")
