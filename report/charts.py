"""Plotly 交互式中文可视化图表构建模块（供 Streamlit Web 界面复用）。"""

from __future__ import annotations

from typing import Dict, Optional

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from backtest.models import BacktestResult

# 中文 A股惯例：红涨绿跌
COLOR_UP = "#e11d48"
COLOR_DOWN = "#16a34a"
COLOR_STRATEGY = "#2563eb"
COLOR_BENCHMARK = "#f59e0b"
COLOR_MA_FAST = "#f97316"
COLOR_MA_SLOW = "#7c3aed"
COLOR_BUY_MARKER = "#dc2626"
COLOR_SELL_MARKER = "#0284c7"
COLOR_RISK_SELL = "#9333ea"

REJECT_REASON_CN: Dict[str, str] = {
    "T_PLUS_1_LOCKED": "T+1 交收锁定",
    "LIMIT_UP_OPEN": "开盘涨停无法买入",
    "LIMIT_UP_CLOSE": "收盘涨停限制买入",
    "LIMIT_DOWN_OPEN": "开盘跌停无法卖出",
    "LIMIT_DOWN_CLOSE": "收盘跌停限制卖出",
    "SUSPENDED": "停牌/无成交跳过",
    "RISK_CIRCUIT_BREAKER": "组合回撤熔断拦截",
    "RISK_MAX_TOTAL_POSITION": "达到总仓位上限",
    "RISK_MAX_SINGLE_POSITION": "达到单票仓位上限",
    "INSUFFICIENT_FOR_ONE_LOT": "不足 1 手（100 股）",
    "INSUFFICIENT_CASH": "可用资金不足",
}

ALERT_RULE_CN: Dict[str, str] = {
    "FIXED_STOP_LOSS": "固定比例止损",
    "TRAILING_TAKE_PROFIT": "移动止盈",
    "MAX_DRAWDOWN_CIRCUIT_BREAKER": "最大回撤熔断",
    "CIRCUIT_BREAKER_RECOVERED": "回撤熔断解除",
    "BUY_BLOCKED_BY_CIRCUIT_BREAKER": "熔断期拦截买入",
}


def _compute_missing_date_breaks(dates: pd.Series) -> list[dict]:
    """计算行情区间内的周末与法定节假日缺口，消除 K 线图空白间隙。"""
    ts = pd.to_datetime(dates).dropna().sort_values().unique()
    if len(ts) < 2:
        return [dict(bounds=["sat", "mon"])]
    full_range = pd.date_range(start=ts[0], end=ts[-1], freq="D")
    trading_set = set(pd.DatetimeIndex(ts).normalize())
    missing = [d.strftime("%Y-%m-%d") for d in full_range if d not in trading_set]
    return [dict(values=missing)] if missing else []


def build_equity_and_drawdown_figure(
    result: BacktestResult,
    benchmark_label: str = "沪深300 (000300)",
    show_return_pct: bool = False,
) -> go.Figure:
    """构建「资金曲线 + 动态回撤」联动交互式 Plotly 图表。"""
    eq = result.equity_curve.copy()
    bench = result.benchmark_curve.copy()
    dates = pd.to_datetime(eq["date"])

    if show_return_pct:
        strat_y = (eq["nav"] - 1.0) * 100.0
        bench_y = (bench["benchmark_nav"] - 1.0) * 100.0
        y1_title = "累计收益率 (%)"
        y1_suffix = "%"
        baseline = 0.0
    else:
        strat_y = eq["nav"]
        bench_y = bench["benchmark_nav"]
        y1_title = "归一化净值"
        y1_suffix = ""
        baseline = 1.0

    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.07,
        row_heights=[0.68, 0.32],
        subplot_titles=(
            f"策略收益曲线 vs {benchmark_label}",
            "动态回撤对比 (%)",
        ),
    )

    custom_strat = np.stack(
        [
            eq["total_equity"].to_numpy(dtype=float),
            (eq["cum_return"] * 100.0).to_numpy(dtype=float),
            (eq["position_ratio"] * 100.0).to_numpy(dtype=float),
        ],
        axis=-1,
    )

    fig.add_trace(
        go.Scatter(
            x=dates,
            y=strat_y,
            name="策略表现",
            mode="lines",
            line=dict(color=COLOR_STRATEGY, width=2.4),
            customdata=custom_strat,
            hovertemplate=(
                "<b>策略</b><br>"
                + (f"数值: %{{y:.2f}}{y1_suffix}<br>" if show_return_pct else "净值: %{y:.4f}<br>")
                + "累计收益: %{customdata[1]:+.2f}%<br>"
                + "总资产: ¥%{customdata[0]:,.2f}<br>"
                + "股票仓位: %{customdata[2]:.1f}%<extra></extra>"
            ),
        ),
        row=1,
        col=1,
    )

    fig.add_trace(
        go.Scatter(
            x=dates,
            y=bench_y,
            name=benchmark_label,
            mode="lines",
            line=dict(color=COLOR_BENCHMARK, width=1.9, dash="dash"),
            hovertemplate=(
                f"<b>{benchmark_label}</b><br>"
                + (f"数值: %{{y:.2f}}{y1_suffix}<extra></extra>" if show_return_pct else "净值: %{y:.4f}<extra></extra>")
            ),
        ),
        row=1,
        col=1,
    )

    fig.add_hline(y=baseline, line_dash="dot", line_color="#94a3b8", line_width=1.0, row=1, col=1)

    # 动态回撤子图
    fig.add_trace(
        go.Scatter(
            x=dates,
            y=-eq["drawdown"] * 100.0,
            name="策略回撤",
            mode="lines",
            fill="tozeroy",
            fillcolor="rgba(225, 29, 72, 0.16)",
            line=dict(color=COLOR_UP, width=1.6),
            hovertemplate="策略回撤: %{y:.2f}%<extra></extra>",
        ),
        row=2,
        col=1,
    )

    fig.add_trace(
        go.Scatter(
            x=dates,
            y=-bench["benchmark_drawdown"] * 100.0,
            name="基准回撤",
            mode="lines",
            line=dict(color=COLOR_BENCHMARK, width=1.3, dash="dot"),
            hovertemplate="基准回撤: %{y:.2f}%<extra></extra>",
        ),
        row=2,
        col=1,
    )

    fig.update_layout(
        height=610,
        hovermode="x unified",
        template="plotly_white",
        margin=dict(l=55, r=25, t=60, b=35),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.03,
            xanchor="left",
            x=0.0,
            bgcolor="rgba(255,255,255,0.8)",
        ),
    )

    fig.update_yaxes(title_text=y1_title, row=1, col=1, gridcolor="#eef2f6")
    fig.update_yaxes(title_text="回撤 (%)", row=2, col=1, gridcolor="#eef2f6")
    fig.update_xaxes(
        rangeselector=dict(
            buttons=[
                dict(count=3, label="近3月", step="month", stepmode="backward"),
                dict(count=6, label="近6月", step="month", stepmode="backward"),
                dict(count=1, label="近1年", step="year", stepmode="backward"),
                dict(step="all", label="全部"),
            ],
            bgcolor="#f1f5f9",
            activecolor="#dbeafe",
        ),
        row=1,
        col=1,
    )
    fig.update_xaxes(title_text="交易日期", row=2, col=1, showgrid=True, gridcolor="#eef2f6")
    return fig


def build_stock_kline_figure(
    symbol: str,
    symbol_name: str,
    df_bars: pd.DataFrame,
    trades_df: pd.DataFrame,
    signals_df: Optional[pd.DataFrame] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    fast_window: int = 10,
    slow_window: int = 30,
    volume_window: int = 20,
    show_signals: bool = True,
) -> go.Figure:
    """构建个股交互式日 K 线 + 双均线 + 成交量 + 买卖点（B/S）图。"""
    df = df_bars.copy()
    df["date"] = pd.to_datetime(df["date"])
    if start_date:
        df = df[df["date"] >= pd.Timestamp(start_date)]
    if end_date:
        df = df[df["date"] <= pd.Timestamp(end_date)]
    df = df.sort_values("date").reset_index(drop=True)

    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.06,
        row_heights=[0.72, 0.28],
        subplot_titles=(
            f"{symbol} {symbol_name} 日 K 线与买卖点（前复权 qfq）",
            "成交量（股）与均量线",
        ),
    )

    if df.empty:
        fig.update_layout(height=540, template="plotly_white")
        return fig

    # 1. 日 K 线（红涨绿跌）
    fig.add_trace(
        go.Candlestick(
            x=df["date"],
            open=df["open"],
            high=df["high"],
            low=df["low"],
            close=df["close"],
            name="日K线",
            increasing=dict(line=dict(color=COLOR_UP, width=1), fillcolor=COLOR_UP),
            decreasing=dict(line=dict(color=COLOR_DOWN, width=1), fillcolor=COLOR_DOWN),
        ),
        row=1,
        col=1,
    )

    # 2. 快慢均线
    if "ma_fast" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df["date"],
                y=df["ma_fast"],
                name=f"MA{fast_window}（快线）",
                mode="lines",
                line=dict(color=COLOR_MA_FAST, width=1.6),
                hovertemplate=f"MA{fast_window}: %{{y:.2f}}<extra></extra>",
            ),
            row=1,
            col=1,
        )
    if "ma_slow" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df["date"],
                y=df["ma_slow"],
                name=f"MA{slow_window}（慢线）",
                mode="lines",
                line=dict(color=COLOR_MA_SLOW, width=1.6),
                hovertemplate=f"MA{slow_window}: %{{y:.2f}}<extra></extra>",
            ),
            row=1,
            col=1,
        )

    # 3. T 日收盘信号点（可选，展示策略触发点与 T+1 成交点的区别）
    if show_signals and signals_df is not None and not signals_df.empty:
        sym_sigs = signals_df[signals_df["symbol"] == symbol].copy()
        if not sym_sigs.empty:
            sym_sigs["signal_date_ts"] = pd.to_datetime(sym_sigs["signal_date"])
            if start_date:
                sym_sigs = sym_sigs[sym_sigs["signal_date_ts"] >= pd.Timestamp(start_date)]
            if end_date:
                sym_sigs = sym_sigs[sym_sigs["signal_date_ts"] <= pd.Timestamp(end_date)]

            buy_sigs = sym_sigs[sym_sigs["side"] == "BUY"]
            if not buy_sigs.empty:
                fig.add_trace(
                    go.Scatter(
                        x=buy_sigs["signal_date_ts"],
                        y=buy_sigs["price"],
                        name="买入信号(T日收盘)",
                        mode="markers",
                        marker=dict(
                            symbol="circle-open",
                            size=9,
                            color=COLOR_BUY_MARKER,
                            line=dict(width=2),
                        ),
                        customdata=buy_sigs[["reason"]].to_numpy(),
                        hovertemplate=(
                            "<b>买入信号（T日收盘）</b><br>"
                            "日期: %{x|%Y-%m-%d}<br>"
                            "收盘价: %{y:.2f}<br>"
                            "原因: %{customdata[0]}<extra></extra>"
                        ),
                    ),
                    row=1,
                    col=1,
                )

            sell_sigs = sym_sigs[sym_sigs["side"] == "SELL"]
            if not sell_sigs.empty:
                fig.add_trace(
                    go.Scatter(
                        x=sell_sigs["signal_date_ts"],
                        y=sell_sigs["price"],
                        name="卖出信号(T日收盘)",
                        mode="markers",
                        marker=dict(
                            symbol="diamond-open",
                            size=9,
                            color=COLOR_SELL_MARKER,
                            line=dict(width=2),
                        ),
                        customdata=sell_sigs[["reason", "source"]].to_numpy(),
                        hovertemplate=(
                            "<b>卖出信号（T日收盘）</b><br>"
                            "日期: %{x|%Y-%m-%d}<br>"
                            "收盘价: %{y:.2f}<br>"
                            "来源: %{customdata[1]}<br>"
                            "原因: %{customdata[0]}<extra></extra>"
                        ),
                    ),
                    row=1,
                    col=1,
                )

    # 4. 实际成交点 B / S（T+1 开盘撮合价）
    if trades_df is not None and not trades_df.empty:
        sym_trades = trades_df[trades_df["symbol"] == symbol].copy()
        if not sym_trades.empty:
            sym_trades["trade_date_ts"] = pd.to_datetime(sym_trades["trade_date"])

            buys = sym_trades[sym_trades["side"] == "BUY"]
            if not buys.empty:
                fig.add_trace(
                    go.Scatter(
                        x=buys["trade_date_ts"],
                        y=buys["exec_price"],
                        name="买入成交 (B)",
                        mode="markers+text",
                        text=["B"] * len(buys),
                        textposition="bottom center",
                        textfont=dict(color=COLOR_BUY_MARKER, size=12, family="Arial Black"),
                        marker=dict(
                            symbol="triangle-up",
                            size=13,
                            color=COLOR_BUY_MARKER,
                            line=dict(color="#ffffff", width=1),
                        ),
                        customdata=buys[["shares", "gross_amount", "signal_date", "reason"]].to_numpy(),
                        hovertemplate=(
                            "<b>买入成交 (B)</b><br>"
                            "成交日: %{x|%Y-%m-%d}<br>"
                            "信号日: %{customdata[2]}<br>"
                            "含滑点成交价: %{y:.2f}<br>"
                            "成交股数: %{customdata[0]:,} 股<br>"
                            "成交金额: ¥%{customdata[1]:,.2f}<br>"
                            "原因: %{customdata[3]}<extra></extra>"
                        ),
                    ),
                    row=1,
                    col=1,
                )

            sells = sym_trades[sym_trades["side"] == "SELL"]
            if not sells.empty:
                sell_colors = [
                    COLOR_RISK_SELL if src == "risk" else COLOR_SELL_MARKER
                    for src in sells["source"]
                ]
                fig.add_trace(
                    go.Scatter(
                        x=sells["trade_date_ts"],
                        y=sells["exec_price"],
                        name="卖出成交 (S)",
                        mode="markers+text",
                        text=["S"] * len(sells),
                        textposition="top center",
                        textfont=dict(color=COLOR_SELL_MARKER, size=12, family="Arial Black"),
                        marker=dict(
                            symbol="triangle-down",
                            size=13,
                            color=sell_colors,
                            line=dict(color="#ffffff", width=1),
                        ),
                        customdata=sells[
                            ["shares", "realized_pnl", "realized_return_pct", "signal_date", "reason"]
                        ].to_numpy(),
                        hovertemplate=(
                            "<b>卖出成交 (S)</b><br>"
                            "成交日: %{x|%Y-%m-%d}<br>"
                            "信号日: %{customdata[3]}<br>"
                            "含滑点成交价: %{y:.2f}<br>"
                            "卖出股数: %{customdata[0]:,} 股<br>"
                            "平仓盈亏: ¥%{customdata[1]:+,.2f} (%{customdata[2]:+.2f}%)<br>"
                            "原因: %{customdata[4]}<extra></extra>"
                        ),
                    ),
                    row=1,
                    col=1,
                )

    # 5. 成交量柱状图与均量线
    vol_colors = [
        COLOR_UP if c >= o else COLOR_DOWN
        for o, c in zip(df["open"], df["close"])
    ]
    fig.add_trace(
        go.Bar(
            x=df["date"],
            y=df["volume"],
            name="成交量",
            marker_color=vol_colors,
            opacity=0.72,
            hovertemplate="成交量: %{y:,.0f} 股<extra></extra>",
        ),
        row=2,
        col=1,
    )
    if "vol_ma" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df["date"],
                y=df["vol_ma"],
                name=f"VOL_MA{volume_window}",
                mode="lines",
                line=dict(color="#0f172a", width=1.4),
                hovertemplate=f"均量({volume_window}日): %{{y:,.0f}} 股<extra></extra>",
            ),
            row=2,
            col=1,
        )

    rangebreaks = _compute_missing_date_breaks(df["date"])

    fig.update_layout(
        height=660,
        template="plotly_white",
        hovermode="x unified",
        xaxis_rangeslider_visible=False,
        margin=dict(l=55, r=25, t=60, b=35),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.03,
            xanchor="left",
            x=0.0,
            bgcolor="rgba(255,255,255,0.85)",
        ),
    )

    fig.update_xaxes(rangebreaks=rangebreaks, showgrid=True, gridcolor="#eef2f6")
    fig.update_yaxes(title_text="价格 (元)", row=1, col=1, gridcolor="#eef2f6")
    fig.update_yaxes(title_text="成交量 (股)", row=2, col=1, gridcolor="#eef2f6")
    fig.update_xaxes(title_text="交易日期", row=2, col=1)
    return fig


def build_risk_summary_figure(
    alerts_df: pd.DataFrame,
    rejected_df: pd.DataFrame,
) -> Optional[go.Figure]:
    """构建风控告警与规则拦截事件分布柱状图。"""
    counts: Dict[str, int] = {}

    if alerts_df is not None and not alerts_df.empty:
        for rule, cnt in alerts_df["rule"].value_counts().items():
            label = f"风控·{ALERT_RULE_CN.get(str(rule), str(rule))}"
            counts[label] = counts.get(label, 0) + int(cnt)

    if rejected_df is not None and not rejected_df.empty:
        for reason, cnt in rejected_df["reason"].value_counts().items():
            label = f"拦截·{REJECT_REASON_CN.get(str(reason), str(reason))}"
            counts[label] = counts.get(label, 0) + int(cnt)

    if not counts:
        return None

    labels = list(counts.keys())
    values = list(counts.values())
    colors = ["#ef4444" if lbl.startswith("风控·") else "#f59e0b" for lbl in labels]

    fig = go.Figure(
        go.Bar(
            x=labels,
            y=values,
            marker_color=colors,
            text=values,
            textposition="outside",
            hovertemplate="%{x}: %{y} 次<extra></extra>",
        )
    )
    fig.update_layout(
        title="风控触发与交易规则拦截次数分布",
        height=300,
        template="plotly_white",
        margin=dict(l=40, r=20, t=48, b=40),
        yaxis_title="触发次数",
    )
    return fig
