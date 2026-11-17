"""從環境變數讀取設定。

所有「換環境就會變」的值（資料庫位址、密碼、快取秒數）都放這裡，
程式其他地方只 import `settings`，不直接寫死。
本機用 docker compose 的 environment 傳入，第 3 週在 K8s 改由 ConfigMap / Secret 傳入，程式不用改。
"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    mongo_uri: str
    mongo_db: str
    redis_url: str
    cache_ttl_seconds: int
    max_upload_bytes: int


def load_settings() -> Settings:
    return Settings(
        # 預設值讓你不開 Docker 也能在本機直接 `uvicorn app.main:app` 跑起來
        mongo_uri=os.getenv("MONGO_URI", "mongodb://localhost:27017"),
        mongo_db=os.getenv("MONGO_DB", "forecast"),
        redis_url=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
        cache_ttl_seconds=int(os.getenv("CACHE_TTL_SECONDS", "3600")),
        max_upload_bytes=int(os.getenv("MAX_UPLOAD_BYTES", str(5 * 1024 * 1024))),
    )


settings = load_settings()
