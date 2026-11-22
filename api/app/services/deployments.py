"""部署紀錄，以及「規則式部署關聯」。

規則：事件開始前 15 分鐘內（含開始當下）有部署，就把最近的那一次標在事件上，
例如「異常始於 api v2.3.0 部署後 5 分鐘」。

為什麼用規則，不交給 agent：結果可解釋、可重現，每次都一樣，也不花 LLM 費用。
限制：規則只代表「時間吻合」，不代表因果。
- 部署剛好和無關的事件同時發生（例如行銷活動），規則一樣會標上
- 同一時段有好幾個服務部署時，只標出離事件最近的那一個

部署紀錄目前讀 data/simulated/deployments.json（模擬資料）。
之後改讀 K8s Deployment 的版本歷史時，只要改 load_deployments()；agent 的 list_deployments 也用同一份。
"""

import json
from datetime import UTC
from functools import lru_cache
from pathlib import Path

import pandas as pd

from app.config import settings

CORRELATION_WINDOW = pd.Timedelta(minutes=15)


def load_deployments(path: Path) -> list[dict]:
    """讀部署紀錄並依時間排序。檔案不存在時回傳空清單（沒有部署資料的環境也能偵測）。"""
    if not path.exists():
        return []
    deployments = json.loads(path.read_text(encoding="utf-8"))
    return sorted(deployments, key=lambda d: pd.Timestamp(d["timestamp"]))


@lru_cache
def get_deployments() -> list[dict]:
    return load_deployments(settings.data_dir / "simulated" / "deployments.json")


def _naive_utc(ts) -> pd.Timestamp:
    """統一成「不帶時區的 UTC」：部署紀錄與偵測器的時間都是這種格式。"""
    ts = pd.Timestamp(ts)
    return ts.tz_convert("UTC").tz_localize(None) if ts.tzinfo is not None else ts


def related_deployment(deployments: list[dict], incident_start) -> dict | None:
    """事件開始前 15 分鐘內最近的一次部署；沒有就回傳 None。"""
    start = _naive_utc(incident_start)
    candidates = [
        d for d in deployments if start - CORRELATION_WINDOW <= _naive_utc(d["timestamp"]) <= start
    ]
    if not candidates:
        return None

    latest = max(candidates, key=lambda d: _naive_utc(d["timestamp"]))
    deployed_at = _naive_utc(latest["timestamp"])
    return {
        "timestamp": deployed_at.to_pydatetime().replace(tzinfo=UTC),  # 存進 MongoDB 要帶時區
        "service": latest["service"],
        "version": latest["version"],
        "commit": latest.get("commit"),
        "author": latest.get("author"),
        "description": latest.get("description", ""),
        "minutes_after_deploy": round((start - deployed_at).total_seconds() / 60, 1),
    }
