"""FastAPI 入口：建立 app、註冊路由。"""

from fastapi import FastAPI

from app.routers import datasets, detections, incidents

app = FastAPI(
    title="AIOps Incident Investigator",
    description="上傳監控指標 CSV，統計方法偵測異常，AI agent 調查原因並產生事件報告。",
    version="0.2.0",
)

app.include_router(datasets.router)
app.include_router(detections.router)
app.include_router(incidents.router)


@app.get("/health", tags=["system"])
def health() -> dict:
    """健康檢查。只確認 API 行程活著，不檢查資料庫，
    避免 MongoDB 短暫斷線時 K8s 把 API 也一起重啟（第 3 週的 liveness probe 會打這裡）。"""
    return {"status": "ok"}
