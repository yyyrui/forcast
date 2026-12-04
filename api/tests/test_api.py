"""API 的整合測試：走真的路由與調查程式，只把外部服務換成記憶體裡的假貨。

- MongoDB → mongomock（同樣的 pymongo 介面，資料放在記憶體）
- Redis   → fakeredis（同樣的 redis-py 介面，報告快取的程式碼照樣執行）
- LLM     → MockAnthropic（不需要 API key、不花錢、結果固定）
所以 CI 不需要啟動任何服務就能測完整流程：上傳 → 偵測 → 背景調查 → 查報告。

TestClient 會等 BackgroundTasks 跑完才回傳，所以 POST 之後馬上就能查到調查結果。
"""

import dataclasses

import fakeredis
import mongomock
import numpy as np
import pandas as pd
import pytest
import redis
from fastapi.testclient import TestClient
from pymongo.errors import ServerSelectionTimeoutError

from app import main
from app.agent.mock_llm import MOCK_MODEL, MockAnthropic
from app.cache import ReportCache
from app.db import INCIDENTS, get_db
from app.investigation import Investigator, get_investigator
from app.main import app
from app.rag.retriever import RunbookRetriever
from app.routers import datasets
from app.routers.detections import get_live_metrics
from app.services import prometheus

CSV_HEADER = "timestamp,value\n"


class RecordingInvestigator(Investigator):
    """真的去調查，同時記下被叫了哪些事件，用來檢查「不重複調查」。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.runs: list[tuple[str, bool]] = []

    def run(self, incident_id: str, force: bool = False) -> None:
        self.runs.append((incident_id, force))
        super().run(incident_id, force)


@pytest.fixture(scope="module")
def retriever():
    return RunbookRetriever(datasets.settings.runbook_dir)


@pytest.fixture
def db():
    return mongomock.MongoClient(tz_aware=True)["test"]


@pytest.fixture
def cache():
    return ReportCache(fakeredis.FakeRedis(decode_responses=True), ttl_seconds=60)


@pytest.fixture
def investigator(db, cache, retriever):
    return RecordingInvestigator(db, cache, MockAnthropic(), MOCK_MODEL, retriever)


@pytest.fixture
def client(db, investigator):
    # dependency_overrides：路由裡的 Depends(get_db) 改拿假的資料庫，程式本身不用改
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_investigator] = lambda: investigator
    yield TestClient(app)
    app.dependency_overrides.clear()


def make_csv(rows: int = 60) -> bytes:
    lines = [f"2025-01-01 {i // 60:02d}:{i % 60:02d}:00,{100 + i % 5}" for i in range(rows)]
    return (CSV_HEADER + "\n".join(lines)).encode()


def detect_latency_sample(client) -> dict:
    """載入範例 latency_p95_ms（裡面有一個對得上部署的事件）並偵測。"""
    dataset = client.post("/datasets/samples/latency_p95_ms").json()
    res = client.post("/detections", json={"dataset_id": dataset["dataset_id"]})
    assert res.status_code == 200
    return res.json()


# ---------- 資料集 ----------


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


class FakeMongo:
    def __init__(self, up: bool):
        self.up = up

    def command(self, name):
        if not self.up:
            raise ServerSelectionTimeoutError("連不上")
        return {"ok": 1}


def test_ready_depends_on_mongo(client, monkeypatch):
    monkeypatch.setattr(main, "get_db", lambda: FakeMongo(up=True))
    assert client.get("/ready").status_code == 200

    # MongoDB 連不上：回 503，K8s 就暫時不把流量送給這個 Pod（但不會重啟它）
    monkeypatch.setattr(main, "get_db", lambda: FakeMongo(up=False))
    res = client.get("/ready")
    assert res.status_code == 503
    assert res.json()["mongo"] == "down"
    # liveness 不受影響
    assert client.get("/health").status_code == 200


def test_samples_listed_and_loadable(client):
    names = client.get("/samples").json()
    assert "latency_p95_ms" in names

    res = client.post("/datasets/samples/latency_p95_ms")
    assert res.status_code == 201
    body = res.json()
    assert body["metric"] == "latency_p95_ms"
    assert body["rows"] > 1000


@pytest.mark.parametrize("name", ["nope", "..%2F..%2Fetc%2Fpasswd"])
def test_unknown_sample_is_404(client, name):
    assert client.post(f"/datasets/samples/{name}").status_code == 404


def test_upload_csv_normalizes_metric_name(client, db):
    res = client.post(
        "/datasets",
        files={"file": ("my-metric.csv", make_csv(), "text/csv")},
        data={"metric": "Error Rate %"},
    )
    assert res.status_code == 201
    body = res.json()
    assert body["metric"] == "error_rate"
    assert body["rows"] == 60
    assert db["datasets"].count_documents({}) == 1


def test_upload_uses_filename_when_metric_missing(client):
    res = client.post("/datasets", files={"file": ("cpu_utilization.csv", make_csv(), "text/csv")})
    assert res.json()["metric"] == "cpu_utilization"


def test_upload_invalid_csv_is_400(client):
    res = client.post("/datasets", files={"file": ("bad.csv", b"foo,bar\n1,2\n", "text/csv")})
    assert res.status_code == 400


def test_upload_too_large_is_413(client, monkeypatch):
    small = dataclasses.replace(datasets.settings, max_upload_bytes=100)
    monkeypatch.setattr(datasets, "settings", small)
    res = client.post("/datasets", files={"file": ("big.csv", make_csv(), "text/csv")})
    assert res.status_code == 413


# ---------- 偵測與背景調查 ----------


def test_detection_creates_and_investigates_incidents(client, investigator):
    result = detect_latency_sample(client)

    incidents = result["incidents"]
    assert incidents, "範例資料裡有刻意放的事件，應該要偵測到"
    # 回應在調查之前送出，所以回應裡的狀態是「等待中」
    assert all(i["status"] == "queued" for i in incidents)
    assert len(result["points"]) > 1000
    # 規則式部署關聯：範例裡有一個事件發生在 api v2.3.0 部署後
    deployed = [i["related_deployment"] for i in incidents if i["related_deployment"]]
    assert any(d["service"] == "api" and d["version"] == "v2.3.0" for d in deployed)

    # 每個新事件都在背景調查一次，調查完狀態變成 done、有報告
    assert investigator.runs == [(i["incident_id"], False) for i in incidents]
    for inc in incidents:
        detail = client.get(f"/incidents/{inc['incident_id']}").json()
        assert detail["status"] == "done"
        assert detail["report"]["model"] == MOCK_MODEL
        assert detail["report"]["tool_calls"]


def test_detecting_twice_does_not_investigate_again(client, investigator):
    first = detect_latency_sample(client)
    second = client.post("/detections", json={"dataset_id": first["dataset_id"]}).json()

    assert [i["incident_id"] for i in second["incidents"]] == [i["incident_id"] for i in first["incidents"]]
    # 第二次偵測的事件早就存在，不會重複調查（也就不會重複呼叫 LLM）
    assert len(investigator.runs) == len(first["incidents"])
    assert all(i["status"] == "done" for i in second["incidents"])


def test_detection_unknown_dataset_is_404(client):
    assert client.post("/detections", json={"dataset_id": "nope"}).status_code == 404


def test_detection_threshold_out_of_range_is_422(client):
    assert client.post("/detections", json={"dataset_id": "x", "threshold": 100}).status_code == 422


def test_redis_down_still_investigates(db, retriever):
    """Redis 只是快取：連不上時調查照常完成，只是每次都會呼叫 LLM。"""
    dead_redis = redis.Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.2, socket_timeout=0.2)
    investigator = Investigator(db, ReportCache(dead_redis, 60), MockAnthropic(), MOCK_MODEL, retriever)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_investigator] = lambda: investigator
    try:
        result = detect_latency_sample(TestClient(app))
    finally:
        app.dependency_overrides.clear()
    assert result["incidents"]
    assert all(db[INCIDENTS].find_one({"_id": i["incident_id"]})["status"] == "done" for i in result["incidents"])


# ---------- 事件 ----------


def test_list_and_get_incidents(client):
    result = detect_latency_sample(client)
    first_id = result["incidents"][0]["incident_id"]

    listed = client.get("/incidents", params={"dataset_id": result["dataset_id"]}).json()
    assert {i["incident_id"] for i in listed} == {i["incident_id"] for i in result["incidents"]}

    detail = client.get(f"/incidents/{first_id}").json()
    assert detail["incident_id"] == first_id

    assert client.get("/incidents/nope").status_code == 404


def test_reinvestigate(client, db, investigator):
    incident_id = detect_latency_sample(client)["incidents"][0]["incident_id"]

    # 還在等待或調查中，就不能重新調查
    db[INCIDENTS].update_one({"_id": incident_id}, {"$set": {"status": "investigating"}})
    assert client.post(f"/incidents/{incident_id}/investigate").status_code == 409

    db[INCIDENTS].update_one({"_id": incident_id}, {"$set": {"status": "done"}})
    res = client.post(f"/incidents/{incident_id}/investigate")
    assert res.status_code == 202
    assert res.json()["status"] == "queued"
    # force=True：略過報告快取，一定重新呼叫 LLM
    assert investigator.runs[-1] == (incident_id, True)
    assert client.get(f"/incidents/{incident_id}").json()["report"]["from_cache"] is False

    assert client.post("/incidents/nope/investigate").status_code == 404


def test_restart_marks_unfinished_investigations_failed(db, monkeypatch):
    db[INCIDENTS].insert_many(
        [{"_id": "a", "status": "investigating"}, {"_id": "b", "status": "queued"}, {"_id": "c", "status": "done"}]
    )
    monkeypatch.setattr(main, "get_db", lambda: db)
    with TestClient(app):  # 用 with 才會執行啟動時的 lifespan
        pass
    statuses = {d["_id"]: (d["status"], d.get("error")) for d in db[INCIDENTS].find()}
    assert statuses["a"] == ("failed", main.INTERRUPTED)
    assert statuses["b"] == ("failed", main.INTERRUPTED)
    assert statuses["c"] == ("done", None)


# ---------- 調查流程 ----------


def test_second_run_uses_cache(client, db, cache, retriever):
    incident_id = detect_latency_sample(client)["incidents"][0]["incident_id"]

    # 同一個事件再調查一次（例如同一份資料又上傳一次）：直接用 Redis 快取，不呼叫 LLM
    class NoLLM:
        @property
        def messages(self):
            raise AssertionError("有快取時不該呼叫 LLM")

    db[INCIDENTS].update_one({"_id": incident_id}, {"$set": {"status": "queued", "report": None}})
    Investigator(db, cache, NoLLM(), MOCK_MODEL, retriever).run(incident_id)
    assert client.get(f"/incidents/{incident_id}").json()["report"]["from_cache"] is True


def test_run_marks_failed_when_llm_errors(client, db, cache):
    incident_id = detect_latency_sample(client)["incidents"][0]["incident_id"]

    class BrokenLLM:
        class messages:  # noqa: N801  模仿 SDK 的 client.messages.create
            @staticmethod
            def create(**kwargs):
                raise RuntimeError("boom")

    Investigator(db, cache, BrokenLLM(), "x").run(incident_id, force=True)
    incident = client.get(f"/incidents/{incident_id}").json()
    # 出錯一定要離開 investigating 狀態，不能卡住
    assert incident["status"] == "failed"
    assert incident["error"] == "調查失敗：RuntimeError"


def test_run_skips_missing_incident(db, cache):
    Investigator(db, cache, None, "x").run("nope")
    assert db[INCIDENTS].count_documents({}) == 0


# ---------- 即時指標（Prometheus） ----------


def error_rate_until(minutes: int, bad_from: int = 300) -> pd.DataFrame:
    """每 30 秒一點的錯誤率，第 bad_from 個點之後部署壞版本（30%）。minutes 控制資料到哪裡為止。"""
    n = minutes * 2
    values = np.zeros(n)
    values[bad_from:] = 0.3
    ts = pd.date_range("2026-12-04 00:00", periods=n, freq="30s")
    return pd.DataFrame({"timestamp": ts, "value": values})


def use_live_metrics(df_by_call: list[pd.DataFrame]):
    """每呼叫一次就回傳下一份資料，模擬 CronJob 每 5 分鐘查一次、資料一直往後長。"""
    calls = iter(df_by_call)
    app.dependency_overrides[get_live_metrics] = lambda: lambda metric: next(calls)


def test_prometheus_not_configured_is_503(client):
    app.dependency_overrides[get_live_metrics] = lambda: None
    assert client.post("/detections/prometheus", json={}).status_code == 503


def test_prometheus_detection_merges_repeated_runs(client, investigator, db):
    # 第一次：壞版本剛部署 3 分鐘；第二次（5 分鐘後）：錯誤率一直很高，事件還在
    use_live_metrics([error_rate_until(153), error_rate_until(158)])

    first = client.post("/detections/prometheus", json={"metric": "demo_app_error_rate"}).json()
    assert len(first["incidents"]) == 1
    incident = first["incidents"][0]
    assert incident["direction"] == "spike"
    assert incident["start"].startswith("2026-12-04T02:30")
    assert first["dataset_id"] == "prom-demo_app_error_rate"

    second = client.post("/detections/prometheus", json={"metric": "demo_app_error_rate"}).json()
    # 同一個事件：不會再建一個、不會再調查（也就不會再推播一次）
    assert [i["incident_id"] for i in second["incidents"]] == [incident["incident_id"]]
    assert len(investigator.runs) == 1
    assert db[INCIDENTS].count_documents({}) == 1


def test_prometheus_detection_ignores_recovery(client, investigator):
    # 回滾後錯誤率從 30% 降回 0：「降回正常」不是事件
    values = np.zeros(360)
    values[:250] = 0.3
    df = pd.DataFrame({"timestamp": pd.date_range("2026-12-04", periods=360, freq="30s"), "value": values})
    use_live_metrics([df])
    result = client.post("/detections/prometheus", json={}).json()
    assert all(i["direction"] == "spike" for i in result["incidents"])


def test_prometheus_error_is_502(client):
    def broken(metric):
        raise prometheus.PrometheusError("無法查詢 Prometheus：refused")

    app.dependency_overrides[get_live_metrics] = lambda: broken
    assert client.post("/detections/prometheus", json={}).status_code == 502
