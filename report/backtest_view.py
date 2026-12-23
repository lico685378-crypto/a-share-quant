"""历史回测辅助视图（从主页面降级至第 4 个辅助标签页，完全复用底层引擎与图表）。"""

from __future__ import annotations

import copy
import datetime as dt
import math
from pathlib import Path
from typing import Any, Dict, Tuple

import pandas as pd
import streamlit as st

from backtest.engine import AShareBacktestEngine
from backtest.models import BacktestResult
from backtest.rules import get_board_type
from config.loader import SymbolSpec, SystemConfig, load_config
from data.manager import DataManager
from report.charts import (
    ALERT_RULE_CN,
    REJECT_REASON_CN,
    build_equity_and_drawdown_figure,
    build_stock_kline_figure,
)
from report.metrics import compute_performance_metrics
from strategy import create_strategy

BOARD_CN = {
    "MAIN": "主板 ±10%",
    "CHINEXT": "创业板 ±20%",
    "STAR": "科创板 ±20%",
    "ST": "ST ±5%",
    "BSE": "北交所 ±30%",
}


@st.cache_resource(show_spinner=False)
def _load_bt_default_config(project_root: str) -> SystemConfig:
    return load_config(Path(project_root) / "config" / "settings.yaml")


@st.cache_data(show_spinner=False, ttl=1800)
def _run_aux_backtest(
    project_root: str,
    params: Dict[str, Any],
) -> Tuple[BacktestResult, Dict[str, Any], str]:
    base_cfg = _load_bt_default_config(project_root)
    cfg = copy.deepcopy(base_cfg)
    cfg.symbols = [SymbolSpec(**s) for s in params["symbols"]]
    cfg.data.source = params["data_source"]
    cfg.data.start_date = params["start_date"]
    cfg.data.end_date = params["end_date"]
    cfg.backtest.start_date = params["start_date"]
    cfg.backtest.end_date = params["end_date"]
    cfg.backtest.initial_cash = float(params["initial_cash"])
    cfg.strategy.params = {
        "fast_window": int(params["fast_window"]),
        "slow_window": int(params["slow_window"]),
        "enable_volume_filter": bool(params["enable_volume_filter"]),
        "volume_window": int(params["volume_window"]),
        "volume_ratio": float(params["volume_ratio"]),
    }
    cfg.risk.stop_loss_pct = float(params["stop_loss_pct"])
    cfg.risk.trailing_stop_pct = float(params["trailing_stop_pct"])

    dm = DataManager(cfg)
    src, stock_data, bench_df = dm.load_market_data(
        source_override=cfg.data.source,
        start_date=cfg.backtest.start_date,
        end_date=cfg.backtest.end_date,
        auto_update=True,
    )
    strat = create_strategy(cfg.strategy.name, cfg.strategy.params)
    engine = AShareBacktestEngine(config=cfg, strategy=strat, console_alerts=False)
    res = engine.run(stock_data=stock_data, benchmark_df=bench_df, data_source_used=src)
    metrics = compute_performance_metrics(
        res,
        risk_free_rate=cfg.report.risk_free_rate,
        trading_days_per_year=cfg.report.trading_days_per_year,
    )
    return res, metrics, dm.last_notice


def render_auxiliary_backtest_tab(project_root: Path) -> None:
    """在第 4 个次要标签页中渲染原有的 A股事件驱动历史回测功能（按需点击触发，不阻塞首页启动）。"""
    st.markdown("### 📊 历史回测验证（辅助工具）")
    st.caption(
        "保留完整的 A股事件驱动历史回测引擎（严格 T+1、涨跌停、前复权、停牌、整手与税费滑点），"
        "用于对双均线 + 量能策略做历史样本验证。"
    )

    cfg = _load_bt_default_config(str(project_root))
    pool_map = {s.code: s for s in cfg.symbols}
    pool_codes = [s.code for s in cfg.symbols]

    with st.expander("⚙️ 展开调整历史回测参数", expanded=True):
        c1, c2, c3, c4 = st.columns([2.2, 1.2, 1.2, 1.2])
        sel_codes = c1.multiselect(
            "回测标的",
            options=pool_codes,
            default=pool_codes,
            format_func=lambda c: f"{c} {pool_map[c].name}",
            key="aux_bt_symbols",
        )
        src_mode = c2.selectbox(
            "回测数据源",
            options=["auto", "mock", "akshare"],
            index=0,
            format_func=lambda k: {"auto": "自动（优先缓存）", "mock": "模拟数据", "akshare": "AkShare"}[k],
            key="aux_bt_src",
        )
        start_d = c3.date_input("开始日期", value=dt.date.fromisoformat(cfg.backtest.start_date), key="aux_bt_start")
        end_d = c4.date_input("结束日期", value=dt.date.fromisoformat(cfg.backtest.end_date), key="aux_bt_end")

        c5, c6, c7, c8, c9 = st.columns(5)
        fast_w = c5.number_input("快线周期", 2, 120, int(cfg.strategy.params.get("fast_window", 10)), key="aux_bt_fast")
        slow_w = c6.number_input("慢线周期", 5, 250, int(cfg.strategy.params.get("slow_window", 30)), key="aux_bt_slow")
        vol_on = c7.toggle("量能过滤", value=True, key="aux_bt_vol_on")
        sl_pct = c8.number_input("止损 (%)", 0.0, 50.0, round(cfg.risk.stop_loss_pct * 100.0, 1), step=1.0, key="aux_bt_sl")
        tp_pct = c9.number_input("移动止盈 (%)", 0.0, 50.0, round(cfg.risk.trailing_stop_pct * 100.0, 1), step=1.0, key="aux_bt_tp")

        run_bt = st.button("▶️ 运行历史回测", type="primary", key="aux_bt_run_btn")

    if run_bt:
        if not sel_codes:
            st.warning("请至少选择 1 只回测标的。")
            return
        if fast_w >= slow_w:
            st.warning("快线周期必须小于慢线周期。")
            return
        if start_d >= end_d:
            st.warning("开始日期必须早于结束日期。")
            return
        st.session_state["aux_bt_params"] = {
            "symbols": [{"code": c, "name": pool_map[c].name, "is_st": pool_map[c].is_st} for c in sel_codes],
            "data_source": src_mode,
            "start_date": start_d.strftime("%Y-%m-%d"),
            "end_date": end_d.strftime("%Y-%m-%d"),
            "initial_cash": float(cfg.backtest.initial_cash),
            "fast_window": int(fast_w),
            "slow_window": int(slow_w),
            "enable_volume_filter": bool(vol_on),
            "volume_window": int(cfg.strategy.params.get("volume_window", 20)),
            "volume_ratio": float(cfg.strategy.params.get("volume_ratio", 1.1)),
            "stop_loss_pct": float(sl_pct) / 100.0,
            "trailing_stop_pct": float(tp_pct) / 100.0,
        }

    if "aux_bt_params" not in st.session_state:
        st.info("点击上方「▶️ 运行历史回测」按钮即可按所选参数运行 A股事件驱动历史回测（默认不占用首屏加载时间）。")
        return

    bt_params = st.session_state["aux_bt_params"]
    with st.spinner("正在执行历史回测..."):
        try:
            res, metrics, notice = _run_aux_backtest(str(project_root), bt_params)
        except Exception as exc:
            st.error(f"历史回测执行失败：{exc}")
            return

    if notice:
        st.warning(notice)

    pl = metrics["profit_loss_ratio"]
    pl_str = "∞" if (isinstance(pl, float) and math.isinf(pl)) else f"{pl:.2f}"
    k1, k2, k3, k4, k5, k6 = st.columns(6)
    k1.metric("总收益率", f"{metrics['total_return']*100:+.2f}%")
    k2.metric("基准收益(沪深300)", f"{metrics['benchmark_total_return']*100:+.2f}%")
    k3.metric("超额收益", f"{metrics['excess_total_return']*100:+.2f}%")
    k4.metric("最大回撤", f"-{metrics['max_drawdown']*100:.2f}%")
    k5.metric("胜率 / 盈亏比", f"{metrics['win_rate']*100:.1f}% / {pl_str}")
    k6.metric("成交笔数", f"{metrics['total_executions']} 笔")

    eq_fig = build_equity_and_drawdown_figure(res, benchmark_label="沪深300 (000300)")
    st.plotly_chart(eq_fig, width="stretch")

    sym_list = [s["code"] for s in bt_params["symbols"] if s["code"] in res.prepared_data]
    if sym_list:
        sel_k = st.selectbox(
            "查看回测个股 K 线与买卖点",
            options=sym_list,
            format_func=lambda c: f"{c} {pool_map[c].name} ({BOARD_CN[get_board_type(c, pool_map[c].is_st)]})",
            key="aux_bt_kline_sym",
        )
        k_fig = build_stock_kline_figure(
            symbol=sel_k,
            symbol_name=pool_map[sel_k].name,
            df_bars=res.prepared_data[sel_k],
            trades_df=res.trades_df(),
            signals_df=res.signals_df(),
            start_date=bt_params["start_date"],
            end_date=bt_params["end_date"],
            fast_window=bt_params["fast_window"],
            slow_window=bt_params["slow_window"],
            volume_window=bt_params["volume_window"],
        )
        st.plotly_chart(k_fig, width="stretch")

    with st.expander("查看回测成交明细与风控拦截记录", expanded=False):
        st.dataframe(res.trades_df(), width="stretch", hide_index=True, height=260)
        alerts_df = res.risk_alerts_df()
        rej_df = res.rejected_orders_df()
        if not alerts_df.empty:
            alerts_df["rule"] = alerts_df["rule"].map(lambda r: ALERT_RULE_CN.get(str(r), str(r)))
            st.dataframe(alerts_df, width="stretch", hide_index=True, height=180)
        if not rej_df.empty:
            rej_df["reason"] = rej_df["reason"].map(lambda r: REJECT_REASON_CN.get(str(r), str(r)))
            st.dataframe(rej_df, width="stretch", hide_index=True, height=160)
