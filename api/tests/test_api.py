"""API 與 worker 的整合測試：走真的路由與 worker 程式，只把外部服務換成記憶體裡的假貨。

- MongoDB → mongomock（同樣的 pymongo 介面，資料放在記憶體）
- Redis   → fakeredis（同樣的 redis-py 介面，佇列與快取的程式碼照樣執行）
- LLM     → MockAnthropic（不需要 API key、不花錢、結果固定）
所以 CI 不需要啟動任何服務就能測完整流程：上傳 → 偵測 → 排隊 → worker 調查 → 查報告。
"""

import dataclasses

import fakeredis
import mongomock
import pytest
import redis
from fastapi.testclient import TestClient

from app.agent.mock_llm import MOCK_MODEL, MockAnthropic
from app.cache import ReportCache, TaskQueue, get_queue
from app.db import INCIDENTS, get_db
from app.main import app
from app.rag.retriever import RunbookRetriever
from app.routers import datasets
from app.worker import process

CSV_HEADER = "timestamp,value\n"


@pytest.fixture
def db():
    return mongomock.MongoClient(tz_aware=True)["test"]


@pytest.fixture
def redis_client():
    return fakeredis.FakeRedis(decode_responses=True)


@pytest.fixture
def queue(redis_client):
    return TaskQueue(redis_client)


@pytest.fixture
def client(db, queue):
    # dependency_overrides：路由裡的 Depends(get_db) 改拿假的資料庫，程式本身不用改
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_queue] = lambda: queue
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


# ---------- 偵測 ----------


def test_detection_creates_and_enqueues_incidents(client, redis_client):
    result = detect_latency_sample(client)

    incidents = result["incidents"]
    assert incidents, "範例資料裡有刻意放的事件，應該要偵測到"
    assert all(i["status"] == "queued" for i in incidents)
    assert len(result["points"]) > 1000
    # 每個新事件都丟進佇列一次
    assert redis_client.llen("aiops:investigations") == len(incidents)
    # 規則式部署關聯：範例裡有一個事件發生在 api v2.3.0 部署後
    deployed = [i["related_deployment"] for i in incidents if i["related_deployment"]]
    assert any(d["service"] == "api" and d["version"] == "v2.3.0" for d in deployed)


def test_detecting_twice_does_not_duplicate(client, redis_client):
    first = detect_latency_sample(client)
    dataset_id = first["dataset_id"]
    second = client.post("/detections", json={"dataset_id": dataset_id}).json()

    assert [i["incident_id"] for i in second["incidents"]] == [i["incident_id"] for i in first["incidents"]]
    # 第二次偵測的事件早就存在，不會重複排隊（也就不會重複呼叫 LLM）
    assert redis_client.llen("aiops:investigations") == len(first["incidents"])


def test_detection_unknown_dataset_is_404(client):
    assert client.post("/detections", json={"dataset_id": "nope"}).status_code == 404


def test_detection_threshold_out_of_range_is_422(client):
    assert client.post("/detections", json={"dataset_id": "x", "threshold": 100}).status_code == 422


class BrokenQueue:
    def enqueue(self, incident_id, force=False):
        raise redis.ConnectionError("Redis 掛了")


def test_redis_down_marks_incidents_failed(client):
    app.dependency_overrides[get_queue] = lambda: BrokenQueue()
    result = detect_latency_sample(client)
    # 偵測照樣回應；事件標成 failed，使用者之後可以按「重新調查」
    assert result["incidents"]
    assert all(i["status"] == "failed" for i in result["incidents"])


# ---------- 事件 ----------


def test_list_and_get_incidents(client):
    result = detect_latency_sample(client)
    first_id = result["incidents"][0]["incident_id"]

    listed = client.get("/incidents", params={"dataset_id": result["dataset_id"]}).json()
    assert {i["incident_id"] for i in listed} == {i["incident_id"] for i in result["incidents"]}

    detail = client.get(f"/incidents/{first_id}").json()
    assert detail["incident_id"] == first_id
    assert detail["report"] is None

    assert client.get("/incidents/nope").status_code == 404


def test_reinvestigate(client, db, redis_client):
    incident_id = detect_latency_sample(client)["incidents"][0]["incident_id"]

    # 還在排隊中就不能重新調查
    assert client.post(f"/incidents/{incident_id}/investigate").status_code == 409

    db[INCIDENTS].update_one({"_id": incident_id}, {"$set": {"status": "done"}})
    redis_client.delete("aiops:investigations")
    res = client.post(f"/incidents/{incident_id}/investigate")
    assert res.status_code == 202
    assert res.json()["status"] == "queued"
    # force=True：worker 會略過報告快取，一定重新調查
    assert TaskQueue(redis_client).dequeue(timeout=1) == {"incident_id": incident_id, "force": True}

    assert client.post("/incidents/nope/investigate").status_code == 404


# ---------- worker ----------


def test_worker_investigates_then_uses_cache(client, db, queue, redis_client):
    detect_latency_sample(client)
    cache = ReportCache(redis_client, ttl_seconds=60)
    retriever = RunbookRetriever(datasets.settings.runbook_dir)

    task = queue.dequeue(timeout=1)
    process(task, db, cache, MockAnthropic(), MOCK_MODEL, retriever)

    incident = client.get(f"/incidents/{task['incident_id']}").json()
    assert incident["status"] == "done"
    report = incident["report"]
    assert report["model"] == MOCK_MODEL
    assert report["tool_calls"]
    assert report["from_cache"] is False

    # 同一個事件再處理一次（例如同一份資料又上傳一次）：直接用 Redis 快取，不呼叫 LLM
    class NoLLM:
        @property
        def messages(self):
            raise AssertionError("有快取時不該呼叫 LLM")

    db[INCIDENTS].update_one({"_id": task["incident_id"]}, {"$set": {"status": "queued", "report": None}})
    process(task, db, cache, NoLLM(), MOCK_MODEL, retriever)
    assert client.get(f"/incidents/{task['incident_id']}").json()["report"]["from_cache"] is True


def test_worker_marks_failed_when_llm_errors(client, db, queue, redis_client):
    detect_latency_sample(client)
    task = queue.dequeue(timeout=1)

    class BrokenLLM:
        class messages:  # noqa: N801  模仿 SDK 的 client.messages.create
            @staticmethod
            def create(**kwargs):
                raise RuntimeError("boom")

    process(task, db, ReportCache(redis_client, 60), BrokenLLM(), "x", None)
    incident = client.get(f"/incidents/{task['incident_id']}").json()
    # 出錯一定要離開 investigating 狀態，不能卡住
    assert incident["status"] == "failed"
    assert incident["error"] == "調查失敗：RuntimeError"


def test_worker_skips_missing_incident(db, redis_client):
    process({"incident_id": "nope"}, db, ReportCache(redis_client, 60), None, "x", None)
    assert db[INCIDENTS].count_documents({}) == 0
