"""Redis 連線與快取讀寫。

同一個資料集、同樣天數，預測結果一定一樣，所以算過一次就存進 Redis，
key = forecast:<dataset_id>:<horizon>，過期時間預設 1 小時。

快取是「加速用的」，不是必要元件：Redis 掛掉時只記 log，照樣去算，
不讓整個 API 跟著壞掉。
"""

import logging
from functools import lru_cache

import redis

from app.config import settings

logger = logging.getLogger(__name__)


class ForecastCache:
    def __init__(self, client: redis.Redis, ttl_seconds: int) -> None:
        self.client = client
        self.ttl_seconds = ttl_seconds

    @staticmethod
    def key(dataset_id: str, horizon: int) -> str:
        return f"forecast:{dataset_id}:{horizon}"

    def get(self, dataset_id: str, horizon: int) -> str | None:
        try:
            return self.client.get(self.key(dataset_id, horizon))
        except redis.RedisError as exc:
            logger.warning("Redis 讀取失敗，略過快取：%s", exc)
            return None

    def set(self, dataset_id: str, horizon: int, value: str) -> None:
        try:
            # ex=：幾秒後自動過期，Redis 會自己刪掉，不用另外清
            self.client.set(self.key(dataset_id, horizon), value, ex=self.ttl_seconds)
        except redis.RedisError as exc:
            logger.warning("Redis 寫入失敗，略過快取：%s", exc)


@lru_cache
def get_cache() -> ForecastCache:
    client = redis.Redis.from_url(
        settings.redis_url,
        decode_responses=True,  # 取回來直接是 str，不是 bytes
        socket_timeout=1,  # Redis 沒回應時 1 秒就放棄，改走「直接計算」
        socket_connect_timeout=1,
    )
    return ForecastCache(client, settings.cache_ttl_seconds)
