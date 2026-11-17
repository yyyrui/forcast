"""Redis 連線，以及 Redis 在這個系統裡的兩個角色：

1. 任務佇列（TaskQueue）：API 偵測到事件後把「調查任務」丟進佇列就立刻回應，
   worker 在背景慢慢取出來執行。agent 呼叫 LLM 一次要幾秒到幾十秒，不能讓 API 卡著等。
2. 報告快取（ReportCache）：同一個事件（同指標、同時段）的報告存起來，
   重新上傳同一份資料時直接用，不再呼叫 LLM 花錢。

兩者都不是「資料的正本」，正本在 MongoDB。Redis 掛掉時：
- 快取讀寫失敗只記 log，照常運作
- 佇列寫入失敗會讓事件標成 failed，使用者可以按「重新調查」
"""

import json
import logging
from functools import lru_cache

import redis

from app.config import settings

logger = logging.getLogger(__name__)

QUEUE_KEY = "aiops:investigations"


@lru_cache
def get_redis() -> redis.Redis:
    return redis.Redis.from_url(
        settings.redis_url,
        decode_responses=True,  # 取回來直接是 str，不是 bytes
        socket_connect_timeout=2,
        # 讀取逾時要比 worker 的 BRPOP 等待時間（5 秒）長：BRPOP 本來就會「阻塞等待」，
        # 逾時太短會在等任務時被誤判成斷線（實測：預設值下 worker 一直報 Timeout reading from socket）
        socket_timeout=10,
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


class TaskQueue:
    """用 Redis list 做的簡單佇列：LPUSH 從左邊放、BRPOP 從右邊拿 → 先進先出。"""

    def __init__(self, client: redis.Redis, key: str = QUEUE_KEY) -> None:
        self.client = client
        self.key = key

    def enqueue(self, incident_id: str, force: bool = False) -> None:
        """丟一個調查任務。失敗會丟出 redis.RedisError，由呼叫端決定怎麼處理。
        force=True 表示略過報告快取，一定重新呼叫 LLM。"""
        self.client.lpush(self.key, json.dumps({"incident_id": incident_id, "force": force}))

    def dequeue(self, timeout: int = 5) -> dict | None:
        """阻塞等待最多 timeout 秒；沒有任務就回傳 None，讓 worker 有機會檢查是否該結束。"""
        item = self.client.brpop([self.key], timeout=timeout)
        if item is None:
            return None
        _key, raw = item
        return json.loads(raw)


def get_report_cache() -> ReportCache:
    return ReportCache(get_redis(), settings.report_cache_ttl_seconds)


def get_queue() -> TaskQueue:
    return TaskQueue(get_redis())
