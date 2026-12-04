"""API 的輸入輸出格式（Pydantic）。

FastAPI 會用這些類別：
- 自動檢查請求內容（例如 threshold 超出範圍就回 422）
- 自動產生 /docs 的 Swagger 文件
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

IncidentStatus = Literal["queued", "investigating", "done", "failed"]


class DatasetOut(BaseModel):
    dataset_id: str
    filename: str
    metric: str = Field(description="指標名稱，agent 調查時會用到，例如 latency_p95_ms")
    rows: int
    start: datetime
    end: datetime


class DetectionRequest(BaseModel):
    dataset_id: str
    # ge / le：超出範圍自動回 422，不用自己寫 if
    threshold: float = Field(default=4.0, ge=2.0, le=20.0, description="robust z-score 門檻，越大越嚴格")


class PrometheusDetectionRequest(BaseModel):
    metric: Literal["demo_app_error_rate", "demo_app_latency_p95_ms"] = Field(
        default="demo_app_error_rate", description="要偵測的即時指標（定義在 services/prometheus.py）"
    )
    threshold: float = Field(default=4.0, ge=2.0, le=20.0, description="robust z-score 門檻，越大越嚴格")


class SeriesPoint(BaseModel):
    timestamp: datetime
    value: float
    expected: float = Field(description="趨勢 + 季節性，也就是「正常該有的值」")
    score: float
    is_anomaly: bool


class ToolCall(BaseModel):
    name: str
    input: dict


class Reference(BaseModel):
    doc_id: str = Field(description="runbook id，也就是 data/knowledge/runbooks/ 底下的檔名")
    title: str


class Report(BaseModel):
    summary: str
    probable_cause: str
    evidence: list[str]
    recommendations: list[str]
    confidence: Literal["low", "medium", "high"]
    # 預設空清單：加上 RAG 之前產生的舊報告（MongoDB、Redis 裡的）沒有這個欄位，讀出來才不會出錯
    references: list[Reference] = Field(
        default_factory=list, description="報告參考的 runbook，只會包含調查過程中實際查到的"
    )
    model: str = Field(description="產生報告的模型；mock 表示沒有呼叫 LLM")
    tool_calls: list[ToolCall] = Field(description="agent 調查過程呼叫了哪些工具，方便檢查它的推理依據")
    input_tokens: int = 0
    output_tokens: int = 0
    generated_at: datetime
    from_cache: bool = Field(default=False, description="true 表示直接取自 Redis 報告快取，沒有呼叫 LLM")


class RelatedDeployment(BaseModel):
    """規則找到的相關部署：事件開始前 15 分鐘內最近的一次。只代表時間吻合，不代表因果。"""

    timestamp: datetime
    service: str
    version: str
    commit: str | None = None
    author: str | None = None
    description: str = ""
    minutes_after_deploy: float = Field(description="部署後幾分鐘開始異常")
    revision: int | None = Field(default=None, description="K8s 的 revision；只有讀 K8s 部署紀錄時才有，回滾用")


class IncidentSummary(BaseModel):
    incident_id: str
    dataset_id: str
    metric: str
    start: datetime
    end: datetime
    peak_time: datetime
    peak_value: float
    expected: float
    score: float
    direction: Literal["spike", "drop"]
    points: int
    status: IncidentStatus
    created_at: datetime
    # 預設 None：沒有相關部署，或是加上這個功能之前建立的事件
    related_deployment: RelatedDeployment | None = None


class Rollback(BaseModel):
    from_revision: int
    to_revision: int
    note: str
    at: datetime


class IncidentOut(IncidentSummary):
    report: Report | None = None
    error: str | None = None
    rollback: Rollback | None = Field(default=None, description="按過「回滾」才有")


class DetectionOut(BaseModel):
    detection_id: str
    dataset_id: str
    metric: str
    method: str
    threshold: float
    step_seconds: int
    created_at: datetime
    points: list[SeriesPoint]
    incidents: list[IncidentSummary]
