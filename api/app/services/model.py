"""預測模型：statsmodels ETS（誤差、趨勢、季節性的指數平滑）。

這是「換應用時主要改這裡」的檔案。對外只有一個函式 `forecast()`：
輸入歷史資料，輸出未來 horizon 天的預測值與預測區間。
API 層不知道裡面用什麼模型，換成別的方法只要維持同樣的輸入輸出即可。
"""

import warnings

import pandas as pd
from statsmodels.tsa.exponential_smoothing.ets import ETSModel

MODEL_NAME = "ETS(A,Ad,A) weekly"
SEASONAL_PERIODS = 7  # 日資料，以「一週」為季節週期


def _to_daily_series(history: pd.DataFrame) -> pd.Series:
    """把 date/value 表轉成每天一筆的序列。缺漏的日期用前後線性內插補上，
    因為 ETS 需要等間隔的資料。"""
    series = history.set_index("date")["value"].astype(float).sort_index()
    series = series.asfreq("D")
    return series.interpolate(method="linear")


def forecast(history: pd.DataFrame, horizon: int, level: float = 0.8) -> pd.DataFrame:
    """預測未來 horizon 天。

    參數：
        history: 欄位 date（datetime）、value（數字），依日期排序
        horizon: 預測天數
        level:   預測區間的涵蓋率，0.8 表示 80% 區間
    回傳：
        欄位 date、mean、lower、upper 的 DataFrame，共 horizon 列
    """
    if horizon < 1:
        raise ValueError("horizon 必須 >= 1")

    y = _to_daily_series(history)

    # 至少要兩個完整週期才估得出季節性；資料太短就退回只有趨勢的模型
    use_season = len(y) >= 2 * SEASONAL_PERIODS
    model = ETSModel(
        y,
        error="add",
        trend="add",
        damped_trend=True,  # 趨勢逐漸變平，避免預測很遠時直線衝上天
        seasonal="add" if use_season else None,
        seasonal_periods=SEASONAL_PERIODS if use_season else None,
    )

    with warnings.catch_warnings():
        # 最佳化過程的收斂警告不影響結果，避免洗版 log
        warnings.simplefilter("ignore")
        fitted = model.fit(disp=False)

    # 預測區間：alpha = 1 - level，例如 80% 區間的 alpha 是 0.2
    pred = fitted.get_prediction(start=len(y), end=len(y) + horizon - 1)
    frame = pred.summary_frame(alpha=1 - level)

    dates = pd.date_range(y.index[-1] + pd.Timedelta(days=1), periods=horizon, freq="D")
    return pd.DataFrame(
        {
            "date": dates,
            "mean": frame["mean"].to_numpy(),
            "lower": frame["pi_lower"].to_numpy(),
            "upper": frame["pi_upper"].to_numpy(),
        }
    )
