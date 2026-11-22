"""POST /detections：對某個資料集做異常偵測，並把每個事件丟進佇列讓 agent 調查。

流程：
1. 從 MongoDB 讀資料集，用統計方法偵測異常（快，同步完成）
2. 每個異常事件用規則標出相關部署（事件前 15 分鐘內），寫進 MongoDB（狀態 queued）
3. 把事件 ID 丟進 Redis 佇列，立刻回應；agent 由 worker 在背景執行
前端拿到回應後就能先畫圖，再輪詢 GET /incidents 看報告是否完成。
"""

import hashlib
import logging
import uuid
from datetime import UTC, datetime

import pandas as pd
import redis
from fastapi import APIRouter, Depends, HTTPException
from pymongo.database import Database

from app.cache import TaskQueue, get_queue
from app.db import DATASETS, DETECTIONS, INCIDENTS, get_db
from app.schemas import DetectionOut, DetectionRequest, IncidentSummary, SeriesPoint
from app.services import detector
from app.services.deployments import get_deployments, related_deployment

logger = logging.getLogger(__name__)
router = APIRouter(tags=["detections"])


def _utc(ts: pd.Timestamp) -> datetime:
    return ts.to_pydatetime().replace(tzinfo=UTC)


def _fingerprint(metric: str, inc: detector.Incident) -> str:
    """事件指紋：同一個指標、同一個時段 → 同一個事件。
    用來當報告快取的 key：同一份資料重新上傳，不會重複呼叫 LLM。"""
    raw = f"{metric}|{inc.start.isoformat()}|{inc.end.isoformat()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


@router.post("/detections", response_model=DetectionOut)
def create_detection(
    req: DetectionRequest,
    db: Database = Depends(get_db),
    queue: TaskQueue = Depends(get_queue),
    deployments: list[dict] = Depends(get_deployments),
) -> DetectionOut:
    dataset = db[DATASETS].find_one({"_id": req.dataset_id})
    if dataset is None:
        raise HTTPException(status_code=404, detail="找不到這個 dataset_id")

    history = pd.DataFrame(dataset["data"])
    history["timestamp"] = pd.to_datetime(history["timestamp"])
    result = detector.detect(history, threshold=req.threshold)

    now = datetime.now(UTC)
    metric = dataset["metric"]
    incident_ids = []
    for inc in result.incidents:
        fingerprint = _fingerprint(metric, inc)
        # 事件 ID 由「資料集 + 指紋」決定：同一份資料重複按偵測，不會產生重複事件、也不會重複排隊
        incident_id = hashlib.sha256(f"{req.dataset_id}|{fingerprint}".encode()).hexdigest()[:16]
        incident_ids.append(incident_id)
        doc = {
            "dataset_id": req.dataset_id,
            "metric": metric,
            "fingerprint": fingerprint,
            "start": _utc(inc.start),
            "end": _utc(inc.end),
            "peak_time": _utc(inc.peak_time),
            "peak_value": inc.peak_value,
            "expected": inc.expected,
            "score": inc.score,
            "direction": inc.direction,
            "points": inc.points,
            "related_deployment": related_deployment(deployments, inc.start),
            "status": "queued",
            "report": None,
            "error": None,
            "created_at": now,
        }
        # $setOnInsert：只有「新事件」才寫入；已經存在的（可能已經調查完）保持原樣
        write = db[INCIDENTS].update_one({"_id": incident_id}, {"$setOnInsert": doc}, upsert=True)
        if write.upserted_id is not None:
            try:
                queue.enqueue(incident_id)
            except redis.RedisError as exc:
                logger.error("無法把事件 %s 加入佇列：%s", incident_id, exc)
                db[INCIDENTS].update_one(
                    {"_id": incident_id},
                    {"$set": {"status": "failed", "error": "無法加入調查佇列（Redis 無法連線），請稍後按「重新調查」"}},
                )

    detection_id = uuid.uuid4().hex
    db[DETECTIONS].insert_one(
        {
            "_id": detection_id,
            "dataset_id": req.dataset_id,
            "metric": metric,
            "method": detector.METHOD_NAME,
            "threshold": req.threshold,
            "incident_ids": incident_ids,
            "created_at": now,
        }
    )

    # 回傳事件目前的狀態（重複偵測時，有些事件可能早就調查完了）
    stored = {d["_id"]: d for d in db[INCIDENTS].find({"_id": {"$in": incident_ids}}, {"report": 0})}
    incidents = [
        IncidentSummary(incident_id=iid, **stored[iid]) for iid in incident_ids if iid in stored
    ]

    return DetectionOut(
        detection_id=detection_id,
        dataset_id=req.dataset_id,
        metric=metric,
        method=detector.METHOD_NAME,
        threshold=req.threshold,
        step_seconds=result.step_seconds,
        created_at=now,
        points=[
            SeriesPoint(
                timestamp=_utc(row.timestamp),
                value=round(float(row.value), 4),
                expected=round(float(row.expected), 4),
                score=round(float(row.score), 2),
                is_anomaly=bool(row.is_anomaly),
            )
            for row in result.points.itertuples(index=False)
        ],
        incidents=incidents,
    )
