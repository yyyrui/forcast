"""demo-app（被監控的示範服務）：壞版本會回 500，/metrics 要記到。"""

from fastapi.testclient import TestClient

from app import demo_app

client = TestClient(demo_app.app)


def test_normal_version_returns_orders(monkeypatch):
    monkeypatch.setattr(demo_app, "FAULT_RATE", 0.0)
    res = client.get("/orders")
    assert res.status_code == 200
    assert res.json()["orders"]


def test_bad_version_returns_500(monkeypatch):
    monkeypatch.setattr(demo_app, "FAULT_RATE", 1.0)
    assert client.get("/orders").status_code == 500


def test_metrics_count_requests_by_status(monkeypatch):
    monkeypatch.setattr(demo_app, "FAULT_RATE", 1.0)
    client.get("/orders")
    client.get("/health")
    metrics = client.get("/metrics").text
    # 狀態碼會分組成 2xx、5xx，Prometheus 用它算錯誤率
    assert 'http_requests_total{handler="/orders",method="GET",status="5xx"}' in metrics
    assert 'handler="/health"' not in metrics  # probe 不算使用者請求
