"""示例策略：双均线交叉 + 成交量过滤（MA Crossover + Volume Filter）。"""

from __future__ import annotations

from typing import Dict, List

import pandas as pd

from backtest.models import Position
from strategy.base import BaseStrategy, Signal, register_strategy


@register_strategy("ma_volume")
class MAVolumeStrategy(BaseStrategy):
    """双均线交叉 + 成交量放量过滤策略。

    逻辑说明（均基于前复权 qfq 日线，T 日收盘判定，T+1 日开盘执行）：
    - 买入信号（金叉 + 放量）：
      1. 当日未停牌且当前空仓；
      2. T-1 日 ma_fast <= ma_slow 且 T 日 ma_fast > ma_slow；
      3. T 日成交量 >= volume_ratio * 过去 volume_window 日平均成交量。
    - 卖出信号（死叉）：
      1. 当日未停牌且当前持有仓位；
      2. T-1 日 ma_fast >= ma_slow 且 T 日 ma_fast < ma_slow。
    """

    def __init__(self, params: Dict[str, object] | None = None) -> None:
        super().__init__(params)
        self.fast_window = int(self.params.get("fast_window", 10))
        self.slow_window = int(self.params.get("slow_window", 30))
        self.enable_volume_filter = bool(self.params.get("enable_volume_filter", True))
        self.volume_window = int(self.params.get("volume_window", 20))
        self.volume_ratio = float(self.params.get("volume_ratio", 1.1))

        if self.fast_window <= 0 or self.slow_window <= 0:
            raise ValueError("均线周期必须大于 0")
        if self.fast_window >= self.slow_window:
            raise ValueError("fast_window 必须小于 slow_window")
        if self.volume_window <= 0:
            raise ValueError("volume_window 必须大于 0")

    def prepare_data(self, market_data: Dict[str, pd.DataFrame]) -> Dict[str, pd.DataFrame]:
        prepared: Dict[str, pd.DataFrame] = {}
        for symbol, df in market_data.items():
            out = df.copy()
            # 全部使用向右滚动窗口（严格因果，无未来函数）
            out["ma_fast"] = out["close"].rolling(self.fast_window, min_periods=self.fast_window).mean()
            out["ma_slow"] = out["close"].rolling(self.slow_window, min_periods=self.slow_window).mean()
            out["vol_ma"] = out["volume"].rolling(self.volume_window, min_periods=self.volume_window).mean()
            prepared[symbol] = out
        return prepared

    def generate_signals(
        self,
        current_date: pd.Timestamp,
        history: Dict[str, pd.DataFrame],
        positions: Dict[str, Position],
        cash: float,
        total_equity: float,
    ) -> List[Signal]:
        del cash, total_equity
        signals: List[Signal] = []

        for symbol, hist_df in history.items():
            if len(hist_df) < 2:
                continue

            curr = hist_df.iloc[-1]
            # 仅在标的当日有有效行情且未停牌时生成信号
            if pd.Timestamp(curr["date"]) != current_date or bool(curr.get("is_suspended", False)):
                continue

            prev = hist_df.iloc[-2]
            if (
                pd.isna(curr["ma_fast"])
                or pd.isna(curr["ma_slow"])
                or pd.isna(prev["ma_fast"])
                or pd.isna(prev["ma_slow"])
            ):
                continue

            pos = positions.get(symbol)
            holding_shares = pos.total_shares if pos is not None else 0

            golden_cross = (prev["ma_fast"] <= prev["ma_slow"]) and (curr["ma_fast"] > curr["ma_slow"])
            death_cross = (prev["ma_fast"] >= prev["ma_slow"]) and (curr["ma_fast"] < curr["ma_slow"])

            if self.enable_volume_filter:
                if pd.isna(curr["vol_ma"]):
                    continue
                vol_ok = curr["vol_ma"] > 0 and curr["volume"] >= self.volume_ratio * curr["vol_ma"]
            else:
                vol_ok = True

            if holding_shares == 0 and golden_cross and vol_ok:
                if self.enable_volume_filter and curr["vol_ma"] > 0:
                    vol_mult = float(curr["volume"] / curr["vol_ma"])
                    strength = min(2.0, vol_mult)
                    reason = (
                        f"MA{self.fast_window}/MA{self.slow_window}金叉且放量"
                        f"({vol_mult:.2f}x >= {self.volume_ratio:.2f}x)"
                    )
                else:
                    strength = 1.0
                    reason = f"MA{self.fast_window}/MA{self.slow_window}金叉（未启用成交量过滤）"
                signals.append(
                    Signal(
                        date=current_date,
                        symbol=symbol,
                        action="BUY",
                        strength=strength,
                        reason=reason,
                    )
                )
            elif holding_shares > 0 and death_cross:
                signals.append(
                    Signal(
                        date=current_date,
                        symbol=symbol,
                        action="SELL",
                        strength=1.0,
                        reason=f"MA{self.fast_window}/MA{self.slow_window}死叉离场",
                    )
                )

        return signals
