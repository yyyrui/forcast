# API 與 worker 共用這個 image，只是啟動指令不同（見 docker-compose.yml）
# build context 是 repo 根目錄（因為要把 data/simulated 一起打包），所以路徑都從根目錄算起
FROM python:3.12-slim

# 不產生 .pyc；log 直接輸出不暫存（docker logs 才看得到即時訊息）
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/app/data

WORKDIR /app

# 先只複製 requirements.txt 再安裝：
# 程式碼改了但套件沒變時，Docker 會沿用這一層的快取，不用每次重裝 pandas/statsmodels
COPY api/requirements.txt .
RUN pip install -r requirements.txt

# agent 調查時讀取的模擬監控資料（指標、log、部署紀錄）
COPY data/simulated ./data/simulated
# RAG 知識庫（runbook）跟著 image 走：改 runbook = 新版 image，和程式碼一樣經過 CI 測試才上線
COPY data/knowledge ./data/knowledge
COPY api/app ./app

# 不用 root 跑服務，降低容器被攻破時的影響範圍（第 2 週 Trivy 掃描也會看這點）
RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000

# 預設啟動 API；worker 在 compose 裡用 command 覆蓋成 python -m app.worker
# 0.0.0.0：接受容器外部的連線（預設 127.0.0.1 只有容器自己連得到）
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
