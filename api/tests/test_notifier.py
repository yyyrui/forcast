"""Discord 推播的測試：不連網，寄送函式換成假的，檢查送出的內容與錯誤處理。"""

import json
from datetime import UTC, datetime

import pytest

from app.config import settings
from app.rag.retriever import RunbookRetriever
from app.services.notifier import DiscordNotifier, NotifyError, build_payload, suggest_runbooks
from app.worker import notify_new_incident

WEBHOOK = "https://discord.com/api/webhooks/123/secret-token"


def make_incident(**overrides) -> dict:
    incident = {
        "_id": "inc123",
        "metric": "latency_p95_ms",
        "direction": "spike",
        "start": datetime(2025, 10, 3, 14, 5, tzinfo=UTC),
        "end": datetime(2025, 10, 3, 14, 50, tzinfo=UTC),
        "peak_time": datetime(2025, 10, 3, 14, 20, tzinfo=UTC),
        "peak_value": 912.4,
        "expected": 180.0,
        "score": 15.2,
        "related_deployment": {
            "service": "api",
            "version": "v2.3.0",
            "minutes_after_deploy": 5.0,
        },
    }
    incident.update(overrides)
    return incident


class FakeSender:
    """依序回傳預先排好的回應，並記下每次送出的內容。"""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url: str, body: bytes):
        self.calls.append((url, json.loads(body)))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture(scope="module")
def retriever():
    return RunbookRetriever(settings.runbook_dir)


def test_payload_contains_incident_facts():
    payload = build_payload(make_incident(), [{"doc_id": "rb-x", "title": "某份手冊"}], "http://host/#incident=inc123")
    embed = payload["embeds"][0]
    text = json.dumps(payload, ensure_ascii=False)

    assert "latency_p95_ms" in embed["title"] and "升高" in embed["title"]
    assert embed["url"] == "http://host/#incident=inc123"
    assert "2025-10-03 14:05 ~ 2025-10-03 14:50" in text
    assert "912.40 / 180.00" in text
    assert "api v2.3.0，部署後 5.0 分鐘" in text
    assert "不代表因果" in text
    assert "某份手冊（rb-x）" in text
    # 指標名稱來自使用者上傳，不能讓它觸發 @everyone
    assert payload["allowed_mentions"] == {"parse": []}


def test_payload_without_deployment_or_runbooks():
    payload = build_payload(make_incident(direction="drop", related_deployment=None), [], "http://host/")
    text = json.dumps(payload, ensure_ascii=False)
    assert "下降" in payload["embeds"][0]["title"]
    assert "事件前 15 分鐘內沒有部署" in text
    assert "沒有找到相關的 runbook" in text


def test_suggest_runbooks_prefers_deploy_regression_when_deployed(retriever):
    suggestions = suggest_runbooks(retriever, make_incident())
    ids = [s["doc_id"] for s in suggestions]
    assert len(ids) == 2 and len(set(ids)) == 2  # 不重複
    assert "rb-deploy-regression" in ids


def test_suggest_runbooks_without_knowledge_base():
    assert suggest_runbooks(None, make_incident()) == []


def test_notify_posts_to_webhook(retriever):
    sender = FakeSender((204, b""))
    notifier = DiscordNotifier(WEBHOOK, "http://localhost:8080/", retriever, sender=sender)
    notifier.notify(make_incident())

    url, payload = sender.calls[0]
    assert url == WEBHOOK
    # 結尾的 / 會被去掉，連結不會變成 //#incident
    assert payload["embeds"][0]["url"] == "http://localhost:8080/#incident=inc123"


def test_notify_retries_once_after_rate_limit():
    waits = []
    sender = FakeSender((429, b'{"retry_after": 0.5}'), (204, b""))
    notifier = DiscordNotifier(WEBHOOK, "http://host", None, sender=sender, sleep=waits.append)
    notifier.notify(make_incident())
    assert len(sender.calls) == 2
    assert waits == [0.5]


def test_notify_rate_limit_wait_is_capped():
    waits = []
    sender = FakeSender((429, b'{"retry_after": 3600}'), (204, b""))
    DiscordNotifier(WEBHOOK, "http://host", None, sender=sender, sleep=waits.append).notify(make_incident())
    assert waits == [10]


def test_notify_error_does_not_leak_webhook_url():
    sender = FakeSender((404, b'{"message": "Unknown Webhook"}'))
    notifier = DiscordNotifier(WEBHOOK, "http://host", None, sender=sender)
    with pytest.raises(NotifyError) as exc_info:
        notifier.notify(make_incident())
    assert "404" in str(exc_info.value) and "Unknown Webhook" in str(exc_info.value)
    assert "secret-token" not in str(exc_info.value)


def test_notify_connection_error_becomes_notify_error():
    sender = FakeSender(TimeoutError("timed out"))
    notifier = DiscordNotifier(WEBHOOK, "http://host", None, sender=sender)
    with pytest.raises(NotifyError, match="無法連線"):
        notifier.notify(make_incident())


# ---------- worker：每個事件只推播一次 ----------


class FakeResult:
    def __init__(self, modified_count):
        self.modified_count = modified_count


class FakeCollection:
    """只實作 notify_new_incident 用到的 update_one：{"_id": x, "notified_at": None} 與 $set。"""

    def __init__(self, docs):
        self.docs = {d["_id"]: dict(d) for d in docs}

    def update_one(self, filter, update):
        doc = self.docs.get(filter["_id"])
        if doc is None or ("notified_at" in filter and doc.get("notified_at") is not None):
            return FakeResult(0)
        doc.update(update["$set"])
        return FakeResult(1)


class FakeNotifier:
    def __init__(self, error=None):
        self.sent = []
        self.error = error

    def notify(self, incident):
        self.sent.append(incident["_id"])
        if self.error:
            raise self.error


def test_incident_is_notified_only_once():
    incident = make_incident()
    db = {"incidents": FakeCollection([incident])}
    notifier = FakeNotifier()

    notify_new_incident(incident, db, notifier)
    notify_new_incident(incident, db, notifier)  # 例如兩個 worker 拿到同一個事件

    assert notifier.sent == ["inc123"]
    assert db["incidents"].docs["inc123"]["notified_at"] is not None


def test_notify_failure_is_recorded_not_raised():
    incident = make_incident()
    db = {"incidents": FakeCollection([incident])}
    notify_new_incident(incident, db, FakeNotifier(error=NotifyError("Discord 回應 HTTP 404")))
    assert db["incidents"].docs["inc123"]["notify_error"] == "Discord 回應 HTTP 404"


def test_no_notifier_means_no_notification():
    incident = make_incident()
    db = {"incidents": FakeCollection([incident])}
    notify_new_incident(incident, db, None)
    assert "notified_at" not in db["incidents"].docs["inc123"]
