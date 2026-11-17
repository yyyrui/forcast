"""CSV 讀取與格式檢查。

規則：
- 必須有 `date`、`value` 兩欄（大小寫、前後空白不拘）
- date 要能解析成日期，value 要是數字，不能有空值
- 同一天不能出現兩次
- 至少 MIN_ROWS 筆，太少的資料 ETS 估不出季節性
回傳依日期排序好的 DataFrame；有問題就丟 CSVValidationError，路由層把它轉成 HTTP 400。
"""

import io

import pandas as pd

REQUIRED_COLUMNS = {"date", "value"}
MIN_ROWS = 14


class CSVValidationError(ValueError):
    """CSV 內容不符合格式。訊息會直接回給使用者，所以要寫得看得懂。"""


def load_csv(raw: bytes) -> pd.DataFrame:
    if not raw.strip():
        raise CSVValidationError("檔案是空的")

    try:
        df = pd.read_csv(io.BytesIO(raw))
    except (pd.errors.ParserError, UnicodeDecodeError) as exc:
        raise CSVValidationError(f"無法讀取 CSV：{exc}") from exc

    # 欄位名稱統一成小寫、去空白，"Date " 也能接受
    df.columns = [str(c).strip().lower() for c in df.columns]
    missing = REQUIRED_COLUMNS - set(df.columns)
    if missing:
        raise CSVValidationError(
            f"缺少欄位：{', '.join(sorted(missing))}（需要 date、value 兩欄）"
        )
    df = df[["date", "value"]]

    # errors="coerce"：解析失敗的格子變成 NaT / NaN，下面再一起回報是第幾列
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["value"] = pd.to_numeric(df["value"], errors="coerce")

    bad_rows = df[df["date"].isna() | df["value"].isna()]
    if not bad_rows.empty:
        # +2：一列是表頭，另外 pandas 從 0 開始算，換成使用者在 Excel 看到的列號
        row_numbers = ", ".join(str(i + 2) for i in bad_rows.index[:5])
        raise CSVValidationError(f"第 {row_numbers} 列的日期或數值無法解析")

    # 只保留日期部分（去掉時分秒），再檢查重複
    df["date"] = df["date"].dt.normalize()
    duplicated = df[df["date"].duplicated()]
    if not duplicated.empty:
        dates = ", ".join(d.strftime("%Y-%m-%d") for d in duplicated["date"][:5])
        raise CSVValidationError(f"日期重複：{dates}")

    if len(df) < MIN_ROWS:
        raise CSVValidationError(f"資料至少需要 {MIN_ROWS} 筆，目前只有 {len(df)} 筆")

    return df.sort_values("date").reset_index(drop=True)
