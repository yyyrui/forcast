"""POST /forecast：對某個資料集做預測。"""

import uuid
from datetime import UTC, datetime

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException
from pymongo.database import Database

from app.db import DATASETS, FORECASTS, get_db
from app.schemas import ForecastOut, ForecastRequest
from app.services import model

router = APIRouter(tags=["forecasts"])

LEVEL = 0.8  # 80% 預測區間


@router.post("/forecast", response_model=ForecastOut)
def create_forecast(req: ForecastRequest, db: Database = Depends(get_db)) -> ForecastOut:
    dataset = db[DATASETS].find_one({"_id": req.dataset_id})
    if dataset is None:
        raise HTTPException(status_code=404, detail="找不到這個 dataset_id")

    history = pd.DataFrame(dataset["data"])
    history["date"] = pd.to_datetime(history["date"])

    result = model.forecast(history, req.horizon, level=LEVEL)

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

    return ForecastOut(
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
