FROM python:3.12-slim

# 不產生 .pyc；log 直接輸出不暫存（docker logs 才看得到即時訊息）
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# 先只複製 requirements.txt 再安裝：
# 程式碼改了但套件沒變時，Docker 會沿用這一層的快取，不用每次重裝 pandas/statsmodels
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app

# 不用 root 跑服務，降低容器被攻破時的影響範圍（第 2 週 Trivy 掃描也會看這點）
RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000

# 0.0.0.0：接受容器外部的連線（預設 127.0.0.1 只有容器自己連得到）
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
