"""CSV 格式檢查的測試。"""

import pandas as pd
import pytest

from app.services.csv_loader import CSVValidationError, load_csv


def csv_bytes(header: str, rows: list[str]) -> bytes:
    return (header + "\n" + "\n".join(rows) + "\n").encode()


def minute_rows(n: int = 40) -> list[str]:
    return [f"2026-10-01 00:{i:02d}:00,{i}" for i in range(n)]


def test_accepts_timestamp_column_and_sorts():
    rows = minute_rows()
    df = load_csv(csv_bytes("timestamp,value", list(reversed(rows))))
    assert list(df.columns) == ["timestamp", "value"]
    assert df["timestamp"].is_monotonic_increasing
    assert len(df) == 40


def test_accepts_date_column_and_messy_header():
    rows = [f"2026-01-{d:02d},{d}" for d in range(1, 31)]
    df = load_csv(csv_bytes(" Date , VALUE ", rows))
    assert df["timestamp"].iloc[0] == pd.Timestamp("2026-01-01")


def test_converts_timezone_to_utc():
    rows = [f"2026-10-01T08:{i:02d}:00+08:00,{i}" for i in range(40)]
    df = load_csv(csv_bytes("timestamp,value", rows))
    # 台灣時間 08:00 = UTC 00:00
    assert df["timestamp"].iloc[0] == pd.Timestamp("2026-10-01 00:00:00")


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (b"", "空的"),
        (b"a,b\n1,2\n", "需要兩個欄位"),
        (csv_bytes("timestamp,value", ["not-a-date,1", *minute_rows(39)]), "第 2 列"),
        (csv_bytes("timestamp,value", minute_rows(10)), "至少需要"),
        (csv_bytes("timestamp,value", minute_rows(39) + ["2026-10-01 00:00:00,5"]), "時間重複"),
    ],
)
def test_rejects_invalid_csv(raw, message):
    with pytest.raises(CSVValidationError, match=message):
        load_csv(raw)
