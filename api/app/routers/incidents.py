"""事件與 agent 調查報告的查詢。

GET  /incidents                    列出事件（新到舊），可用 dataset_id 篩選
GET  /incidents/{id}               單一事件，含完整報告
POST /incidents/{id}/investigate   重新調查（略過報告快取，一定重新呼叫 LLM）
"""

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pymongo import DESCENDING
from pymongo.database import Database

from app.db import INCIDENTS, get_db
from app.investigation import Investigator, get_investigator
from app.schemas import IncidentOut, IncidentSummary

router = APIRouter(tags=["incidents"])


@router.get("/incidents", response_model=list[IncidentSummary])
def list_incidents(
    dataset_id: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Database = Depends(get_db),
) -> list[IncidentSummary]:
    query = {"dataset_id": dataset_id} if dataset_id else {}
    # projection：列表不需要報告全文，不把它從資料庫搬出來
    cursor = (
        db[INCIDENTS]
        .find(query, {"report": 0})
        .sort([("created_at", DESCENDING), ("peak_time", DESCENDING)])
        .limit(limit)
    )
    return [IncidentSummary(incident_id=doc["_id"], **doc) for doc in cursor]


@router.get("/incidents/{incident_id}", response_model=IncidentOut)
def get_incident(incident_id: str, db: Database = Depends(get_db)) -> IncidentOut:
    doc = db[INCIDENTS].find_one({"_id": incident_id})
    if doc is None:
        raise HTTPException(status_code=404, detail="找不到這個事件")
    return IncidentOut(incident_id=doc["_id"], **doc)


@router.post("/incidents/{incident_id}/investigate", response_model=IncidentOut, status_code=202)
def reinvestigate(
    incident_id: str,
    background_tasks: BackgroundTasks,
    db: Database = Depends(get_db),
    investigator: Investigator = Depends(get_investigator),
) -> IncidentOut:
    doc = db[INCIDENTS].find_one({"_id": incident_id})
    if doc is None:
        raise HTTPException(status_code=404, detail="找不到這個事件")
    if doc["status"] in ("queued", "investigating"):
        raise HTTPException(status_code=409, detail="這個事件正在等待或進行調查")

    db[INCIDENTS].update_one({"_id": incident_id}, {"$set": {"status": "queued", "report": None, "error": None}})
    # force=True：略過報告快取，一定重新呼叫 LLM
    background_tasks.add_task(investigator.run, incident_id, force=True)
    doc = db[INCIDENTS].find_one({"_id": incident_id})
    # 202 Accepted：請求已接受，但工作還沒做完，稍後再查
    return IncidentOut(incident_id=doc["_id"], **doc)
