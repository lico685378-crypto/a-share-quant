"""内置模拟 A股前复权日线行情生成器（用于无网环境、限流降级与自动化端到端测试）。"""

from __future__ import annotations

import hashlib
from typing import List

import numpy as np
import pandas as pd

from backtest.rules import calc_limit_prices, get_limit_pct, round_price_half_up
from data.base import BaseDataProvider, clean_ohlcv_df


def _build_cn_trading_dates(start_date: str, end_date: str) -> pd.DatetimeIndex:
    """生成近似 A股交易日历（剔除周末及元旦/五一/国庆等固定节假日）。"""
    all_bdays = pd.bdate_range(start=start_date, end=end_date)
    keep: List[pd.Timestamp] = []
    for dt in all_bdays:
        md = (dt.month, dt.day)
        # 跳过元旦、五一、国庆常见休市窗口
        if md in {(1, 1), (1, 2), (5, 1), (5, 2), (5, 3)}:
            continue
        if dt.month == 10 and 1 <= dt.day <= 7:
            continue
        keep.append(dt)
    return pd.DatetimeIndex(keep)


def _symbol_seed(base_seed: int, symbol: str) -> int:
    digest = hashlib.sha256(f"{base_seed}:{symbol}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


class MockDataProvider(BaseDataProvider):
    """生成高度仿真的 A股日线数据，包含趋势波段、量能变化、涨跌停与停牌事件。"""

    source_name = "mock"

    # 常见股票的初始价格与特征参数（确保模拟价格量级贴近真实市场）
    _PROFILES = {
        "000001": {"init_price": 14.5, "beta": 1.05, "vol": 0.019, "base_vol": 9.5e7},
        "600519": {"init_price": 1680.0, "beta": 0.85, "vol": 0.017, "base_vol": 2.8e6},
        "300750": {"init_price": 215.0, "beta": 1.35, "vol": 0.028, "base_vol": 2.2e7},
        "600036": {"init_price": 38.0, "beta": 0.95, "vol": 0.018, "base_vol": 6.5e7},
    }

    def __init__(self, seed: int = 42) -> None:
        self.seed = seed

    def _generate_market_returns(self, dates: pd.DatetimeIndex) -> np.ndarray:
        """生成包含牛熊/震荡周期的市场共同因子（沪深300 日收益率序列）。"""
        rng = np.random.default_rng(self.seed + 100003)
        n = len(dates)
        t = np.linspace(0, 4.2 * np.pi, n)
        # 周期性趋势漂移 + 随机扰动，使均线策略可产生多轮开平仓信号
        regime_drift = 0.00035 + 0.0014 * np.sin(t) - 0.0006 * np.cos(0.5 * t)
        shocks = rng.normal(0.0, 0.0115, size=n)
        return np.clip(regime_drift + shocks, -0.065, 0.065)

    def fetch_index_daily(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
    ) -> pd.DataFrame:
        # 从统一基准起点 2020-01-01 生成并切片，确保增量拉取不同子区间时价格完全一致
        full_start = min(pd.Timestamp("2020-01-01"), pd.Timestamp(start_date))
        full_end = max(pd.Timestamp(end_date), full_start)
        dates = _build_cn_trading_dates(
            full_start.strftime("%Y-%m-%d"), full_end.strftime("%Y-%m-%d")
        )
        if len(dates) == 0:
            return clean_ohlcv_df(pd.DataFrame())

        mkt_ret = self._generate_market_returns(dates)
        rng = np.random.default_rng(_symbol_seed(self.seed, f"idx:{symbol}"))

        closes = np.empty(len(dates), dtype=float)
        opens = np.empty(len(dates), dtype=float)
        highs = np.empty(len(dates), dtype=float)
        lows = np.empty(len(dates), dtype=float)
        volumes = np.empty(len(dates), dtype=float)
        amounts = np.empty(len(dates), dtype=float)

        prev_c = 4100.0
        for i, r in enumerate(mkt_ret):
            open_gap = rng.normal(0.0, 0.003)
            o = round_price_half_up(prev_c * (1.0 + open_gap))
            c = round_price_half_up(prev_c * (1.0 + r))
            spread = abs(rng.normal(0.005, 0.004))
            h = round_price_half_up(max(o, c) * (1.0 + spread))
            l = round_price_half_up(min(o, c) * (1.0 - spread))
            v = float(max(1e8, 1.8e10 * (1.0 + 3.0 * abs(r) + rng.normal(0.0, 0.15))))
            opens[i], highs[i], lows[i], closes[i] = o, h, l, c
            volumes[i] = v
            amounts[i] = v * c / 100.0
            prev_c = c

        df = pd.DataFrame(
            {
                "date": dates,
                "open": opens,
                "high": highs,
                "low": lows,
                "close": closes,
                "volume": volumes,
                "amount": amounts,
                "is_suspended": False,
            }
        )
        cleaned = clean_ohlcv_df(df)
        mask = (cleaned["date"] >= pd.Timestamp(start_date)) & (
            cleaned["date"] <= pd.Timestamp(end_date)
        )
        return cleaned.loc[mask].reset_index(drop=True)

    def fetch_stock_daily(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        adjust: str = "qfq",
        is_st: bool = False,
    ) -> pd.DataFrame:
        del adjust  # 模拟数据直接生成前复权连续价格序列
        full_start = min(pd.Timestamp("2020-01-01"), pd.Timestamp(start_date))
        full_end = max(pd.Timestamp(end_date), full_start)
        dates = _build_cn_trading_dates(
            full_start.strftime("%Y-%m-%d"), full_end.strftime("%Y-%m-%d")
        )
        if len(dates) == 0:
            return clean_ohlcv_df(pd.DataFrame())

        mkt_ret = self._generate_market_returns(dates)
        rng = np.random.default_rng(_symbol_seed(self.seed, f"stk:{symbol}"))
        profile = self._PROFILES.get(
            symbol,
            {
                "init_price": float(rng.uniform(12.0, 85.0)),
                "beta": float(rng.uniform(0.85, 1.30)),
                "vol": float(rng.uniform(0.018, 0.026)),
                "base_vol": float(rng.uniform(1.5e7, 6.0e7)),
            },
        )
        limit_pct = get_limit_pct(symbol, is_st=is_st)

        n = len(dates)
        phase = rng.uniform(0, 2 * np.pi)
        idio_wave = 0.0012 * np.sin(np.linspace(0, 5.5 * np.pi, n) + phase)

        opens = np.empty(n, dtype=float)
        highs = np.empty(n, dtype=float)
        lows = np.empty(n, dtype=float)
        closes = np.empty(n, dtype=float)
        volumes = np.empty(n, dtype=float)
        amounts = np.empty(n, dtype=float)
        suspended = np.zeros(n, dtype=bool)

        prev_c = float(profile["init_price"])
        base_vol = float(profile["base_vol"])
        beta = float(profile["beta"])
        idio_vol = float(profile["vol"])

        # 刻意在固定节奏处注入少量停牌日与一字涨跌停，便于验证 A股规则撮合
        susp_indices = {int(n * 0.37), int(n * 0.37) + 1} if n > 100 else set()
        limit_up_idx = int(n * 0.52) if n > 100 else -1
        limit_down_idx = int(n * 0.71) if n > 100 else -1

        for i in range(n):
            lim_up, lim_dn = calc_limit_prices(prev_c, limit_pct)

            if i in susp_indices:
                opens[i] = highs[i] = lows[i] = closes[i] = prev_c
                volumes[i] = 0.0
                amounts[i] = 0.0
                suspended[i] = True
                continue

            if i == limit_up_idx:
                # 模拟一字涨停：开盘即封涨停，不可买入
                opens[i] = highs[i] = lows[i] = closes[i] = lim_up
                volumes[i] = base_vol * 0.35
                amounts[i] = volumes[i] * lim_up
                prev_c = lim_up
                continue

            if i == limit_down_idx:
                # 模拟一字跌停：开盘即封跌停，不可卖出
                opens[i] = highs[i] = lows[i] = closes[i] = lim_dn
                volumes[i] = base_vol * 0.30
                amounts[i] = volumes[i] * lim_dn
                prev_c = lim_dn
                continue

            raw_ret = beta * mkt_ret[i] + idio_wave[i] + rng.normal(0.00015, idio_vol)
            c = round_price_half_up(prev_c * (1.0 + raw_ret))
            c = min(max(c, lim_dn), lim_up)

            open_gap = rng.normal(0.0, idio_vol * 0.35)
            o = round_price_half_up(prev_c * (1.0 + open_gap))
            o = min(max(o, lim_dn), lim_up)

            intra_up = abs(rng.normal(0.008, 0.007))
            intra_dn = abs(rng.normal(0.008, 0.007))
            h = min(lim_up, round_price_half_up(max(o, c) * (1.0 + intra_up)))
            l = max(lim_dn, round_price_half_up(min(o, c) * (1.0 - intra_dn)))

            # 上涨放量特征更贴近真实量价结构
            vol_mult = 1.0 + 8.0 * abs(raw_ret) + (0.25 if raw_ret > 0.01 else 0.0)
            v = float(max(1e5, base_vol * vol_mult * np.exp(rng.normal(0.0, 0.28))))

            opens[i], highs[i], lows[i], closes[i] = o, h, l, c
            volumes[i] = v
            amounts[i] = v * (o + h + l + c) / 4.0
            prev_c = c

        df = pd.DataFrame(
            {
                "date": dates,
                "open": opens,
                "high": highs,
                "low": lows,
                "close": closes,
                "volume": volumes,
                "amount": amounts,
                "is_suspended": suspended,
            }
        )
        cleaned = clean_ohlcv_df(df)
        mask = (cleaned["date"] >= pd.Timestamp(start_date)) & (
            cleaned["date"] <= pd.Timestamp(end_date)
        )
        return cleaned.loc[mask].reset_index(drop=True)
