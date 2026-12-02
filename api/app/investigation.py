"""事件調查：推播 → 查報告快取 → 交給 agent 調查 → 報告寫回 MongoDB。

由 API 用 FastAPI 的 BackgroundTasks 在背景執行：API 先回應前端，回應送出後才開始調查，
前端再輪詢 GET /incidents 看狀態。agent 呼叫 LLM 一次要幾秒到幾十秒，不能讓請求卡著等。

為什麼不用獨立的 worker + Redis 佇列：這個作品一次只有一個使用者、幾個事件，
BackgroundTasks 就夠了，少一個服務、少一套佇列程式。代價是 API 重新啟動時，
還沒做完的調查會中斷（見 main.py 啟動時的處理）。事件量變大時再拆成 worker。
"""

import logging
import time
from datetime import UTC, datetime
from functools import lru_cache

import anthropic

from app.agent.mock_llm import MOCK_MODEL, MockAnthropic
from app.agent.runner import InvestigationError, investigate
from app.agent.tools import get_monitoring_data
from app.cache import ReportCache, get_report_cache
from app.config import settings
from app.db import INCIDENTS, get_db
from app.rag.retriever import RunbookRetriever, get_retriever
from app.services.notifier import DiscordNotifier, NotifyError

logger = logging.getLogger(__name__)


def make_llm_client():
    if settings.use_mock_llm:
        logger.warning("沒有設定 ANTHROPIC_API_KEY（或 LLM_PROVIDER=mock），使用 mock LLM")
        return MockAnthropic(), MOCK_MODEL
    # max_retries：SDK 遇到 429、5xx、連線錯誤會自動重試（指數退避）
    return anthropic.Anthropic(max_retries=3), settings.llm_model


def make_retriever() -> RunbookRetriever | None:
    """載入 runbook 知識庫。RAG_ENABLED=false 時回傳 None，agent 就沒有 search_runbooks 可用。"""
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


def make_notifier() -> DiscordNotifier | None:
    """有設定 DISCORD_WEBHOOK_URL 才推播。
    建議的 runbook 一律從知識庫找：RAG_ENABLED 只決定 agent 能不能搜尋，不影響通知。"""
    if not settings.discord_webhook_url:
        logger.info("沒有設定 DISCORD_WEBHOOK_URL：不推播")
        return None
    logger.info("新事件會推播到 Discord，報告連結開頭 %s", settings.public_base_url)
    return DiscordNotifier(settings.discord_webhook_url, settings.public_base_url, get_retriever())


def notify_new_incident(incident: dict, db, notifier: DiscordNotifier | None) -> None:
    """每個事件只推播一次。

    先在 MongoDB 搶下 notified_at 再送：notified_at 是空的才寫得進去（原子操作），
    同一個事件被重複偵測、或被重新調查，也只有第一次會送出。
    """
    if notifier is None:
        return
    claimed = db[INCIDENTS].update_one(
        {"_id": incident["_id"], "notified_at": None},  # None 也會比對到「沒有這個欄位」
        {"$set": {"notified_at": datetime.now(UTC)}},
    )
    if claimed.modified_count == 0:
        return
    try:
        notifier.notify(incident)
    except NotifyError as exc:
        # 不重送：失敗多半是網址錯了或被限流，重送只會更糟。記在事件上，方便排查
        logger.error("事件 %s 推播失敗：%s", incident["_id"], exc)
        db[INCIDENTS].update_one({"_id": incident["_id"]}, {"$set": {"notify_error": str(exc)}})
    else:
        logger.info("事件 %s 已推播到 Discord", incident["_id"])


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


class Investigator:
    """把調查需要的東西（資料庫、快取、LLM、知識庫、推播）放在一起。

    路由透過 Depends(get_investigator) 拿到它，測試時可以換成用假資料庫、mock LLM 的版本。
    """

    def __init__(
        self,
        db,
        cache: ReportCache,
        client,
        model: str,
        retriever: RunbookRetriever | None = None,
        notifier: DiscordNotifier | None = None,
    ) -> None:
        self.db = db
        self.cache = cache
        self.client = client
        self.model = model
        self.retriever = retriever
        self.notifier = notifier

    def run(self, incident_id: str, force: bool = False) -> None:
        """調查一個事件。force=True（使用者按「重新調查」）時不推播、不用快取，一定重新呼叫 LLM。"""
        db = self.db
        incident = db[INCIDENTS].find_one({"_id": incident_id})
        if incident is None:
            logger.warning("事件 %s 不存在，略過", incident_id)
            return

        # 先推播再調查：值班的人不用等 LLM 跑完才知道出事了
        if not force:
            notify_new_incident(incident, db, self.notifier)

        # 報告快取：同一個事件（同指標、同時段）在同一版知識庫下調查過，就直接用，不再呼叫 LLM
        cache_key = report_cache_key(incident, self.retriever)
        if not force:
            cached = self.cache.get(cache_key)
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
            report = investigate(incident, self.client, self.model, get_monitoring_data(), self.retriever)
        except Exception as exc:  # 任何錯誤都要讓事件離開 investigating 狀態，不能卡住
            logger.exception("事件 %s 調查失敗", incident_id)
            db[INCIDENTS].update_one({"_id": incident_id}, {"$set": {"status": "failed", "error": _error_message(exc)}})
            return

        db[INCIDENTS].update_one({"_id": incident_id}, {"$set": {"status": "done", "report": report, "error": None}})
        self.cache.set(cache_key, report)
        logger.info(
            "事件 %s 調查完成：%.1f 秒，%d 次工具呼叫，引用 runbook %s，tokens in=%d out=%d",
            incident_id,
            time.monotonic() - started,
            len(report["tool_calls"]),
            [r["doc_id"] for r in report["references"]] or "無",
            report["input_tokens"],
            report["output_tokens"],
        )


@lru_cache
def get_investigator() -> Investigator:
    """整個 API 共用一個：LLM client、知識庫索引只建立一次。"""
    client, model = make_llm_client()
    logger.info("調查使用的模型：%s", model)
    return Investigator(get_db(), get_report_cache(), client, model, make_retriever(), make_notifier())
