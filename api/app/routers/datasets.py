"""POST /datasets：上傳 CSV。"""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from pymongo.database import Database

from app.config import settings
from app.db import DATASETS, get_db
from app.schemas import DatasetOut
from app.services.csv_loader import CSVValidationError, load_csv

router = APIRouter(tags=["datasets"])


@router.post("/datasets", response_model=DatasetOut, status_code=201)
def upload_dataset(file: UploadFile, db: Database = Depends(get_db)) -> DatasetOut:
    # 多讀 1 byte：讀到超過上限就知道檔案太大，不用把整個大檔讀進記憶體
    raw = file.file.read(settings.max_upload_bytes + 1)
    if len(raw) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="檔案太大")

    try:
        df = load_csv(raw)
    except CSVValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    dataset_id = uuid.uuid4().hex
    doc = {
        "_id": dataset_id,
        "filename": file.filename or "upload.csv",
        "rows": len(df),
        "start_date": df["date"].iloc[0].strftime("%Y-%m-%d"),
        "end_date": df["date"].iloc[-1].strftime("%Y-%m-%d"),
        # 資料直接存在同一份文件裡；5 MB 的 CSV 遠小於 MongoDB 單一文件 16 MB 的上限
        "data": [
            {"date": d.strftime("%Y-%m-%d"), "value": float(v)}
            for d, v in zip(df["date"], df["value"], strict=True)
        ],
        "created_at": datetime.now(UTC),
    }
    db[DATASETS].insert_one(doc)

    return DatasetOut(
        dataset_id=dataset_id,
        filename=doc["filename"],
        rows=doc["rows"],
        start_date=doc["start_date"],
        end_date=doc["end_date"],
    )
