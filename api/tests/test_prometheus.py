"""Prometheus 查詢：不連真的 Prometheus，把回應換成假的 JSON。"""

import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pandas as pd
import pytest

from app.services import prometheus

END = datetime(2026, 12, 4, 3, 0, tzinfo=UTC)


def fake_fetch(payload: dict, seen: list | None = None):
    def fetch(url: str) -> bytes:
        if seen is not None:
            seen.append(url)
        return json.dumps(payload).encode()

    return fetch


def matrix(values: list) -> dict:
    return {"status": "success", "data": {"resultType": "matrix", "result": [{"metric": {}, "values": values}]}}


def test_query_range_builds_request_and_parses_values():
    seen = []
    t0 = END.timestamp() - 60
    payload = matrix([[t0, "0"], [t0 + 30, "NaN"], [t0 + 60, "0.25"]])
    df = prometheus.query_range("http://prom:9090/", "demo_app_error_rate", end=END, fetch=fake_fetch(payload, seen))

    query = parse_qs(urlparse(seen[0]).query)
    assert seen[0].startswith("http://prom:9090/api/v1/query_range?")
    assert "or vector(0)" in query["query"][0]
    assert float(query["end"][0]) - float(query["start"][0]) == 3 * 3600
    assert query["step"] == ["30"]
    # NaN（那段時間沒有請求，0/0）跳過；時間轉成不帶時區的 UTC
    assert df["value"].tolist() == [0.0, 0.25]
    assert df["timestamp"].iloc[-1] == pd.Timestamp("2026-12-04 03:00")


def test_empty_result_is_an_error():
    payload = {"status": "success", "data": {"resultType": "matrix", "result": []}}
    with pytest.raises(prometheus.PrometheusError, match="沒有資料"):
        prometheus.query_range("http://prom", "demo_app_error_rate", end=END, fetch=fake_fetch(payload))


def test_query_error_is_reported():
    payload = {"status": "error", "error": "parse error"}
    with pytest.raises(prometheus.PrometheusError, match="parse error"):
        prometheus.query_range("http://prom", "demo_app_error_rate", end=END, fetch=fake_fetch(payload))


def test_connection_error_is_reported():
    def down(url):
        raise ConnectionRefusedError("refused")

    with pytest.raises(prometheus.PrometheusError, match="無法查詢"):
        prometheus.query_range("http://prom", "demo_app_error_rate", end=END, fetch=down)
