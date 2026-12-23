"""回测绩效评估指标计算模块。"""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict

import numpy as np
import pandas as pd

from backtest.models import BacktestResult


def compute_performance_metrics(
    result: BacktestResult,
    risk_free_rate: float = 0.02,
    trading_days_per_year: int = 252,
) -> Dict[str, Any]:
    """计算策略与基准核心绩效指标。"""
    eq = result.equity_curve
    bench = result.benchmark_curve
    n_days = len(eq)

    if n_days == 0:
        raise ValueError("净值曲线为空，无法计算绩效指标")

    initial_cash = float(result.initial_cash)
    final_equity = float(eq["total_equity"].iloc[-1])
    total_return = final_equity / initial_cash - 1.0

    if n_days > 1:
        years = n_days / float(trading_days_per_year)
        annual_return = (1.0 + total_return) ** (1.0 / years) - 1.0 if total_return > -1.0 else -1.0
    else:
        annual_return = 0.0

    daily_returns = eq["daily_return"].astype(float)
    daily_std = float(daily_returns.std(ddof=1)) if n_days > 1 else 0.0
    annual_volatility = daily_std * np.sqrt(trading_days_per_year)

    rf_daily = risk_free_rate / float(trading_days_per_year)
    excess_daily = daily_returns - rf_daily
    excess_std = float(excess_daily.std(ddof=1)) if n_days > 1 else 0.0
    if excess_std > 1e-12:
        sharpe_ratio = float(excess_daily.mean() / excess_std * np.sqrt(trading_days_per_year))
    else:
        sharpe_ratio = 0.0

    # 最大回撤及起止日期
    nav = eq["nav"].astype(float)
    rolling_peak = nav.cummax()
    dd_series = 1.0 - nav / rolling_peak
    max_drawdown = float(dd_series.max()) if len(dd_series) > 0 else 0.0
    max_dd_idx = int(dd_series.idxmax()) if len(dd_series) > 0 else 0
    max_dd_end_date = pd.Timestamp(eq.loc[max_dd_idx, "date"]).strftime("%Y-%m-%d")
    peak_slice = nav.iloc[: max_dd_idx + 1]
    peak_idx = int(peak_slice.idxmax()) if len(peak_slice) > 0 else 0
    max_dd_start_date = pd.Timestamp(eq.loc[peak_idx, "date"]).strftime("%Y-%m-%d")

    calmar_ratio = (annual_return / max_drawdown) if max_drawdown > 1e-12 else 0.0

    # 基准（沪深300）绩效
    bench_nav = bench["benchmark_nav"].astype(float)
    bench_total_return = float(bench_nav.iloc[-1] - 1.0) if len(bench_nav) > 0 else 0.0
    if n_days > 1 and bench_total_return > -1.0:
        bench_annual_return = (1.0 + bench_total_return) ** (
            trading_days_per_year / float(n_days)
        ) - 1.0
    else:
        bench_annual_return = 0.0
    bench_max_drawdown = float(bench["benchmark_drawdown"].max()) if len(bench) > 0 else 0.0
    excess_total_return = total_return - bench_total_return

    # 交易级统计（胜率、盈亏比基于已平仓的 SELL 成交记录）
    buys = [t for t in result.trades if t.side == "BUY"]
    sells = [t for t in result.trades if t.side == "SELL"]
    wins = [t for t in sells if t.realized_pnl > 0]
    losses = [t for t in sells if t.realized_pnl < 0]

    closed_trades = len(sells)
    win_rate = (len(wins) / closed_trades) if closed_trades > 0 else 0.0

    avg_win = float(np.mean([t.realized_pnl for t in wins])) if wins else 0.0
    avg_loss = float(np.mean([abs(t.realized_pnl) for t in losses])) if losses else 0.0
    if avg_loss > 1e-12:
        profit_loss_ratio = avg_win / avg_loss
    elif avg_win > 0:
        profit_loss_ratio = float("inf")
    else:
        profit_loss_ratio = 0.0

    total_commission = float(sum(t.commission for t in result.trades))
    total_stamp_duty = float(sum(t.stamp_duty for t in result.trades))
    total_transfer_fee = float(sum(t.transfer_fee for t in result.trades))
    total_fees = total_commission + total_stamp_duty + total_transfer_fee
    total_slippage = float(sum(t.slippage_cost for t in result.trades))
    avg_position_ratio = float(eq["position_ratio"].mean())

    rejected_breakdown = dict(Counter(r.reason for r in result.rejected_orders))

    return {
        "data_source": result.data_source_used,
        "start_date": pd.Timestamp(eq["date"].iloc[0]).strftime("%Y-%m-%d"),
        "end_date": pd.Timestamp(eq["date"].iloc[-1]).strftime("%Y-%m-%d"),
        "trading_days": n_days,
        "initial_cash": round(initial_cash, 2),
        "final_equity": round(final_equity, 2),
        "total_return": total_return,
        "annual_return": annual_return,
        "annual_volatility": annual_volatility,
        "max_drawdown": max_drawdown,
        "max_drawdown_start": max_dd_start_date,
        "max_drawdown_end": max_dd_end_date,
        "sharpe_ratio": sharpe_ratio,
        "calmar_ratio": calmar_ratio,
        "benchmark_total_return": bench_total_return,
        "benchmark_annual_return": bench_annual_return,
        "benchmark_max_drawdown": bench_max_drawdown,
        "excess_total_return": excess_total_return,
        "total_executions": len(result.trades),
        "buy_count": len(buys),
        "closed_trades": closed_trades,
        "win_count": len(wins),
        "loss_count": len(losses),
        "win_rate": win_rate,
        "avg_win_pnl": avg_win,
        "avg_loss_pnl": avg_loss,
        "profit_loss_ratio": profit_loss_ratio,
        "avg_position_ratio": avg_position_ratio,
        "total_commission": total_commission,
        "total_stamp_duty": total_stamp_duty,
        "total_transfer_fee": total_transfer_fee,
        "total_fees": total_fees,
        "total_slippage": total_slippage,
        "rejected_orders_count": len(result.rejected_orders),
        "rejected_breakdown": rejected_breakdown,
        "risk_alerts_count": int(result.metadata.get("risk_alerts_count", 0)),
    }
