"""FastAPI 入口：建立 app、註冊路由。"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from pymongo.errors import PyMongoError

from app.db import INCIDENTS, get_db
from app.routers import datasets, detections, incidents

# uvicorn 只設定它自己的 log；這行讓 app.* 的 log（調查進度、推播結果）也印出來
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

INTERRUPTED = "API 重新啟動，調查中斷，請按「重新調查」"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """啟動時：把上次沒做完的調查標成失敗。

    調查在 API 行程裡的背景執行，API 重新啟動時，做到一半的調查就沒了，
    事件會永遠停在「等待中／調查中」。所以啟動時把它們改成 failed，使用者按「重新調查」即可。
    （前提是 API 只有一個副本；開多個副本時，這裡會把別的副本正在做的也標成失敗）
    """
    try:
        result = get_db()[INCIDENTS].update_many(
            {"status": {"$in": ["queued", "investigating"]}},
            {"$set": {"status": "failed", "error": INTERRUPTED}},
        )
        if result.modified_count:
            logger.warning("%d 個事件的調查因 API 重新啟動而中斷", result.modified_count)
    except PyMongoError as exc:
        # MongoDB 還沒好也要讓 API 起來：/health 要能回應，K8s 才不會一直重啟它
        logger.warning("啟動時無法連線 MongoDB，略過中斷調查的檢查：%s", exc)
    yield


app = FastAPI(
    title="AIOps Incident Investigator",
    description="上傳監控指標 CSV，統計方法偵測異常，AI agent 調查原因並產生事件報告。",
    version="0.3.0",
    lifespan=lifespan,
)

app.include_router(datasets.router)
app.include_router(detections.router)
app.include_router(incidents.router)


@app.get("/health", tags=["system"])
def health() -> dict:
    """健康檢查。只確認 API 行程活著，不檢查資料庫，
    避免 MongoDB 短暫斷線時 K8s 把 API 也一起重啟（liveness probe 會打這裡）。"""
    return {"status": "ok"}
