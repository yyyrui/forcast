"""背景 worker：從 Redis 佇列取出調查任務，交給 agent 執行，報告寫回 MongoDB。

和 API 共用同一個 Docker image，只是啟動指令不同：
    API:    uvicorn app.main:app
    worker: python -m app.worker
這樣 API 與 worker 永遠是同一版程式碼，K8s 上也能各自調整副本數（調查很慢時多開幾個 worker）。
"""

import logging
import signal
import time
from datetime import UTC, datetime

import anthropic
import redis

from app.agent.mock_llm import MOCK_MODEL, MockAnthropic
from app.agent.runner import InvestigationError, investigate
from app.agent.tools import get_monitoring_data
from app.cache import get_queue, get_report_cache
from app.config import settings
from app.db import INCIDENTS, get_db
from app.rag.retriever import RunbookRetriever, get_retriever

logger = logging.getLogger("worker")

_stopping = False


def _request_stop(signum, _frame) -> None:
    """收到 SIGTERM（K8s 關閉 Pod、docker stop）時，做完手上的任務再結束，不要做到一半被砍。"""
    global _stopping
    logger.info("收到訊號 %s，處理完目前的任務後結束", signum)
    _stopping = True


def make_llm_client():
    if settings.use_mock_llm:
        logger.warning("沒有設定 ANTHROPIC_API_KEY（或 LLM_PROVIDER=mock），使用 mock LLM")
        return MockAnthropic(), MOCK_MODEL
    # max_retries：SDK 遇到 429、5xx、連線錯誤會自動重試（指數退避）
    return anthropic.Anthropic(max_retries=3), settings.llm_model


def make_retriever() -> RunbookRetriever | None:
    """啟動時載入 runbook 知識庫。RAG_ENABLED=false 時回傳 None，agent 就沒有 search_runbooks 可用。"""
    if not settings.rag_enabled:
        logger.info("RAG_ENABLED=false：不載入知識庫")
        return None
    retriever = get_retriever()
    if not retriever.doc_ids():
        logger.warning("在 %s 找不到 runbook，知識庫是空的", settings.runbook_dir)
    logger.info(
        "知識庫：%d 份 runbook、%d 段，版本 %s", len(retriever.doc_ids()), len(retriever.chunks), retriever.version
    )
    return retriever


def report_cache_key(incident: dict, retriever: RunbookRetriever | None) -> str:
    """報告快取的 key = 事件指紋 + 知識庫版本。
    runbook 改了、或 RAG 開關切換時，key 跟著變，不會拿到用舊知識庫（或沒有知識庫）寫的報告。"""
    knowledge = retriever.version if retriever else "norag"
    return f"{incident['fingerprint']}:{knowledge}"


def _error_message(exc: Exception) -> str:
    """把例外轉成使用者看得懂的訊息。由具體到一般排列，各自代表不同的處理方式。"""
    if isinstance(exc, InvestigationError):
        return str(exc)
    if isinstance(exc, anthropic.AuthenticationError):
        return "LLM API key 無效，請檢查 ANTHROPIC_API_KEY"
    if isinstance(exc, anthropic.RateLimitError):
        return "LLM API 請求過於頻繁（已自動重試仍失敗），請稍後重新調查"
    if isinstance(exc, anthropic.APIStatusError):
        return f"LLM API 錯誤（HTTP {exc.status_code}）"
    if isinstance(exc, anthropic.APIConnectionError):
        return "無法連線到 LLM API"
    return f"調查失敗：{type(exc).__name__}"


def process(task: dict, db, cache, client, model: str, retriever: RunbookRetriever | None = None) -> None:
    incident_id = task["incident_id"]
    incident = db[INCIDENTS].find_one({"_id": incident_id})
    if incident is None:
        logger.warning("事件 %s 不存在，略過", incident_id)
        return

    # 報告快取：同一個事件（同指標、同時段）在同一版知識庫下調查過，就直接用，不再呼叫 LLM
    cache_key = report_cache_key(incident, retriever)
    if not task.get("force"):
        cached = cache.get(cache_key)
        if cached is not None:
            cached["from_cache"] = True
            db[INCIDENTS].update_one(
                {"_id": incident_id}, {"$set": {"status": "done", "report": cached, "error": None}}
            )
            logger.info("事件 %s 使用快取的報告", incident_id)
            return

    db[INCIDENTS].update_one({"_id": incident_id}, {"$set": {"status": "investigating"}})
    started = time.monotonic()
    try:
        report = investigate(incident, client, model, get_monitoring_data(), retriever)
    except Exception as exc:  # 任何錯誤都要讓事件離開 investigating 狀態，不能卡住
        logger.exception("事件 %s 調查失敗", incident_id)
        db[INCIDENTS].update_one(
            {"_id": incident_id}, {"$set": {"status": "failed", "error": _error_message(exc)}}
        )
        return

    db[INCIDENTS].update_one(
        {"_id": incident_id}, {"$set": {"status": "done", "report": report, "error": None}}
    )
    cache.set(cache_key, report)
    logger.info(
        "事件 %s 調查完成：%.1f 秒，%d 次工具呼叫，引用 runbook %s，tokens in=%d out=%d",
        incident_id,
        time.monotonic() - started,
        len(report["tool_calls"]),
        [r["doc_id"] for r in report["references"]] or "無",
        report["input_tokens"],
        report["output_tokens"],
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    signal.signal(signal.SIGTERM, _request_stop)
    signal.signal(signal.SIGINT, _request_stop)

    db = get_db()
    queue = get_queue()
    cache = get_report_cache()
    client, model = make_llm_client()
    retriever = make_retriever()
    logger.info("worker 啟動，模型：%s，資料夾：%s", model, settings.data_dir)

    while not _stopping:
        try:
            # 最多等 5 秒；沒有任務就回到迴圈開頭，順便檢查是否該結束
            task = queue.dequeue(timeout=5)
        except redis.RedisError as exc:
            logger.error("Redis 無法連線，5 秒後重試：%s", exc)
            time.sleep(5)
            continue
        if task is not None:
            logger.info("開始調查事件 %s（%s）", task["incident_id"], datetime.now(UTC).isoformat())
            process(task, db, cache, client, model, retriever)

    logger.info("worker 結束")


if __name__ == "__main__":
    main()
