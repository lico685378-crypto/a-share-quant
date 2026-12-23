"""自选股近期走势与提醒参考价（目标价/止损价）Plotly 交互图表模块。"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Optional

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from monitor.models import SignalRule
from report.charts import COLOR_DOWN, COLOR_UP, _compute_missing_date_breaks

BEIJING_TZ = timezone(timedelta(hours=8))


def build_recent_bars_fallback(
    code: str,
    spot_price: float,
    spot_open: float = 0.0,
    spot_high: float = 0.0,
    spot_low: float = 0.0,
    spot_pct: float = 0.0,
    days: int = 60,
) -> pd.DataFrame:
    """当本地 SQLite 尚无某新加自选股的历史日线时，围绕最新行情价生成近期走势占位序列。"""
    end_dt = datetime.now(BEIJING_TZ).date()
    dates = pd.bdate_range(end=end_dt, periods=days)
    seed = int(hashlib.md5(f"trend:{code}".encode("utf-8")).hexdigest()[:8], 16)
    rng = np.random.default_rng(seed)

    # 从最后一日反推前 days-1 日价格，使末日严格锚定当前最新价
    rets = rng.normal(0.0005, 0.018, size=days - 1)
    closes = np.empty(days, dtype=float)
    closes[-1] = spot_price if spot_price > 0 else 10.0
    for i in range(days - 2, -1, -1):
        closes[i] = max(0.5, closes[i + 1] / (1.0 + rets[i]))

    opens = np.empty(days, dtype=float)
    highs = np.empty(days, dtype=float)
    lows = np.empty(days, dtype=float)
    vols = np.empty(days, dtype=float)

    for i in range(days):
        c = closes[i]
        prev = closes[i - 1] if i > 0 else c
        if i == days - 1 and spot_open > 0:
            o = spot_open
            h = max(spot_high, o, c) if spot_high > 0 else max(o, c) * 1.01
            l = min(spot_low, o, c) if spot_low > 0 else min(o, c) * 0.99
        else:
            o = prev * (1.0 + float(rng.normal(0.0, 0.006)))
            h = max(o, c) * (1.0 + abs(float(rng.normal(0.009, 0.006))))
            l = max(0.01, min(o, c) * (1.0 - abs(float(rng.normal(0.009, 0.006)))))
        opens[i], highs[i], lows[i] = round(o, 2), round(h, 2), round(l, 2)
        closes[i] = round(c, 2)
        vols[i] = float(max(5000.0, 1.2e5 * (1.0 + 12.0 * abs(c / max(prev, 0.01) - 1.0)) * np.exp(rng.normal(0, 0.3))))

    return pd.DataFrame(
        {
            "date": dates,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": vols,
        }
    )


def build_watchlist_trend_figure(
    code: str,
    name: str,
    bars_df: pd.DataFrame,
    rules: SignalRule,
    current_price: Optional[float] = None,
    is_simulated_history: bool = False,
) -> go.Figure:
    """绘制自选股近期日 K 线 + MA5/MA20 + 成交量，并标出目标价与止损价参考线。"""
    df = bars_df.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").tail(90).reset_index(drop=True)

    # 若实时最新价存在，将最新价同步至最后一个交易日收盘以便与参考线直观对比
    if current_price and current_price > 0 and not df.empty:
        last_idx = len(df) - 1
        df.loc[last_idx, "close"] = float(current_price)
        df.loc[last_idx, "high"] = max(float(df.loc[last_idx, "high"]), float(current_price))
        df.loc[last_idx, "low"] = min(float(df.loc[last_idx, "low"]), float(current_price))

    df["ma5"] = df["close"].rolling(5, min_periods=1).mean()
    df["ma20"] = df["close"].rolling(20, min_periods=1).mean()

    suffix = "（参考模拟近期走势）" if is_simulated_history else "（前复权日线 + 最新价）"
    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.06,
        row_heights=[0.74, 0.26],
        subplot_titles=(f"{code} {name} 近期走势与提醒价位 {suffix}", "成交量"),
    )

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

    fig.add_trace(
        go.Scatter(
            x=df["date"],
            y=df["ma5"],
            name="MA5",
            mode="lines",
            line=dict(color="#f59e0b", width=1.4),
        ),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=df["date"],
            y=df["ma20"],
            name="MA20",
            mode="lines",
            line=dict(color="#7c3aed", width=1.5),
        ),
        row=1,
        col=1,
    )

    # 叠加用户设定的提醒参考价位线
    ref_lines = [
        (rules.buy_breakout_price, "突破买入价", "#dc2626", "dash"),
        (rules.buy_dip_price, "低吸买入价", "#ea580c", "dot"),
        (rules.sell_take_profit_price, "止盈目标价", "#2563eb", "dash"),
        (rules.sell_stop_loss_price, "止损风控价", "#16a34a", "dashdot"),
    ]
    for price_val, label, color, dash in ref_lines:
        if price_val is not None and price_val > 0:
            fig.add_hline(
                y=price_val,
                line_dash=dash,
                line_color=color,
                line_width=1.6,
                annotation_text=f"{label}: ¥{price_val:.2f}",
                annotation_position="top right",
                annotation_font_color=color,
                row=1,
                col=1,
            )

    vol_colors = [COLOR_UP if c >= o else COLOR_DOWN for o, c in zip(df["open"], df["close"])]
    fig.add_trace(
        go.Bar(
            x=df["date"],
            y=df["volume"],
            name="成交量",
            marker_color=vol_colors,
            opacity=0.72,
        ),
        row=2,
        col=1,
    )

    fig.update_layout(
        height=520,
        template="plotly_white",
        hovermode="x unified",
        xaxis_rangeslider_visible=False,
        margin=dict(l=52, r=28, t=54, b=30),
        legend=dict(orientation="h", yanchor="bottom", y=1.03, xanchor="left", x=0.0),
    )
    fig.update_xaxes(rangebreaks=_compute_missing_date_breaks(df["date"]), showgrid=True, gridcolor="#eef2f6")
    fig.update_yaxes(title_text="价格 (元)", row=1, col=1, gridcolor="#eef2f6")
    fig.update_yaxes(title_text="成交量", row=2, col=1, gridcolor="#eef2f6")
    return fig
