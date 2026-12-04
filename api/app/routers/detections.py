"""偵測異常，並在背景讓 agent 調查每個新事件。兩個資料來源：

POST /detections             對上傳的 CSV（或內建範例）偵測
POST /detections/prometheus  從 Prometheus 查 demo-app 最近 3 小時的即時指標再偵測（K8s CronJob 每 5 分鐘呼叫）

流程：
1. 取得資料，用統計方法偵測異常（快，同步完成）
2. 每個異常事件用規則標出相關部署（事件前 15 分鐘內），寫進 MongoDB（狀態 queued）
3. 立刻回應；回應送出後，BackgroundTasks 才在背景逐一調查新事件
前端拿到回應後就能先畫圖，再輪詢 GET /incidents 看報告是否完成。
"""

import hashlib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial

import pandas as pd
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pymongo.database import Database

from app.config import settings
from app.db import DATASETS, DETECTIONS, INCIDENTS, get_db
from app.investigation import Investigator, get_investigator
from app.routers.datasets import TIME_FORMAT
from app.schemas import DetectionOut, DetectionRequest, IncidentSummary, PrometheusDetectionRequest, SeriesPoint
from app.services import detector, prometheus
from app.services.csv_loader import MIN_ROWS
from app.services.deployments import get_deployments, related_deployment

router = APIRouter(tags=["detections"])


def _utc(ts: pd.Timestamp) -> datetime:
    return ts.to_pydatetime().replace(tzinfo=UTC)


def _fingerprint(metric: str, inc: detector.Incident) -> str:
    """事件指紋：同一個指標、同一個時段 → 同一個事件。
    用來當報告快取的 key：同一份資料重新上傳，不會重複呼叫 LLM。"""
    raw = f"{metric}|{inc.start.isoformat()}|{inc.end.isoformat()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def get_live_metrics() -> Callable[[str], pd.DataFrame] | None:
    """查即時指標的函式；沒有設定 PROMETHEUS_URL（例如用 docker compose 跑）時是 None。
    用 Depends 取得，測試時可以換成回傳假資料的函式。"""
    if not settings.prometheus_url:
        return None
    return partial(prometheus.query_range, settings.prometheus_url)


@router.post("/detections", response_model=DetectionOut)
def create_detection(
    req: DetectionRequest,
    background_tasks: BackgroundTasks,
    db: Database = Depends(get_db),
    investigator: Investigator = Depends(get_investigator),
    deployments: list[dict] = Depends(get_deployments),
) -> DetectionOut:
    dataset = db[DATASETS].find_one({"_id": req.dataset_id})
    if dataset is None:
        raise HTTPException(status_code=404, detail="找不到這個 dataset_id")

    history = pd.DataFrame(dataset["data"])
    history["timestamp"] = pd.to_datetime(history["timestamp"])
    result = detector.detect(history, threshold=req.threshold)
    return _save_incidents(
        db,
        req.dataset_id,
        dataset["metric"],
        req.threshold,
        result,
        result.incidents,
        deployments,
        background_tasks,
        investigator,
    )


@router.post("/detections/prometheus", response_model=DetectionOut)
def detect_from_prometheus(
    req: PrometheusDetectionRequest,
    background_tasks: BackgroundTasks,
    db: Database = Depends(get_db),
    investigator: Investigator = Depends(get_investigator),
    deployments: list[dict] = Depends(get_deployments),
    live_metrics: Callable[[str], pd.DataFrame] | None = Depends(get_live_metrics),
) -> DetectionOut:
    if live_metrics is None:
        raise HTTPException(status_code=503, detail="沒有設定 PROMETHEUS_URL（只有 K8s 部署才有 Prometheus）")
    try:
        history = live_metrics(req.metric)
    except prometheus.PrometheusError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if len(history) < MIN_ROWS:
        raise HTTPException(status_code=409, detail=f"資料不足：只有 {len(history)} 個點，至少要 {MIN_ROWS} 個")

    # 每個指標固定一個 dataset，每次偵測覆蓋成最新 3 小時的資料；事件也就固定掛在同一個 dataset 下
    dataset_id = f"prom-{req.metric}"
    db[DATASETS].replace_one(
        {"_id": dataset_id},
        {
            "filename": "Prometheus",
            "metric": req.metric,
            "rows": len(history),
            "start": _utc(history["timestamp"].iloc[0]),
            "end": _utc(history["timestamp"].iloc[-1]),
            "data": [
                {"timestamp": ts.strftime(TIME_FORMAT), "value": float(v)}
                for ts, v in zip(history["timestamp"], history["value"], strict=True)
            ],
            "created_at": datetime.now(UTC),
        },
        upsert=True,
    )

    spec = prometheus.METRICS[req.metric]
    result = detector.detect(history, threshold=req.threshold, live=True, min_scale=spec.min_scale)
    # 錯誤率、回應時間越高越糟：只看升高。回滾後「降回正常」不是事件
    spikes = [inc for inc in result.incidents if inc.direction == "spike"]
    return _save_incidents(
        db, dataset_id, req.metric, req.threshold, result, spikes, deployments, background_tasks, investigator
    )


def _save_incidents(
    db: Database,
    dataset_id: str,
    metric: str,
    threshold: float,
    result: detector.DetectionResult,
    found: list[detector.Incident],
    deployments: list[dict],
    background_tasks: BackgroundTasks,
    investigator: Investigator,
) -> DetectionOut:
    now = datetime.now(UTC)
    incident_ids = []
    for inc in found:
        # 同一個 dataset 已經有時間重疊的事件 → 視為同一個事件，只延長結束時間，不重複調查與推播。
        # CronJob 每 5 分鐘偵測一次，還在進行中的事件每次都會再被找到一次，靠這裡合併
        existing = db[INCIDENTS].find_one(
            {"dataset_id": dataset_id, "start": {"$lte": _utc(inc.end)}, "end": {"$gte": _utc(inc.start)}}
        )
        if existing is not None:
            db[INCIDENTS].update_one({"_id": existing["_id"]}, {"$max": {"end": _utc(inc.end)}})
            incident_ids.append(existing["_id"])
            continue

        fingerprint = _fingerprint(metric, inc)
        incident_id = hashlib.sha256(f"{dataset_id}|{fingerprint}".encode()).hexdigest()[:16]
        incident_ids.append(incident_id)
        doc = {
            "dataset_id": dataset_id,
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
            # 回應送出後才執行，所以前端不用等 LLM；多個事件會依序調查
            background_tasks.add_task(investigator.run, incident_id)

    detection_id = uuid.uuid4().hex
    db[DETECTIONS].insert_one(
        {
            "_id": detection_id,
            "dataset_id": dataset_id,
            "metric": metric,
            "method": detector.METHOD_NAME,
            "threshold": threshold,
            "incident_ids": incident_ids,
            "created_at": now,
        }
    )

    # 回傳事件目前的狀態（重複偵測時，有些事件可能早就調查完了）
    stored = {d["_id"]: d for d in db[INCIDENTS].find({"_id": {"$in": incident_ids}}, {"report": 0})}
    incidents = [
        IncidentSummary(incident_id=iid, **stored[iid]) for iid in dict.fromkeys(incident_ids) if iid in stored
    ]

    return DetectionOut(
        detection_id=detection_id,
        dataset_id=dataset_id,
        metric=metric,
        method=detector.METHOD_NAME,
        threshold=threshold,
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
