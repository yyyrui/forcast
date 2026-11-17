"""POST /forecast：對某個資料集做預測。"""

import uuid
from datetime import UTC, datetime

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException
from pymongo.database import Database

from app.cache import ForecastCache, get_cache
from app.db import DATASETS, FORECASTS, get_db
from app.schemas import ForecastOut, ForecastRequest
from app.services import model

router = APIRouter(tags=["forecasts"])

LEVEL = 0.8  # 80% 預測區間


@router.post("/forecast", response_model=ForecastOut)
def create_forecast(
    req: ForecastRequest,
    db: Database = Depends(get_db),
    cache: ForecastCache = Depends(get_cache),
) -> ForecastOut:
    # 1. 先查 Redis：有快取就直接回傳，不碰 MongoDB 也不重算
    cached = cache.get(req.dataset_id, req.horizon)
    if cached is not None:
        out = ForecastOut.model_validate_json(cached)
        out.cached = True
        return out

    # 2. 沒有快取：從 MongoDB 讀資料集
    dataset = db[DATASETS].find_one({"_id": req.dataset_id})
    if dataset is None:
        raise HTTPException(status_code=404, detail="找不到這個 dataset_id")

    history = pd.DataFrame(dataset["data"])
    history["date"] = pd.to_datetime(history["date"])

    # 3. 計算預測
    result = model.forecast(history, req.horizon, level=LEVEL)

    # 4. 結果寫回 MongoDB（永久紀錄）與 Redis（短期快取）

    record = {
        "_id": uuid.uuid4().hex,
        "dataset_id": req.dataset_id,
        "filename": dataset["filename"],
        "horizon": req.horizon,
        "model": model.MODEL_NAME,
        "level": LEVEL,
        "created_at": datetime.now(UTC),
        "forecast": [
            {
                "date": row.date.strftime("%Y-%m-%d"),
                "mean": round(float(row.mean), 4),
                "lower": round(float(row.lower), 4),
                "upper": round(float(row.upper), 4),
            }
            for row in result.itertuples(index=False)
        ],
    }
    db[FORECASTS].insert_one(record)

    out = ForecastOut(
        forecast_id=record["_id"],
        dataset_id=record["dataset_id"],
        filename=record["filename"],
        horizon=record["horizon"],
        model=record["model"],
        level=record["level"],
        created_at=record["created_at"],
        cached=False,
        history=dataset["data"],
        forecast=record["forecast"],
    )
    cache.set(req.dataset_id, req.horizon, out.model_dump_json())
    return out
