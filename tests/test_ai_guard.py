"""AI 研判的数据新鲜度守卫：指数收盘数据晚于大盘一日时不应硬失败。"""
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "quant"))

import ai_analyst as ai  # noqa: E402


def _df(closes, dates=None):
    dates = dates or ["2026-12-01"] * len(closes)
    return pd.DataFrame({"trade_date": dates, "close": closes})


def test_cni_realtime_quote_one_day_lag_is_allowed():
    # 国证：日线到 12-01 收盘 1978.856，12-02 实时价 1986.45、昨收等于日线收盘
    mode = ai._eod_lag_mode("cni980120", _df([1978.856]), "2026-12-02",
                            {"price": 1986.45, "prev_close": 1978.856})
    assert mode == ai.EOD_LAG_REALTIME


def test_csi_eod_quote_one_day_lag_is_allowed():
    # 中证只有收盘数据：最新报价本身就是 12-01 收盘，昨收是 11-30 收盘
    df = _df([1809.32, 1783.58], ["2026-11-30", "2026-12-01"])
    mode = ai._eod_lag_mode("csi931152", df, "2026-12-02",
                            {"price": 1783.58, "prev_close": 1809.32})
    assert mode == ai.EOD_LAG_CLOSE


def test_quote_must_match_daily_series():
    mode = ai._eod_lag_mode("csi931152", _df([1809.32, 1783.58]),
                            "2026-12-02", {"price": 1783.58, "prev_close": 1700.0})
    assert mode is None


def test_missing_quote_is_not_allowed():
    assert ai._eod_lag_mode("cni980120", _df([1978.856]), "2026-12-02", {}) is None
    assert ai._eod_lag_mode("cni980120", _df([1978.856]), "2026-12-02",
                            {"prev_close": 1978.856}) is None


def test_non_index_symbols_are_never_relaxed():
    # A 股/ETF 的腾讯日线盘中就有当日数据；落后一天就是真过期
    assert ai._eod_lag_mode("sh510300", _df([4.13]), "2026-12-02",
                            {"price": 4.15, "prev_close": 4.13}) is None
    assert ai._eod_lag_mode("sz002195", _df([5.07]), "2026-12-02",
                            {"price": 5.18, "prev_close": 5.07}) is None


def test_long_lag_is_rejected():
    # 落后超过一个交易日窗口（例如数据源断更）不放行
    assert ai._eod_lag_mode("cni980120", _df([1978.856], ["2026-11-10"]),
                            "2026-12-02",
                            {"price": 1986.45, "prev_close": 1978.856}) is None
