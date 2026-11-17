"""API 的輸入輸出格式（Pydantic）。

FastAPI 會用這些類別：
- 自動檢查請求內容（例如 horizon 超出範圍就回 422）
- 自動產生 /docs 的 Swagger 文件
"""

from datetime import date, datetime

from pydantic import BaseModel, Field


MAX_HORIZON = 180


class DatasetOut(BaseModel):
    dataset_id: str
    filename: str
    rows: int
    start_date: date
    end_date: date


class ForecastRequest(BaseModel):
    dataset_id: str
    # ge / le：小於 1 或大於 180 會自動回 422，不用自己寫 if
    horizon: int = Field(ge=1, le=MAX_HORIZON, description="預測天數")


class HistoryPoint(BaseModel):
    date: date
    value: float


class ForecastPoint(BaseModel):
    date: date
    mean: float
    lower: float
    upper: float


class ForecastSummary(BaseModel):
    """預測紀錄列表用，不含完整數列，回傳比較小。"""

    forecast_id: str
    dataset_id: str
    filename: str
    horizon: int
    model: str
    created_at: datetime


class ForecastOut(BaseModel):
    forecast_id: str
    dataset_id: str
    filename: str
    horizon: int
    model: str
    level: float
    created_at: datetime
    cached: bool = Field(description="true 表示這次結果來自 Redis 快取")
    history: list[HistoryPoint]
    forecast: list[ForecastPoint]
