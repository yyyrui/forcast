"""FastAPI 入口：建立 app、註冊路由。"""

from fastapi import FastAPI

from app.routers import datasets, forecasts

app = FastAPI(
    title="Demand Forecast Platform",
    description="上傳銷售資料 CSV，取得未來 N 天的預測值與 80% 預測區間。",
    version="0.1.0",
)

app.include_router(datasets.router)
app.include_router(forecasts.router)


@app.get("/health", tags=["system"])
def health() -> dict:
    """健康檢查。只確認 API 行程活著，不檢查資料庫，
    避免 MongoDB 短暫斷線時 K8s 把 API 也一起重啟（第 3 週的 liveness probe 會打這裡）。"""
    return {"status": "ok"}
