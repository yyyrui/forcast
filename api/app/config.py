"""從環境變數讀取設定。

所有「換環境就會變」的值（資料庫位址、密碼、API key、模型名稱）都放這裡，
程式其他地方只 import `settings`，不直接寫死。
本機用 docker compose 的 environment 傳入，第 3 週在 K8s 改由 ConfigMap / Secret 傳入，程式不用改。
"""

import os
from dataclasses import dataclass
from pathlib import Path

# 本機開發時的預設資料夾：repo 根目錄的 data/（容器裡由 DATA_DIR=/app/data 覆蓋）
_DEFAULT_DATA_DIR = Path(__file__).resolve().parents[2] / "data"


@dataclass(frozen=True)
class Settings:
    mongo_uri: str
    mongo_db: str
    redis_url: str
    max_upload_bytes: int
    # agent 調查時讀取的監控資料（指標、log、部署紀錄）
    data_dir: Path
    # LLM：auto = 有 ANTHROPIC_API_KEY 就呼叫 Claude，沒有就用 mock（不花錢、結果固定）
    llm_provider: str
    llm_model: str
    # 同一個事件的報告在 Redis 保留多久，避免重複呼叫 LLM 花錢
    report_cache_ttl_seconds: int
    # RAG：agent 調查時能不能搜尋 runbook 知識庫。關掉可以比較「有沒有知識庫」報告差在哪
    rag_enabled: bool
    # Discord 推播：webhook 網址等同密碼，放 .env / K8s Secret；空字串 = 不推播
    discord_webhook_url: str
    # 推播訊息裡「查看報告」連結的網址開頭（使用者瀏覽器打開前端的網址）
    public_base_url: str
    # Prometheus 的網址：有設定才能用 POST /detections/prometheus 偵測即時指標（K8s 才有）
    prometheus_url: str
    # K8s：要讀部署紀錄、可以回滾的 Deployment（demo-app）。空字串 = 不在 K8s 裡，改用模擬的部署紀錄
    k8s_target_deployment: str
    k8s_namespace: str

    @property
    def runbook_dir(self) -> Path:
        """runbook 知識庫的資料夾（每份 runbook 一個 Markdown 檔）。"""
        return self.data_dir / "knowledge" / "runbooks"

    @property
    def use_mock_llm(self) -> bool:
        if self.llm_provider == "mock":
            return True
        if self.llm_provider == "anthropic":
            return False
        return not os.getenv("ANTHROPIC_API_KEY")


def load_settings() -> Settings:
    return Settings(
        # 預設值讓你不開 Docker 也能在本機直接 `uvicorn app.main:app` 跑起來
        mongo_uri=os.getenv("MONGO_URI", "mongodb://localhost:27017"),
        mongo_db=os.getenv("MONGO_DB", "aiops"),
        redis_url=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
        max_upload_bytes=int(os.getenv("MAX_UPLOAD_BYTES", str(5 * 1024 * 1024))),
        data_dir=Path(os.getenv("DATA_DIR", str(_DEFAULT_DATA_DIR))),
        llm_provider=os.getenv("LLM_PROVIDER", "auto"),
        # 開發階段用便宜的小模型；正式要更好的推理品質可改成 claude-sonnet-5-5 等
        llm_model=os.getenv("LLM_MODEL", "claude-haiku-5-5"),
        report_cache_ttl_seconds=int(os.getenv("REPORT_CACHE_TTL_SECONDS", str(7 * 24 * 3600))),
        rag_enabled=os.getenv("RAG_ENABLED", "true").strip().lower() in ("1", "true", "yes"),
        discord_webhook_url=os.getenv("DISCORD_WEBHOOK_URL", "").strip(),
        public_base_url=os.getenv("PUBLIC_BASE_URL", "http://localhost:8080"),
        prometheus_url=os.getenv("PROMETHEUS_URL", "").strip(),
        k8s_target_deployment=os.getenv("K8S_TARGET_DEPLOYMENT", "").strip(),
        k8s_namespace=os.getenv("K8S_NAMESPACE", "aiops"),
    )


settings = load_settings()
