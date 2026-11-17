"""CSV 讀取與格式檢查。

規則：
- 必須有時間欄位（`timestamp` 或 `date`）與 `value` 欄位（大小寫、前後空白不拘）
- 時間要能解析，value 要是數字，不能有空值
- 同一個時間點不能出現兩次
- 至少 MIN_ROWS 筆，太少的資料無法估計「正常的樣子」
時間一律視為 UTC；若字串本身帶時區（例如 +08:00）會先換算成 UTC。
回傳欄位 timestamp、value，依時間排序好的 DataFrame；
有問題就丟 CSVValidationError，路由層把它轉成 HTTP 400。
"""

import io

import pandas as pd

TIME_COLUMNS = ("timestamp", "date")  # 依序找，第一個存在的當時間欄位
MIN_ROWS = 30


class CSVValidationError(ValueError):
    """CSV 內容不符合格式。訊息會直接回給使用者，所以要寫得看得懂。"""


def load_csv(raw: bytes) -> pd.DataFrame:
    if not raw.strip():
        raise CSVValidationError("檔案是空的")

    try:
        df = pd.read_csv(io.BytesIO(raw))
    except (pd.errors.ParserError, UnicodeDecodeError) as exc:
        raise CSVValidationError(f"無法讀取 CSV：{exc}") from exc

    # 欄位名稱統一成小寫、去空白，"Timestamp " 也能接受
    df.columns = [str(c).strip().lower() for c in df.columns]
    time_col = next((c for c in TIME_COLUMNS if c in df.columns), None)
    if time_col is None or "value" not in df.columns:
        raise CSVValidationError("需要兩個欄位：timestamp（或 date）與 value")
    df = df[[time_col, "value"]].rename(columns={time_col: "timestamp"})

    # errors="coerce"：解析失敗的格子變成 NaT / NaN，下面再一起回報是第幾列
    # utc=True：沒寫時區的當成 UTC，有寫時區的換算成 UTC；再去掉時區標記，統一用 UTC 的「天真時間」
    df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce", utc=True).dt.tz_localize(None)
    df["value"] = pd.to_numeric(df["value"], errors="coerce")

    bad_rows = df[df["timestamp"].isna() | df["value"].isna()]
    if not bad_rows.empty:
        # +2：一列是表頭，另外 pandas 從 0 開始算，換成使用者在 Excel 看到的列號
        row_numbers = ", ".join(str(i + 2) for i in bad_rows.index[:5])
        raise CSVValidationError(f"第 {row_numbers} 列的時間或數值無法解析")

    duplicated = df[df["timestamp"].duplicated()]
    if not duplicated.empty:
        times = ", ".join(str(ts) for ts in duplicated["timestamp"][:5])
        raise CSVValidationError(f"時間重複：{times}")

    if len(df) < MIN_ROWS:
        raise CSVValidationError(f"資料至少需要 {MIN_ROWS} 筆，目前只有 {len(df)} 筆")

    return df.sort_values("timestamp").reset_index(drop=True)
