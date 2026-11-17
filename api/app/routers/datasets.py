"""POST /datasets：上傳指標 CSV。"""

import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from pymongo.database import Database

from app.config import settings
from app.db import DATASETS, get_db
from app.schemas import DatasetOut
from app.services.csv_loader import CSVValidationError, load_csv

router = APIRouter(tags=["datasets"])

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def _metric_name(raw: str | None, filename: str) -> str:
    """指標名稱：沒填就用檔名（去掉副檔名），只留英數與底線，例如 latency_p95_ms。"""
    name = (raw or Path(filename).stem).strip().lower()
    return re.sub(r"[^a-z0-9_]+", "_", name).strip("_") or "metric"


def _samples_dir() -> Path:
    return settings.data_dir / "simulated" / "metrics"


@router.get("/samples", response_model=list[str])
def list_samples() -> list[str]:
    """內建的範例指標（模擬監控資料），前端可以一鍵載入，不用自己找 CSV。"""
    return sorted(p.stem for p in _samples_dir().glob("*.csv"))


@router.post("/datasets/samples/{name}", response_model=DatasetOut, status_code=201)
def load_sample(name: str, db: Database = Depends(get_db)) -> DatasetOut:
    # 只接受清單裡的名稱，避免 ../ 之類的路徑跳出資料夾
    if name not in list_samples():
        raise HTTPException(status_code=404, detail="沒有這個範例")
    raw = (_samples_dir() / f"{name}.csv").read_bytes()
    return _save_dataset(raw, filename=f"{name}.csv", metric=name, db=db)


@router.post("/datasets", response_model=DatasetOut, status_code=201)
def upload_dataset(
    file: UploadFile,
    metric: str | None = Form(default=None, description="指標名稱，不填就用檔名"),
    db: Database = Depends(get_db),
) -> DatasetOut:
    # 多讀 1 byte：讀到超過上限就知道檔案太大，不用把整個大檔讀進記憶體
    raw = file.file.read(settings.max_upload_bytes + 1)
    if len(raw) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="檔案太大")
    return _save_dataset(raw, filename=file.filename or "upload.csv", metric=metric, db=db)


def _save_dataset(raw: bytes, filename: str, metric: str | None, db: Database) -> DatasetOut:
    try:
        df = load_csv(raw)
    except CSVValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # csv_loader 已經把時間統一成 UTC，這裡補上時區標記再存，MongoDB 讀回來才不會誤判
    start = df["timestamp"].iloc[0].to_pydatetime().replace(tzinfo=UTC)
    end = df["timestamp"].iloc[-1].to_pydatetime().replace(tzinfo=UTC)
    doc = {
        "_id": uuid.uuid4().hex,
        "filename": filename,
        "metric": _metric_name(metric, filename),
        "rows": len(df),
        "start": start,
        "end": end,
        # 資料直接存在同一份文件裡；5 MB 的 CSV 遠小於 MongoDB 單一文件 16 MB 的上限
        "data": [
            {"timestamp": ts.strftime(TIME_FORMAT), "value": float(v)}
            for ts, v in zip(df["timestamp"], df["value"], strict=True)
        ],
        "created_at": datetime.now(UTC),
    }
    db[DATASETS].insert_one(doc)

    return DatasetOut(
        dataset_id=doc["_id"],
        filename=doc["filename"],
        metric=doc["metric"],
        rows=doc["rows"],
        start=start,
        end=end,
    )
