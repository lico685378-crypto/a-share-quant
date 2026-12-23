"""事件驱动 A股日频回测引擎：严格执行 T+1、涨跌停、停牌、整手与交易成本规则。"""

from __future__ import annotations

from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from backtest.models import (
    BacktestResult,
    Order,
    PortfolioSnapshot,
    Position,
    RejectedOrder,
    TradeRecord,
)
from backtest.rules import (
    calculate_trade_costs,
    check_buy_tradable,
    check_sell_tradable,
    get_limit_pct,
    is_bar_suspended,
)
from config.loader import SymbolSpec, SystemConfig
from risk.manager import RiskManager
from strategy.base import BaseStrategy, Signal


class AShareBacktestEngine:
    """严格防未来函数的 A股日频事件驱动回测引擎。

    时间线设计（以交易日 T 为例）：
    1. [开盘前] T+1 交收解冻：将 T-1 及之前买入的冻结股数转入可卖股数；
    2. [开盘撮合] 执行 T-1 日收盘生成的 pending_orders（默认按 T 日开盘价撮合，先卖后买）：
       - 停牌/无数据不撮合；
       - 涨停不买入、跌停不卖出；
       - 买入按 100 股向下取整，成交后计入 frozen_shares（当日不可卖出）；
       - 扣除滑点、佣金（含最低 5 元）、卖出印花税与双向过户费；
    3. [收盘估值] 按当日有效收盘价更新持仓市值（停牌日沿用最后有效收盘价），记录组合净值；
    4. [收盘后] 仅向风控与策略暴露 `<= T` 日历史切片，生成 T+1 日待执行委托。
    """

    def __init__(
        self,
        config: SystemConfig,
        strategy: BaseStrategy,
        risk_manager: Optional[RiskManager] = None,
        console_alerts: bool = True,
    ) -> None:
        self.config = config
        self.strategy = strategy
        self.risk_manager = risk_manager or RiskManager(
            config=config.risk,
            console_alerts=console_alerts,
            alert_log_path=config.risk.resolved_alert_log_path(config.base_dir),
        )

    def _build_trading_calendar(
        self,
        stock_data: Dict[str, pd.DataFrame],
        benchmark_df: pd.DataFrame,
    ) -> List[pd.Timestamp]:
        start_ts = pd.Timestamp(self.config.backtest.start_date)
        end_ts = pd.Timestamp(self.config.backtest.end_date)

        date_set = set()
        if benchmark_df is not None and not benchmark_df.empty:
            b_dates = benchmark_df["date"]
            date_set.update(b_dates[(b_dates >= start_ts) & (b_dates <= end_ts)].tolist())
        for df in stock_data.values():
            if not df.empty:
                s_dates = df["date"]
                date_set.update(s_dates[(s_dates >= start_ts) & (s_dates <= end_ts)].tolist())

        calendar = sorted(pd.Timestamp(d) for d in date_set)
        if not calendar:
            raise RuntimeError(
                f"回测区间 [{self.config.backtest.start_date}, {self.config.backtest.end_date}] 内无有效交易日数据。"
            )
        return calendar

    def _get_symbol_spec(self, symbol: str) -> SymbolSpec:
        return self.config.symbol_map.get(symbol, SymbolSpec(code=symbol))

    def run(
        self,
        stock_data: Dict[str, pd.DataFrame],
        benchmark_df: pd.DataFrame,
        data_source_used: str = "unknown",
    ) -> BacktestResult:
        """运行端到端回测并返回 BacktestResult。"""
        # 1. 由策略预计算因果指标（不得包含未来函数）
        prepared_data = self.strategy.prepare_data(stock_data)

        # 建立按日期快速查找索引与 O(1) 切片位置映射，确保向策略传入的 history 严格截止 <= T 日
        date_to_pos: Dict[str, Dict[pd.Timestamp, int]] = {}
        date_to_bar: Dict[str, Dict[pd.Timestamp, Dict[str, object]]] = {}
        for sym, df in prepared_data.items():
            df_reset = df.sort_values("date").reset_index(drop=True)
            prepared_data[sym] = df_reset
            pos_map: Dict[pd.Timestamp, int] = {}
            bar_map: Dict[pd.Timestamp, Dict[str, object]] = {}
            records = df_reset.to_dict("records")
            for idx, rec in enumerate(records):
                ts = pd.Timestamp(rec["date"])
                pos_map[ts] = idx
                bar_map[ts] = rec
            date_to_pos[sym] = pos_map
            date_to_bar[sym] = bar_map

        calendar = self._build_trading_calendar(prepared_data, benchmark_df)

        initial_cash = float(self.config.backtest.initial_cash)
        cash = initial_cash
        positions: Dict[str, Position] = {}
        pending_orders: List[Order] = []
        trades: List[TradeRecord] = []
        rejected_orders: List[RejectedOrder] = []
        snapshots: List[PortfolioSnapshot] = []
        signal_records: List[Dict[str, object]] = []

        self.risk_manager.reset(initial_cash)

        prev_equity = initial_cash
        peak_equity = initial_cash

        exec_price_mode = self.config.backtest.execution_price
        limit_check_mode = self.config.backtest.limit_check_mode

        for dt in calendar:
            # --- 阶段 A：开盘前执行 T+1 交收解冻 ---
            for pos in positions.values():
                pos.roll_day_t_plus_1()

            bars_today: Dict[str, Dict[str, object]] = {}
            for sym in prepared_data:
                bar = date_to_bar[sym].get(dt)
                if bar is not None:
                    bars_today[sym] = bar

            # --- 阶段 B：开盘撮合 T-1 日收盘生成的委托（先卖后买） ---
            if pending_orders:
                sell_orders = [o for o in pending_orders if o.side == "SELL"]
                buy_orders = [o for o in pending_orders if o.side == "BUY"]

                # B1. 先处理卖出委托，释放可用现金
                for order in sell_orders:
                    sym = order.symbol
                    pos = positions.get(sym)
                    if pos is None or pos.total_shares <= 0:
                        continue

                    if pos.available_shares <= 0:
                        rejected_orders.append(
                            RejectedOrder(
                                attempt_date=dt,
                                signal_date=order.signal_date,
                                symbol=sym,
                                side="SELL",
                                reason="T_PLUS_1_LOCKED",
                                detail="当日买入仓位受 T+1 限制，次日方可卖出",
                            )
                        )
                        continue

                    spec = self._get_symbol_spec(sym)
                    limit_pct = get_limit_pct(sym, is_st=spec.is_st)
                    bar = bars_today.get(sym)
                    tradable, block_reason = check_sell_tradable(
                        bar=bar,
                        limit_pct=limit_pct,
                        execution_price=exec_price_mode,
                        limit_check_mode=limit_check_mode,
                    )
                    if not tradable:
                        rejected_orders.append(
                            RejectedOrder(
                                attempt_date=dt,
                                signal_date=order.signal_date,
                                symbol=sym,
                                side="SELL",
                                reason=block_reason,
                                detail=f"卖出受阻: {block_reason} (涨跌幅限制 ±{limit_pct*100:.0f}%)",
                            )
                        )
                        continue

                    assert bar is not None
                    raw_price = float(bar[exec_price_mode])
                    req_shares = order.shares if order.shares is not None else pos.available_shares
                    sell_shares = min(int(req_shares), pos.available_shares)
                    if sell_shares <= 0:
                        continue

                    cost_detail = calculate_trade_costs("SELL", raw_price, sell_shares, self.config.costs)
                    net_proceeds = cost_detail.gross_amount - cost_detail.total_fee
                    cost_basis = pos.avg_cost * sell_shares
                    realized_pnl = net_proceeds - cost_basis
                    realized_ret = (realized_pnl / cost_basis) if cost_basis > 0 else 0.0

                    cash += net_proceeds
                    pos.available_shares -= sell_shares
                    pos.last_price = raw_price

                    trades.append(
                        TradeRecord(
                            trade_date=dt,
                            signal_date=order.signal_date,
                            symbol=sym,
                            name=spec.name or sym,
                            side="SELL",
                            shares=sell_shares,
                            raw_price=cost_detail.raw_price,
                            exec_price=cost_detail.exec_price,
                            gross_amount=cost_detail.gross_amount,
                            commission=cost_detail.commission,
                            stamp_duty=cost_detail.stamp_duty,
                            transfer_fee=cost_detail.transfer_fee,
                            total_fee=cost_detail.total_fee,
                            slippage_cost=cost_detail.slippage_cost,
                            net_cash_flow=net_proceeds,
                            realized_pnl=realized_pnl,
                            realized_return_pct=realized_ret,
                            reason=order.reason,
                            source=order.source,
                        )
                    )

                    if pos.total_shares <= 0:
                        del positions[sym]

                # B2. 再处理买入委托（开盘前按当时已知开盘价/前收估值，绝不偷看当日收盘价）
                for sym, pos in positions.items():
                    b = bars_today.get(sym)
                    if b is not None and not is_bar_suspended(b):
                        pos.last_price = float(b[exec_price_mode])

                for order in buy_orders:
                    sym = order.symbol
                    spec = self._get_symbol_spec(sym)
                    limit_pct = get_limit_pct(sym, is_st=spec.is_st)
                    bar = bars_today.get(sym)

                    tradable, block_reason = check_buy_tradable(
                        bar=bar,
                        limit_pct=limit_pct,
                        execution_price=exec_price_mode,
                        limit_check_mode=limit_check_mode,
                    )
                    if not tradable:
                        rejected_orders.append(
                            RejectedOrder(
                                attempt_date=dt,
                                signal_date=order.signal_date,
                                symbol=sym,
                                side="BUY",
                                reason=block_reason,
                                detail=f"买入受阻: {block_reason} (涨跌幅限制 ±{limit_pct*100:.0f}%)",
                            )
                        )
                        continue

                    assert bar is not None
                    raw_price = float(bar[exec_price_mode])
                    pre_trade_equity = cash + sum(p.market_value for p in positions.values())

                    sig_proxy = Signal(
                        date=order.signal_date,
                        symbol=sym,
                        action="BUY",
                        target_weight=order.target_weight,
                        reason=order.reason,
                    )
                    buy_shares, risk_reason = self.risk_manager.size_buy_order(
                        signal=sig_proxy,
                        exec_date=dt,
                        raw_price=raw_price,
                        available_cash=cash,
                        total_equity=pre_trade_equity,
                        positions=positions,
                        costs=self.config.costs,
                    )
                    if buy_shares < 100:
                        rejected_orders.append(
                            RejectedOrder(
                                attempt_date=dt,
                                signal_date=order.signal_date,
                                symbol=sym,
                                side="BUY",
                                reason=risk_reason,
                                detail=f"风控或资金约束拦截买入: {risk_reason}",
                            )
                        )
                        continue

                    cost_detail = calculate_trade_costs("BUY", raw_price, buy_shares, self.config.costs)
                    total_outflow = cost_detail.gross_amount + cost_detail.total_fee
                    if total_outflow > cash + 1e-6:
                        rejected_orders.append(
                            RejectedOrder(
                                attempt_date=dt,
                                signal_date=order.signal_date,
                                symbol=sym,
                                side="BUY",
                                reason="INSUFFICIENT_CASH",
                                detail=f"所需资金 {total_outflow:.2f} 超过可用现金 {cash:.2f}",
                            )
                        )
                        continue

                    cash -= total_outflow
                    pos = positions.get(sym)
                    if pos is None:
                        pos = Position(
                            symbol=sym,
                            available_shares=0,
                            frozen_shares=buy_shares,  # T+1 冻结：当日不可卖出
                            avg_cost=total_outflow / buy_shares,
                            last_price=raw_price,
                            highest_close=cost_detail.exec_price,
                            entry_date=dt,
                        )
                        positions[sym] = pos
                    else:
                        old_total = pos.total_shares
                        new_total = old_total + buy_shares
                        pos.avg_cost = (pos.avg_cost * old_total + total_outflow) / new_total
                        pos.frozen_shares += buy_shares
                        pos.last_price = raw_price

                    trades.append(
                        TradeRecord(
                            trade_date=dt,
                            signal_date=order.signal_date,
                            symbol=sym,
                            name=spec.name or sym,
                            side="BUY",
                            shares=buy_shares,
                            raw_price=cost_detail.raw_price,
                            exec_price=cost_detail.exec_price,
                            gross_amount=cost_detail.gross_amount,
                            commission=cost_detail.commission,
                            stamp_duty=cost_detail.stamp_duty,
                            transfer_fee=cost_detail.transfer_fee,
                            total_fee=cost_detail.total_fee,
                            slippage_cost=cost_detail.slippage_cost,
                            net_cash_flow=-total_outflow,
                            realized_pnl=0.0,
                            realized_return_pct=0.0,
                            reason=order.reason,
                            source=order.source,
                        )
                    )

                pending_orders = []

            # --- 阶段 C：收盘按有效收盘价估值（停牌日沿用最后有效收盘价） ---
            for sym, pos in positions.items():
                bar = bars_today.get(sym)
                if bar is not None and not is_bar_suspended(bar):
                    pos.last_price = float(bar["close"])

            market_value = sum(pos.market_value for pos in positions.values())
            total_equity = cash + market_value
            daily_ret = (total_equity / prev_equity - 1.0) if prev_equity > 0 else 0.0
            cum_ret = total_equity / initial_cash - 1.0
            peak_equity = max(peak_equity, total_equity)
            drawdown = max(0.0, 1.0 - total_equity / peak_equity) if peak_equity > 0 else 0.0
            pos_ratio = market_value / total_equity if total_equity > 0 else 0.0

            snapshots.append(
                PortfolioSnapshot(
                    date=dt,
                    cash=cash,
                    market_value=market_value,
                    total_equity=total_equity,
                    position_ratio=pos_ratio,
                    daily_return=daily_ret,
                    cum_return=cum_ret,
                    drawdown=drawdown,
                    holdings_count=len(positions),
                )
            )
            prev_equity = total_equity

            # --- 阶段 D：收盘后仅基于 <= T 日数据生成 T+1 日待执行委托 ---
            risk_orders = self.risk_manager.evaluate_end_of_day(
                current_date=dt,
                bars_today=bars_today,
                positions=positions,
                total_equity=total_equity,
            )

            # 构造严格截断至 <= dt 的历史字典，彻底杜绝未来函数
            history_slice: Dict[str, pd.DataFrame] = {}
            for sym, df in prepared_data.items():
                idx = date_to_pos[sym].get(dt)
                if idx is not None:
                    history_slice[sym] = df.iloc[: idx + 1]
                else:
                    # 当日无记录时仅提供严格早于 dt 的历史
                    history_slice[sym] = df[df["date"] < dt]

            signals = self.strategy.generate_signals(
                current_date=dt,
                history=history_slice,
                positions=positions,
                cash=cash,
                total_equity=total_equity,
            )

            risk_sell_symbols = {o.symbol for o in risk_orders if o.side == "SELL"}
            next_orders: List[Order] = list(risk_orders)

            seen_signal_symbols = set(risk_sell_symbols)
            for sig in signals:
                action = sig.action.upper()
                if action not in {"BUY", "SELL"}:
                    continue
                if sig.symbol in seen_signal_symbols:
                    continue
                seen_signal_symbols.add(sig.symbol)

                if action == "BUY":
                    next_orders.append(
                        Order(
                            signal_date=dt,
                            symbol=sig.symbol,
                            side="BUY",
                            target_weight=sig.target_weight,
                            reason=sig.reason,
                            source="strategy",
                        )
                    )
                elif action == "SELL":
                    pos = positions.get(sig.symbol)
                    if pos is not None and pos.total_shares > 0:
                        next_orders.append(
                            Order(
                                signal_date=dt,
                                symbol=sig.symbol,
                                side="SELL",
                                shares=pos.total_shares,
                                reason=sig.reason,
                                source="strategy",
                            )
                        )

            for ord_item in next_orders:
                bar_sig = bars_today.get(ord_item.symbol)
                sig_price = float(bar_sig["close"]) if bar_sig is not None else float("nan")
                signal_records.append(
                    {
                        "signal_date": dt.strftime("%Y-%m-%d"),
                        "symbol": ord_item.symbol,
                        "side": ord_item.side,
                        "price": sig_price,
                        "source": ord_item.source,
                        "reason": ord_item.reason,
                    }
                )

            pending_orders = next_orders

        equity_df = pd.DataFrame(
            [
                {
                    "date": s.date,
                    "cash": round(s.cash, 2),
                    "market_value": round(s.market_value, 2),
                    "total_equity": round(s.total_equity, 2),
                    "nav": s.total_equity / initial_cash,
                    "position_ratio": s.position_ratio,
                    "daily_return": s.daily_return,
                    "cum_return": s.cum_return,
                    "drawdown": s.drawdown,
                    "holdings_count": s.holdings_count,
                }
                for s in snapshots
            ]
        )

        # 对齐沪深300基准曲线至回测交易日历
        bench_aligned = self._align_benchmark(benchmark_df, equity_df["date"])

        return BacktestResult(
            equity_curve=equity_df,
            trades=trades,
            rejected_orders=rejected_orders,
            benchmark_curve=bench_aligned,
            data_source_used=data_source_used,
            initial_cash=initial_cash,
            final_equity=float(equity_df["total_equity"].iloc[-1]),
            metadata={
                "strategy": self.strategy.name,
                "strategy_params": self.strategy.params,
                "symbols": [s.code for s in self.config.symbols],
                "benchmark": self.config.benchmark.code,
                "start_date": equity_df["date"].iloc[0].strftime("%Y-%m-%d"),
                "end_date": equity_df["date"].iloc[-1].strftime("%Y-%m-%d"),
                "trading_days": len(equity_df),
                "risk_alerts_count": len(self.risk_manager.dispatcher.history),
            },
            risk_alerts=list(self.risk_manager.dispatcher.history),
            prepared_data=prepared_data,
            signal_records=signal_records,
        )

    def _align_benchmark(
        self,
        benchmark_df: pd.DataFrame,
        dates: pd.Series,
    ) -> pd.DataFrame:
        cal_df = pd.DataFrame({"date": pd.to_datetime(dates)})
        if benchmark_df is None or benchmark_df.empty:
            cal_df["close"] = np.nan
            cal_df["benchmark_nav"] = 1.0
            cal_df["benchmark_daily_return"] = 0.0
            cal_df["benchmark_drawdown"] = 0.0
            return cal_df

        b = benchmark_df[["date", "close"]].copy()
        b["date"] = pd.to_datetime(b["date"])
        merged = pd.merge(cal_df, b, on="date", how="left").sort_values("date").reset_index(drop=True)
        merged["close"] = merged["close"].ffill().bfill()

        base_close = float(merged["close"].iloc[0])
        merged["benchmark_nav"] = merged["close"] / base_close if base_close > 0 else 1.0
        merged["benchmark_daily_return"] = merged["benchmark_nav"].pct_change().fillna(0.0)
        peak = merged["benchmark_nav"].cummax()
        merged["benchmark_drawdown"] = np.where(peak > 0, 1.0 - merged["benchmark_nav"] / peak, 0.0)
        return merged
