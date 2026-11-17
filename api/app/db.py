"""MongoDB 連線。

MongoClient 內建連線池，整個行程共用一個就好，所以用 lru_cache 讓它只建立一次。
路由透過 FastAPI 的 Depends(get_db) 取得資料庫，第 2 週寫測試時可以用
app.dependency_overrides 換成假的資料庫。
"""

from functools import lru_cache

from pymongo import MongoClient
from pymongo.database import Database

from app.config import settings

DATASETS = "datasets"  # 上傳的指標資料
DETECTIONS = "detections"  # 每次偵測的紀錄
INCIDENTS = "incidents"  # 偵測出的事件，以及 agent 寫的調查報告


@lru_cache
def get_client() -> MongoClient:
    # serverSelectionTimeoutMS：連不上時 3 秒就報錯，不要讓請求卡 30 秒（預設值）
    # tz_aware：讀回來的時間帶 UTC 時區，前端才能正確換算成台灣時間
    return MongoClient(settings.mongo_uri, serverSelectionTimeoutMS=3000, tz_aware=True)


def get_db() -> Database:
    return get_client()[settings.mongo_db]
