"""基础风控管理模块：单票仓位、总仓位上限、固定止损、移动止盈与最大回撤熔断。"""

from __future__ import annotations

from typing import Dict, List, Mapping, Optional, Tuple

import pandas as pd

from backtest.models import Order, Position
from backtest.rules import max_affordable_lot_shares
from config.loader import CostConfig, RiskConfig
from risk.alerts import AlertDispatcher, ConsoleAlertHandler, FileAlertHandler
from strategy.base import Signal


class RiskManager:
    """组合与个股风控引擎。"""

    def __init__(
        self,
        config: RiskConfig,
        dispatcher: Optional[AlertDispatcher] = None,
        console_alerts: bool = True,
        alert_log_path: Optional[str | object] = None,
    ) -> None:
        self.config = config
        if dispatcher is not None:
            self.dispatcher = dispatcher
        else:
            handlers = [ConsoleAlertHandler(enabled=console_alerts)]
            if alert_log_path is not None:
                handlers.append(FileAlertHandler(str(alert_log_path), truncate_on_init=True))
            self.dispatcher = AlertDispatcher(handlers)

        self.peak_equity: float = 0.0
        self.circuit_breaker_active: bool = False
        self._last_alerted_dd_bucket: int = 0

    def reset(self, initial_equity: float) -> None:
        self.peak_equity = float(initial_equity)
        self.circuit_breaker_active = False
        self._last_alerted_dd_bucket = 0

    def evaluate_end_of_day(
        self,
        current_date: pd.Timestamp,
        bars_today: Mapping[str, Mapping[str, object]],
        positions: Mapping[str, Position],
        total_equity: float,
    ) -> List[Order]:
        """在 T 日收盘后执行组合级与个股级风控检查，返回需在 T+1 日开盘执行的风控卖出委托。"""
        risk_orders: List[Order] = []

        # 1. 组合最大回撤熔断检查
        if total_equity > self.peak_equity:
            self.peak_equity = total_equity

        drawdown = 0.0
        if self.peak_equity > 0:
            drawdown = max(0.0, 1.0 - total_equity / self.peak_equity)

        dd_threshold = self.config.max_drawdown_circuit_breaker
        if dd_threshold > 0 and drawdown >= dd_threshold:
            dd_bucket = int(drawdown * 100 // 2)  # 每多回撤 2% 再次提醒，避免每日刷屏
            if not self.circuit_breaker_active or dd_bucket > self._last_alerted_dd_bucket:
                self.circuit_breaker_active = True
                self._last_alerted_dd_bucket = dd_bucket
                self.dispatcher.notify(
                    date=current_date,
                    level="CRITICAL",
                    rule="MAX_DRAWDOWN_CIRCUIT_BREAKER",
                    message=(
                        f"组合回撤达到 {drawdown * 100:.2f}% >= 熔断阈值 {dd_threshold * 100:.2f}%，"
                        f"当前净值 {total_equity:,.2f}（峰值 {self.peak_equity:,.2f}），"
                        + ("已暂停新开仓。" if self.config.halt_buy_on_circuit_breaker else "请人工复核风险。")
                    ),
                )
        elif self.circuit_breaker_active and drawdown <= dd_threshold * 0.7:
            self.circuit_breaker_active = False
            self._last_alerted_dd_bucket = 0
            self.dispatcher.notify(
                date=current_date,
                level="INFO",
                rule="CIRCUIT_BREAKER_RECOVERED",
                message=f"组合回撤修复至 {drawdown * 100:.2f}%，解除新开仓限制。",
            )

        # 2. 个股固定止损与移动止盈检查（仅在当日未停牌时基于收盘价触发，次日开盘执行）
        for symbol, pos in positions.items():
            if pos.total_shares <= 0 or pos.avg_cost <= 0:
                continue

            bar = bars_today.get(symbol)
            if bar is None or bool(bar.get("is_suspended", False)):
                continue

            close_p = float(bar["close"])
            if close_p <= 0:
                continue

            if close_p > pos.highest_close:
                pos.highest_close = close_p

            # 固定比例止损
            if self.config.stop_loss_pct > 0:
                loss_pct = 1.0 - close_p / pos.avg_cost
                if loss_pct >= self.config.stop_loss_pct:
                    self.dispatcher.notify(
                        date=current_date,
                        level="WARNING",
                        rule="FIXED_STOP_LOSS",
                        symbol=symbol,
                        message=(
                            f"触发固定止损：收盘价 {close_p:.2f} 较成本 {pos.avg_cost:.2f} "
                            f"下跌 {loss_pct * 100:.2f}% >= {self.config.stop_loss_pct * 100:.2f}%，"
                            f"计划次日开盘清仓。"
                        ),
                    )
                    risk_orders.append(
                        Order(
                            signal_date=current_date,
                            symbol=symbol,
                            side="SELL",
                            shares=pos.total_shares,
                            reason=f"固定止损({loss_pct * 100:.2f}%)",
                            source="risk",
                        )
                    )
                    continue

            # 移动止盈（需先盈利达到激活阈值，且自持仓最高收盘价回撤达到设定比例）
            if self.config.trailing_stop_pct > 0 and pos.highest_close > 0:
                peak_gain = pos.highest_close / pos.avg_cost - 1.0
                pullback = 1.0 - close_p / pos.highest_close
                if (
                    peak_gain >= self.config.trailing_stop_activation_pct
                    and pullback >= self.config.trailing_stop_pct
                ):
                    self.dispatcher.notify(
                        date=current_date,
                        level="WARNING",
                        rule="TRAILING_TAKE_PROFIT",
                        symbol=symbol,
                        message=(
                            f"触发移动止盈：最高收盘 {pos.highest_close:.2f}（浮盈 {peak_gain * 100:.2f}%），"
                            f"当前收盘 {close_p:.2f} 回撤 {pullback * 100:.2f}% >= "
                            f"{self.config.trailing_stop_pct * 100:.2f}%，计划次日开盘止盈。"
                        ),
                    )
                    risk_orders.append(
                        Order(
                            signal_date=current_date,
                            symbol=symbol,
                            side="SELL",
                            shares=pos.total_shares,
                            reason=f"移动止盈(自高点回撤{pullback * 100:.2f}%)",
                            source="risk",
                        )
                    )

        return risk_orders

    def size_buy_order(
        self,
        signal: Signal,
        exec_date: pd.Timestamp,
        raw_price: float,
        available_cash: float,
        total_equity: float,
        positions: Mapping[str, Position],
        costs: CostConfig,
    ) -> Tuple[int, str]:
        """根据单票上限、总仓位上限、回撤熔断及 100 股整手规则计算允许买入股数。"""
        if self.circuit_breaker_active and self.config.halt_buy_on_circuit_breaker:
            self.dispatcher.notify(
                date=exec_date,
                level="WARNING",
                rule="BUY_BLOCKED_BY_CIRCUIT_BREAKER",
                symbol=signal.symbol,
                message="组合处于最大回撤熔断状态，拦截新买入委托。",
            )
            return 0, "RISK_CIRCUIT_BREAKER"

        if total_equity <= 0 or available_cash <= 0 or raw_price <= 0:
            return 0, "INSUFFICIENT_CASH"

        # 计算总仓位可用额度
        current_mv = sum(p.market_value for p in positions.values())
        max_total_mv = total_equity * self.config.max_total_position_pct
        total_room = max(0.0, max_total_mv - current_mv)
        if total_room <= 0:
            return 0, "RISK_MAX_TOTAL_POSITION"

        # 计算单票可用额度
        req_weight = (
            signal.target_weight
            if signal.target_weight is not None
            else self.config.max_single_position_pct
        )
        capped_weight = min(req_weight, self.config.max_single_position_pct)
        current_sym_mv = positions[signal.symbol].market_value if signal.symbol in positions else 0.0
        single_room = max(0.0, total_equity * capped_weight - current_sym_mv)
        if single_room <= 0:
            return 0, "RISK_MAX_SINGLE_POSITION"

        alloc_cash = min(available_cash, total_room, single_room)
        shares = max_affordable_lot_shares(alloc_cash, raw_price, costs)
        if shares < 100:
            return 0, "INSUFFICIENT_FOR_ONE_LOT"

        return shares, "OK"
