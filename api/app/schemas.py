"""API 的輸入輸出格式（Pydantic）。

FastAPI 會用這些類別：
- 自動檢查請求內容（例如 horizon 超出範圍就回 422）
- 自動產生 /docs 的 Swagger 文件
"""

from datetime import date, datetime

from pydantic import BaseModel, Field


class DatasetOut(BaseModel):
    dataset_id: str
    filename: str
    rows: int
    start_date: date
    end_date: date
