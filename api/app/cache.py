"""Redis 報告快取：同一個事件（同指標、同時段）的報告存起來，
重新上傳同一份資料時直接用，不再呼叫 LLM 花錢。

Redis 不是資料的正本，正本在 MongoDB。所以 Redis 掛掉時，快取讀寫失敗只記 log，
調查照常進行，只是每次都會呼叫 LLM。
"""

import json
import logging
from functools import lru_cache

import redis

from app.config import settings

logger = logging.getLogger(__name__)


@lru_cache
def get_redis() -> redis.Redis:
    return redis.Redis.from_url(
        settings.redis_url,
        decode_responses=True,  # 取回來直接是 str，不是 bytes
        # 連不上或沒回應時 2 秒就放棄：快取只是加速用的，不能讓調查卡在等 Redis
        socket_connect_timeout=2,
        socket_timeout=2,
    )


class ReportCache:
    def __init__(self, client: redis.Redis, ttl_seconds: int) -> None:
        self.client = client
        self.ttl_seconds = ttl_seconds

    @staticmethod
    def key(fingerprint: str) -> str:
        return f"aiops:report:{fingerprint}"

    def get(self, fingerprint: str) -> dict | None:
        try:
            raw = self.client.get(self.key(fingerprint))
        except redis.RedisError as exc:
            logger.warning("Redis 讀取失敗，略過報告快取：%s", exc)
            return None
        return json.loads(raw) if raw else None

    def set(self, fingerprint: str, report: dict) -> None:
        try:
            # ex=：幾秒後自動過期，Redis 會自己刪掉
            self.client.set(self.key(fingerprint), json.dumps(report, default=str), ex=self.ttl_seconds)
        except redis.RedisError as exc:
            logger.warning("Redis 寫入失敗，略過報告快取：%s", exc)


def get_report_cache() -> ReportCache:
    return ReportCache(get_redis(), settings.report_cache_ttl_seconds)
