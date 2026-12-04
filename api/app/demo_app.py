"""被監控的示範服務（demo-app）：一個很小的「訂單 API」，用來示範整個 AIOps 流程。

為什麼另外做一個服務，不直接監控 AIOps 的 API：監控系統不能和被監控的服務綁在一起，
服務壞掉時，偵測、通知、回滾也要能正常運作。

- GET /orders：假的業務 API，traffic Pod 會一直打它
- GET /metrics：Prometheus 格式的指標（請求數、狀態碼、回應時間），由 prometheus-fastapi-instrumentator 產生
- 「壞版本」：環境變數 FAULT_RATE=0.3 → 30% 的請求回 500
    kubectl -n aiops set env deployment/demo-app FAULT_RATE=0.3   # 部署壞版本
  set env 會改到 Pod 範本，K8s 視為一次新的部署（新的 revision），所以回滾得回來

和 API 共用同一個 image，K8s 裡用不同的啟動指令：uvicorn app.demo_app:app
"""

import os
import random
import time

from fastapi import FastAPI, HTTPException
from prometheus_fastapi_instrumentator import Instrumentator

FAULT_RATE = float(os.getenv("FAULT_RATE", "0"))
APP_VERSION = os.getenv("APP_VERSION", "dev")

app = FastAPI(title="demo-app", description="被 AIOps 監控的示範服務")


@app.get("/orders")
def list_orders() -> dict:
    if random.random() < FAULT_RATE:
        raise HTTPException(status_code=500, detail="模擬故障：壞版本")
    time.sleep(random.uniform(0.01, 0.05))  # 模擬查資料庫的時間，讓回應時間有正常的波動
    return {"version": APP_VERSION, "orders": [{"id": 1, "amount": 120}, {"id": 2, "amount": 80}]}


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


# 每個請求自動記錄：http_requests_total（依路徑、方法、狀態碼分類）、http_request_duration_*（回應時間）
# /metrics 與 /health 不記：Prometheus 抓取和 K8s probe 不是使用者的請求，算進去會稀釋錯誤率
Instrumentator(excluded_handlers=["/metrics", "/health"]).instrument(app).expose(app)
