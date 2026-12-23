"""数据源抽象基类与统一 OHLCV 清洗规范。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Sequence

import numpy as np
import pandas as pd

STANDARD_COLUMNS: Sequence[str] = (
    "date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "prev_close",
    "pct_chg",
    "is_suspended",
)


def clean_ohlcv_df(df: pd.DataFrame) -> pd.DataFrame:
    """将不同数据源的日线行情统一清洗为标准前复权 OHLCV DataFrame。

    约定：
    - date: pd.Timestamp，按交易日升序排列且去重
    - open/high/low/close/volume/amount/prev_close/pct_chg: float64
    - volume: 统一以“股”为单位（若外部数据源按“手”返回，应在对应 Provider 内完成 *100 转换）
    - is_suspended: bool，成交量 <= 0 或价格缺失/非正视为停牌
    """
    if df is None or df.empty:
        return pd.DataFrame(columns=STANDARD_COLUMNS)

    out = df.copy()
    out["date"] = pd.to_datetime(out["date"], errors="coerce")
    out = out.dropna(subset=["date"]).sort_values("date").drop_duplicates(subset=["date"], keep="last")
    out = out.reset_index(drop=True)

    for col in ("open", "high", "low", "close", "volume", "amount"):
        if col not in out.columns:
            out[col] = np.nan
        out[col] = pd.to_numeric(out[col], errors="coerce").astype(float)

    # 停牌判定：成交量 <= 0 或核心价格无效
    if "is_suspended" in out.columns:
        susp_flag = out["is_suspended"].fillna(False).astype(bool)
    else:
        susp_flag = pd.Series(False, index=out.index, dtype=bool)

    invalid_price = (
        out["open"].isna()
        | out["close"].isna()
        | (out["open"] <= 0)
        | (out["close"] <= 0)
    )
    zero_vol = out["volume"].isna() | (out["volume"] <= 0)
    out["is_suspended"] = susp_flag | invalid_price | zero_vol

    # 对停牌日若价格缺失，用前值填充仅用于组合估值（撮合引擎仍严格禁止停牌日成交）
    for col in ("close", "open", "high", "low"):
        out[col] = out[col].ffill()
    out["volume"] = out["volume"].fillna(0.0).clip(lower=0.0)
    out["amount"] = out["amount"].fillna(0.0).clip(lower=0.0)

    # 计算前收盘价与涨跌幅（基于清洗后的连续交易日）
    shifted_close = out["close"].shift(1)
    if "prev_close" in out.columns:
        raw_prev = pd.to_numeric(out["prev_close"], errors="coerce")
        out["prev_close"] = shifted_close.combine_first(raw_prev)
    else:
        out["prev_close"] = shifted_close

    # 首行若缺少 prev_close，尝试用 pct_chg 反推，否则回退到首日 open
    if len(out) > 0 and pd.isna(out.loc[0, "prev_close"]):
        if "pct_chg" in out.columns and pd.notna(out.loc[0, "pct_chg"]):
            raw_pct = float(out.loc[0, "pct_chg"])
            denom = 1.0 + raw_pct / 100.0
            if denom > 0 and pd.notna(out.loc[0, "close"]):
                out.loc[0, "prev_close"] = round(float(out.loc[0, "close"]) / denom, 4)
        if pd.isna(out.loc[0, "prev_close"]):
            out.loc[0, "prev_close"] = out.loc[0, "open"]

    out["pct_chg"] = np.where(
        out["prev_close"] > 0,
        (out["close"] / out["prev_close"] - 1.0) * 100.0,
        0.0,
    )

    return out[list(STANDARD_COLUMNS)]


class BaseDataProvider(ABC):
    """行情数据源抽象基类，便于后续扩展 Tushare / Baostock / 本地 CSV 等数据源。"""

    source_name: str = "base"

    @abstractmethod
    def fetch_stock_daily(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        adjust: str = "qfq",
        is_st: bool = False,
    ) -> pd.DataFrame:
        """抓取单只 A股日线数据，返回标准化 DataFrame。"""

    @abstractmethod
    def fetch_index_daily(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
    ) -> pd.DataFrame:
        """抓取指数日线数据（如沪深300 000300），返回标准化 DataFrame。"""
