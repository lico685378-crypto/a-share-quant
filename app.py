#!/usr/bin/env python3
"""A股选股、盘中盯盘与买卖信号提醒系统 — Streamlit + Plotly 中文交互式 Web 应用。

启动命令：
    streamlit run app.py
"""

from __future__ import annotations

import hmac
import sys
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd
import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from data.storage import SQLiteMarketStore
from monitor.charts import build_recent_bars_fallback, build_watchlist_trend_figure
from monitor.engine import SignalMonitorEngine
from monitor.models import AlertEvent, SignalRule, WatchlistItem
from monitor.store import WatchlistStore
from report.backtest_view import render_auxiliary_backtest_tab
from screener.filters import (
    ALL_BOARDS,
    SORT_FIELD_LABELS,
    ScreenerCriteria,
    apply_screener_filters,
)
from screener.snapshot import MarketSnapshotManager, SnapshotResult

STORAGE_DIR = PROJECT_ROOT / "storage"
WATCHLIST_PATH = STORAGE_DIR / "watchlist.json"
ALERTS_PATH = STORAGE_DIR / "signal_alerts.json"
MARKET_DB_PATH = STORAGE_DIR / "market_data.db"

REFRESH_INTERVAL_OPTIONS: Dict[str, int] = {
    "1 分钟": 60,
    "2 分钟": 120,
    "3 分钟": 180,
    "5 分钟": 300,
}


def _inject_custom_css() -> None:
    st.markdown(
        """
        <style>
        .block-container {
            padding-top: 1.25rem;
            padding-bottom: 2.2rem;
            max-width: 1460px;
        }
        .hero-header {
            background: linear-gradient(135deg, #0f172a 0%, #1e3a8a 58%, #1d4ed8 100%);
            color: #ffffff;
            padding: 1.15rem 1.5rem;
            border-radius: 14px;
            margin-bottom: 1rem;
            box-shadow: 0 6px 18px rgba(15, 23, 42, 0.12);
        }
        .hero-title {
            font-size: 1.5rem;
            font-weight: 700;
            margin: 0 0 0.35rem 0;
        }
        .hero-sub {
            font-size: 0.9rem;
            color: #dbeafe;
            margin: 0;
        }
        .status-row {
            margin-top: 0.65rem;
            display: flex;
            flex-wrap: wrap;
            gap: 0.5rem;
            align-items: center;
        }
        .badge {
            display: inline-block;
            padding: 0.2rem 0.65rem;
            border-radius: 999px;
            font-size: 0.8rem;
            font-weight: 600;
        }
        .badge-live { background: #16a34a; color: #ffffff; }
        .badge-cache { background: #d97706; color: #ffffff; }
        .badge-mock { background: #0284c7; color: #ffffff; }
        .badge-meta {
            background: rgba(255,255,255,0.16);
            color: #f8fafc;
            border: 1px solid rgba(255,255,255,0.25);
        }
        .signal-banner-buy {
            background: #fef2f2;
            border-left: 5px solid #dc2626;
            color: #991b1b;
            padding: 0.75rem 1rem;
            border-radius: 8px;
            margin-bottom: 0.75rem;
            font-size: 0.92rem;
        }
        .signal-banner-sell {
            background: #f0fdf4;
            border-left: 5px solid #16a34a;
            color: #166534;
            padding: 0.75rem 1rem;
            border-radius: 8px;
            margin-bottom: 0.75rem;
            font-size: 0.92rem;
        }
        .alert-card-buy {
            border-left: 4px solid #dc2626;
            background: #fff5f5;
            border-radius: 8px;
            padding: 0.65rem 0.9rem;
            margin-bottom: 0.5rem;
            font-size: 0.88rem;
        }
        .alert-card-sell {
            border-left: 4px solid #16a34a;
            background: #f0fdf4;
            border-radius: 8px;
            padding: 0.65rem 0.9rem;
            margin-bottom: 0.5rem;
            font-size: 0.88rem;
        }
        div[data-testid="stMetric"] {
            background: #ffffff;
            border: 1px solid #e2e8f0;
            border-radius: 12px;
            padding: 0.7rem 0.9rem;
            box-shadow: 0 2px 6px rgba(15, 23, 42, 0.04);
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _get_configured_password() -> Optional[str]:
    """安全读取 Streamlit Secrets 中的可选 APP_PASSWORD（无 secrets.toml 时不报错）。"""
    try:
        raw = st.secrets.get("APP_PASSWORD", "")
    except Exception:
        return None
    pwd = str(raw).strip() if raw is not None else ""
    return pwd or None


def _require_optional_password() -> bool:
    """若配置了 APP_PASSWORD 则显示中文密码校验页；返回当前是否开启了密码保护。"""
    expected = _get_configured_password()
    if not expected:
        return False
    if st.session_state.get("authenticated", False):
        return True

    _, center, _ = st.columns([1.2, 1.8, 1.2])
    with center:
        st.markdown(
            """
            <div class="hero-header" style="margin-top: 2.5rem;">
                <div class="hero-title">🔐 访问验证</div>
                <p class="hero-sub">A股选股与盘中盯盘提醒系统已开启密码保护，请输入访问密码。</p>
            </div>
            """,
            unsafe_allow_html=True,
        )
        with st.form("login_form"):
            entered = st.text_input("访问密码", type="password", placeholder="请输入 APP_PASSWORD")
            submitted = st.form_submit_button("进入系统", type="primary", width="stretch")
        if submitted:
            if hmac.compare_digest(entered, expected):
                st.session_state["authenticated"] = True
                st.rerun()
            else:
                st.error("密码不正确，请检查后重试。")
        st.caption("提示：在 Streamlit Cloud 的 App settings -> Secrets 移除 APP_PASSWORD 即可恢复免密访问。")
    st.stop()


@st.cache_resource(show_spinner=False)
def _get_managers() -> tuple[MarketSnapshotManager, WatchlistStore, SignalMonitorEngine]:
    return (
        MarketSnapshotManager(STORAGE_DIR),
        WatchlistStore(WATCHLIST_PATH, ALERTS_PATH, seed_defaults=True),
        SignalMonitorEngine(),
    )


@st.cache_data(show_spinner=False, ttl=300)
def _load_full_market_snapshot(mode: str, refresh_nonce: int, force_live: bool) -> SnapshotResult:
    """缓存全市场行情快照，避免每次滑块交互重复请求网络。"""
    snap_mgr, _, _ = _get_managers()
    if force_live and mode != "mock":
        return snap_mgr.get_market_snapshot(mode="live", prefer_cache_first=False, tick_salt=refresh_nonce)
    return snap_mgr.get_market_snapshot(mode=mode, prefer_cache_first=True, tick_salt=refresh_nonce)


def _load_stock_history_for_chart(code: str, quote: Optional[dict]) -> tuple[pd.DataFrame, bool]:
    """优先从本地 SQLite 历史日线缓存读取标的近期 K 线，缺失时围绕实时价生成参考走势。"""
    if MARKET_DB_PATH.exists():
        store = SQLiteMarketStore(MARKET_DB_PATH)
        for src in ("akshare", "mock"):
            df = store.load_bars(code, asset_type="stock", adjust="qfq", source=src)
            if not df.empty and len(df) >= 15:
                return df.tail(90).reset_index(drop=True), (src == "mock")

    spot_p = float(quote.get("price", 0.0) or 0.0) if quote else 10.0
    spot_o = float(quote.get("open", 0.0) or 0.0) if quote else 0.0
    spot_h = float(quote.get("high", 0.0) or 0.0) if quote else 0.0
    spot_l = float(quote.get("low", 0.0) or 0.0) if quote else 0.0
    spot_pct = float(quote.get("pct_chg", 0.0) or 0.0) if quote else 0.0
    return build_recent_bars_fallback(code, spot_p, spot_o, spot_h, spot_l, spot_pct, days=60), True


def _status_badge_html(status: str) -> str:
    if status == "实时":
        return '<span class="badge badge-live">🟢 实时行情</span>'
    if status == "缓存":
        return '<span class="badge badge-cache">🟡 本地缓存</span>'
    return '<span class="badge badge-mock">🔵 模拟行情</span>'


def _render_alert_cards(alerts: List[AlertEvent], max_items: int = 30) -> None:
    if not alerts:
        st.info("当前暂无触发记录。您可以点击「🔄 立即刷新」或在下方调整任意自选股的提醒价位以测试触发效果。")
        return

    for ev in alerts[:max_items]:
        is_buy = ev.signal_type == "BUY"
        card_cls = "alert-card-buy" if is_buy else "alert-card-sell"
        tag = "🔴 买入信号" if is_buy else "🟢 卖出/风控信号"
        unread_tag = " 【未读】" if not ev.read else ""
        st.markdown(
            f"""
            <div class="{card_cls}">
                <strong>{tag}{unread_tag}</strong> &nbsp;
                <code>{ev.code}</code> <strong>{ev.name}</strong> &nbsp;|&nbsp;
                触发价 <strong>¥{ev.trigger_price:.2f}</strong>（{ev.pct_chg:+.2f}% · 量比 {ev.volume_ratio:.2f}）
                <span style="float:right; color:#64748b; font-size:0.8rem;">{ev.triggered_at}</span><br/>
                <span style="color:#334155;">触发条件：{ev.reason}</span>
            </div>
            """,
            unsafe_allow_html=True,
        )


def _render_rule_editor(
    selected_item: WatchlistItem,
    current_quote: Optional[dict],
    wl_store: WatchlistStore,
) -> None:
    """渲染单只自选股的买卖提醒规则配置面板并持久化至 storage/watchlist.json。"""
    rules = selected_item.rules
    cur_price = float(current_quote.get("price", 0.0) or 0.0) if current_quote else 0.0
    st.markdown(
        f"#### ⚙️ `{selected_item.code} {selected_item.name}` 买卖信号规则设置"
        + (f"（当前价 ¥{cur_price:.2f}）" if cur_price > 0 else "")
    )

    with st.form(f"rule_form_{selected_item.code}"):
        enabled = st.toggle("启用该标的盘中监控提醒", value=rules.enabled)

        col_buy, col_sell = st.columns(2)
        with col_buy:
            st.markdown("**🔴 买入信号条件（填 0 表示不启用该项）**")
            b_break = st.number_input(
                "向上突破买入价（元）",
                min_value=0.0,
                value=float(rules.buy_breakout_price or 0.0),
                step=0.1,
                format="%.2f",
            )
            b_dip = st.number_input(
                "向下跌破低吸价（元）",
                min_value=0.0,
                value=float(rules.buy_dip_price or 0.0),
                step=0.1,
                format="%.2f",
            )
            b_pct = st.number_input(
                "日内涨幅 ≥ X%（%）",
                min_value=0.0,
                max_value=30.0,
                value=float(rules.buy_min_pct_chg or 0.0),
                step=0.5,
                format="%.1f",
            )
            b_vr = st.number_input(
                "实时量比 ≥ X",
                min_value=0.0,
                max_value=20.0,
                value=float(rules.buy_min_volume_ratio or 0.0),
                step=0.2,
                format="%.2f",
            )
            b_surge = st.checkbox("启用「放量拉升」组合信号", value=rules.buy_surge_enabled)
            sc1, sc2 = st.columns(2)
            b_surge_pct = sc1.number_input(
                "拉升涨幅 ≥ (%)", 0.5, 20.0, float(rules.buy_surge_pct), step=0.5, format="%.1f"
            )
            b_surge_vr = sc2.number_input(
                "拉升量比 ≥", 1.0, 10.0, float(rules.buy_surge_vol_ratio), step=0.2, format="%.1f"
            )

        with col_sell:
            st.markdown("**🟢 卖出 / 风控信号条件（填 0 表示不启用该项）**")
            s_tp = st.number_input(
                "达到止盈目标价（元）",
                min_value=0.0,
                value=float(rules.sell_take_profit_price or 0.0),
                step=0.1,
                format="%.2f",
            )
            s_sl = st.number_input(
                "跌破止损风控价（元）",
                min_value=0.0,
                value=float(rules.sell_stop_loss_price or 0.0),
                step=0.1,
                format="%.2f",
            )
            s_drop = st.number_input(
                "日内跌幅 ≤ -X%（填正数，如 4.0）",
                min_value=0.0,
                max_value=30.0,
                value=float(rules.sell_max_drop_pct or 0.0),
                step=0.5,
                format="%.1f",
            )
            note = st.text_input("监控备注（可选）", value=rules.note, placeholder="如：突破前高试仓 / 跌破20日线止损")

        btn_c1, btn_c2 = st.columns([2, 1])
        save_clicked = btn_c1.form_submit_button("💾 保存规则并立即扫描", type="primary", width="stretch")
        del_clicked = btn_c2.form_submit_button("🗑️ 移除该自选股", width="stretch")

    if save_clicked:
        new_rule = SignalRule(
            enabled=enabled,
            buy_breakout_price=b_break if b_break > 0 else None,
            buy_dip_price=b_dip if b_dip > 0 else None,
            buy_min_pct_chg=b_pct if b_pct > 0 else None,
            buy_min_volume_ratio=b_vr if b_vr > 0 else None,
            buy_surge_enabled=b_surge,
            buy_surge_pct=b_surge_pct,
            buy_surge_vol_ratio=b_surge_vr,
            sell_take_profit_price=s_tp if s_tp > 0 else None,
            sell_stop_loss_price=s_sl if s_sl > 0 else None,
            sell_max_drop_pct=s_drop if s_drop > 0 else None,
            note=note.strip(),
        )
        wl_store.update_rules(selected_item.code, new_rule)
        st.success(f"已保存 {selected_item.code} {selected_item.name} 的买卖提醒规则至本地 watchlist.json。")
        st.rerun()

    if del_clicked:
        ok, msg = wl_store.remove_symbol(selected_item.code)
        if ok:
            st.warning(msg)
            st.rerun()


def _render_monitor_hub(
    data_mode: str,
    auto_refresh_enabled: bool,
    refresh_seconds: int,
    full_snapshot_df: pd.DataFrame,
) -> None:
    """盘中自选股盯盘与信号扫描中心（使用 st.fragment 支持局部定时自动刷新）。"""
    snap_mgr, wl_store, engine = _get_managers()

    run_every = refresh_seconds if auto_refresh_enabled else None

    @st.fragment(run_every=run_every)
    def _live_monitor_fragment() -> None:
        st.session_state["monitor_tick"] = st.session_state.get("monitor_tick", 0) + 1
        tick = st.session_state["monitor_tick"]

        watchlist = wl_store.load_watchlist()
        codes = [it.code for it in watchlist]

        # 顶部控制条
        ctrl1, ctrl2, ctrl3, ctrl4 = st.columns([2.4, 1.3, 1.4, 1.4])
        refresh_label = (
            f"⏱️ 自动刷新已开启（每 {refresh_seconds // 60} 分钟）"
            if auto_refresh_enabled
            else "⏸️ 自动刷新已暂停（手动模式）"
        )
        ctrl1.markdown(f"**{refresh_label}**")
        manual_refresh = ctrl2.button("🔄 立即刷新", type="primary", width="stretch", key="frag_refresh_btn")
        if manual_refresh:
            st.session_state["monitor_tick"] = tick + 1
            tick = st.session_state["monitor_tick"]

        mark_read_btn = ctrl3.button("✅ 信号全部已读", width="stretch", key="frag_mark_read")
        clear_alerts_btn = ctrl4.button("🗑️ 清空提醒记录", width="stretch", key="frag_clear_alerts")

        if mark_read_btn:
            wl_store.mark_all_read()
        if clear_alerts_btn:
            wl_store.clear_alerts()

        if not watchlist:
            st.warning("自选股列表为空，请在左侧栏或「自定义条件选股器」标签页中添加股票。")
            return

        # 快速拉取自选股实时报价（约 0.2s），超时自动回退本地缓存或模拟数据
        quote_res = snap_mgr.fetch_watchlist_quotes_fast(
            codes=codes,
            mode=data_mode,
            fallback_snapshot=full_snapshot_df,
            tick_salt=tick if data_mode == "mock" else 0,
        )
        st.session_state["latest_monitor_status"] = quote_res.status
        st.session_state["latest_monitor_time"] = quote_res.updated_at

        existing_alerts = wl_store.load_alerts()
        new_events, board_df = engine.scan_watchlist(
            watchlist=watchlist,
            snapshot_df=quote_res.df,
            existing_alerts=existing_alerts,
        )
        all_alerts = wl_store.append_alerts(new_events) if new_events else existing_alerts

        # 醒目展示当前盯盘数据状态与最新扫描时间
        st.markdown(
            f"{_status_badge_html(quote_res.status)} &nbsp; "
            f"**最近扫描时间（北京时间）**：`{quote_res.updated_at}` &nbsp;|&nbsp; "
            f"**数据源**：{quote_res.source_detail} &nbsp;|&nbsp; "
            f"**自选数**：{len(watchlist)} 只 &nbsp;|&nbsp; "
            f"**本次新触发信号**：{len(new_events)} 条",
            unsafe_allow_html=True,
        )
        if quote_res.notice:
            st.caption(f"ℹ️ {quote_res.notice}")

        # 顶部醒目最新信号横幅 + Toast 弹窗
        if new_events:
            for ev in new_events[:3]:
                icon = "🔴" if ev.signal_type == "BUY" else "🟢"
                st.toast(f"{icon} {ev.code} {ev.name} ¥{ev.trigger_price:.2f}：{ev.reason}")
            latest = new_events[0]
            b_cls = "signal-banner-buy" if latest.signal_type == "BUY" else "signal-banner-sell"
            b_tag = "🔴 最新买入信号" if latest.signal_type == "BUY" else "🟢 最新卖出/风控信号"
            st.markdown(
                f'<div class="{b_cls}"><strong>{b_tag}</strong>（{latest.triggered_at}）：'
                f'<strong>{latest.code} {latest.name}</strong> 最新价 ¥{latest.trigger_price:.2f} — {latest.reason}</div>',
                unsafe_allow_html=True,
            )
        elif all_alerts:
            unread_list = [a for a in all_alerts if not a.read]
            if unread_list:
                top_u = unread_list[0]
                b_cls = "signal-banner-buy" if top_u.signal_type == "BUY" else "signal-banner-sell"
                b_tag = "🔴 未读买入提醒" if top_u.signal_type == "BUY" else "🟢 未读卖出/风控提醒"
                st.markdown(
                    f'<div class="{b_cls}"><strong>{b_tag}</strong>（共 {len(unread_list)} 条未读）：'
                    f'<strong>{top_u.code} {top_u.name}</strong> ¥{top_u.trigger_price:.2f} — {top_u.reason}</div>',
                    unsafe_allow_html=True,
                )

        # 盯盘汇总指标卡
        m1, m2, m3, m4 = st.columns(4)
        up_cnt = int((board_df["pct_chg"] > 0).sum()) if not board_df.empty else 0
        dn_cnt = int((board_df["pct_chg"] < 0).sum()) if not board_df.empty else 0
        unread_cnt = sum(1 for a in all_alerts if not a.read)
        buy_sig_cnt = sum(1 for a in all_alerts if a.signal_type == "BUY")
        sell_sig_cnt = sum(1 for a in all_alerts if a.signal_type == "SELL")
        m1.metric("自选涨跌分布", f"{up_cnt} 涨 / {dn_cnt} 跌")
        m2.metric("当前监控中标的", f"{sum(1 for w in watchlist if w.rules.enabled)} / {len(watchlist)} 只")
        m3.metric("未读信号提醒", f"{unread_cnt} 条")
        m4.metric("累计买/卖信号", f"{buy_sig_cnt} 买 / {sell_sig_cnt} 卖")

        # 盯盘核心表格（支持点选行切换下方走势图）
        st.markdown("#### 📋 自选股实时盯盘看板（点击表格行或下方下拉框可展开走势与规则）")
        display_board = pd.DataFrame(
            {
                "代码": board_df["code"],
                "名称": board_df["name"],
                "监控状态": board_df["status"],
                "最新价": board_df["price"],
                "涨跌幅(%)": board_df["pct_chg"],
                "今开": board_df["open"],
                "最高": board_df["high"],
                "最低": board_df["low"],
                "成交额(亿)": board_df["amount"],
                "换手率(%)": board_df["turnover_rate"],
                "量比": board_df["volume_ratio"],
                "动态PE": board_df["pe_ttm"],
                "总市值(亿)": board_df["total_mv"],
                "距触发价差距": board_df["distance"],
            }
        )

        event_sel = st.dataframe(
            display_board,
            width="stretch",
            hide_index=True,
            on_select="rerun",
            selection_mode="single-row",
            key="monitor_board_table",
            column_config={
                "最新价": st.column_config.NumberColumn(format="¥%.2f"),
                "涨跌幅(%)": st.column_config.NumberColumn(format="%+.2f%%"),
                "今开": st.column_config.NumberColumn(format="%.2f"),
                "最高": st.column_config.NumberColumn(format="%.2f"),
                "最低": st.column_config.NumberColumn(format="%.2f"),
                "成交额(亿)": st.column_config.NumberColumn(format="%.2f"),
                "换手率(%)": st.column_config.NumberColumn(format="%.2f%%"),
                "量比": st.column_config.NumberColumn(format="%.2f"),
                "动态PE": st.column_config.NumberColumn(format="%.1f"),
                "总市值(亿)": st.column_config.NumberColumn(format="%.1f"),
            },
        )

        selected_rows = []
        try:
            selected_rows = list(event_sel.selection.rows)
        except Exception:
            selected_rows = []

        wl_map = {it.code: it for it in watchlist}
        default_code = codes[selected_rows[0]] if selected_rows and selected_rows[0] < len(codes) else codes[0]
        if st.session_state.get("selected_monitor_code") in wl_map and not selected_rows:
            default_code = st.session_state["selected_monitor_code"]

        sel_code = st.selectbox(
            "选择查看走势预览图与编辑规则的自选股",
            options=codes,
            index=codes.index(default_code),
            format_func=lambda c: f"{c} {wl_map[c].name}",
            key="monitor_detail_select",
        )
        st.session_state["selected_monitor_code"] = sel_code
        sel_item = wl_map[sel_code]

        quote_rows = quote_res.df[quote_res.df["code"] == sel_code] if not quote_res.df.empty else pd.DataFrame()
        cur_quote = quote_rows.iloc[0].to_dict() if not quote_rows.empty else None

        # 左右分栏：左侧交互走势图（含目标价/止损价参考线），右侧信号提醒列表
        col_chart, col_alerts = st.columns([1.45, 1.0])
        with col_chart:
            bars_df, is_sim_hist = _load_stock_history_for_chart(sel_code, cur_quote)
            cur_p = float(cur_quote["price"]) if cur_quote else None
            fig = build_watchlist_trend_figure(
                code=sel_item.code,
                name=cur_quote["name"] if cur_quote else sel_item.name,
                bars_df=bars_df,
                rules=sel_item.rules,
                current_price=cur_p,
                is_simulated_history=is_sim_hist,
            )
            st.plotly_chart(fig, width="stretch")

        with col_alerts:
            st.markdown("#### 🔔 实时买卖信号提醒列表")
            flt = st.radio(
                "筛选提醒",
                options=["全部", "仅未读", "买入信号", "卖出/风控"],
                horizontal=True,
                label_visibility="collapsed",
                key="frag_alert_filter",
            )
            shown_alerts = all_alerts
            if flt == "仅未读":
                shown_alerts = [a for a in shown_alerts if not a.read]
            elif flt == "买入信号":
                shown_alerts = [a for a in shown_alerts if a.signal_type == "BUY"]
            elif flt == "卖出/风控":
                shown_alerts = [a for a in shown_alerts if a.signal_type == "SELL"]
            _render_alert_cards(shown_alerts, max_items=15)

        # 折叠式个股规则编辑器
        with st.expander(f"⚙️ 配置 `{sel_item.code} {sel_item.name}` 的买卖信号提醒规则", expanded=False):
            _render_rule_editor(sel_item, cur_quote, wl_store)

    _live_monitor_fragment()


def _render_screener_tab(snapshot: SnapshotResult, wl_store: WatchlistStore) -> None:
    """渲染【自定义条件选股器】完整交互面板。"""
    st.markdown(
        f"{_status_badge_html(snapshot.status)} &nbsp; "
        f"**全市场股票数**：`{len(snapshot.df)}` 只 &nbsp;|&nbsp; "
        f"**快照更新时间（北京时间）**：`{snapshot.updated_at}` &nbsp;|&nbsp; "
        f"**来源**：{snapshot.source_detail}",
        unsafe_allow_html=True,
    )
    if snapshot.notice:
        st.caption(f"ℹ️ {snapshot.notice}")

    df_all = snapshot.df
    all_industries = sorted(df_all["industry"].dropna().unique().tolist()) if not df_all.empty else []

    with st.container(border=True):
        st.markdown("#### 🎯 选股筛选条件")
        r1c1, r1c2, r1c3, r1c4 = st.columns([2.0, 1.0, 1.8, 1.6])
        boards = r1c1.multiselect("所属板块", options=list(ALL_BOARDS), default=list(ALL_BOARDS), key="scr_boards")
        exclude_st = r1c2.toggle("剔除 ST 股", value=True, key="scr_no_st")
        industries = r1c3.multiselect("行业板块（留空表示全部）", options=all_industries, default=[], key="scr_ind")
        keyword = r1c4.text_input("代码 / 名称 / 行业搜索", value="", placeholder="如 300750 / 茅台 / 半导体", key="scr_kw")

        r2c1, r2c2, r2c3, r2c4 = st.columns([1.6, 1.2, 1.2, 1.4])
        pct_range = r2c1.slider("涨跌幅区间 (%)", -20.0, 20.0, (-10.0, 20.0), step=0.5, key="scr_pct")
        min_amount = r2c2.number_input("成交额下限 (亿元)", 0.0, 500.0, 0.0, step=1.0, format="%.1f", key="scr_amt")
        min_vol_wan = r2c3.number_input("成交量下限 (万手)", 0.0, 1000.0, 0.0, step=5.0, format="%.1f", key="scr_vol")
        min_vol_ratio = r2c4.number_input("量比下限", 0.0, 10.0, 0.0, step=0.2, format="%.2f", key="scr_vr")

        r3c1, r3c2, r3c3 = st.columns(3)
        turnover_range = r3c1.slider("换手率区间 (%)", 0.0, 60.0, (0.0, 60.0), step=0.5, key="scr_to")
        total_mv_range = r3c2.slider("总市值区间 (亿元)", 0.0, 25000.0, (0.0, 25000.0), step=50.0, key="scr_tmv")
        circ_mv_range = r3c3.slider("流通市值区间 (亿元)", 0.0, 25000.0, (0.0, 25000.0), step=50.0, key="scr_cmv")

        r4c1, r4c2, r4c3, r4c4, r4c5 = st.columns([1.6, 1.0, 1.4, 1.3, 0.9])
        pe_range = r4c1.slider("动态市盈率 PE 区间", -200.0, 300.0, (-200.0, 300.0), step=5.0, key="scr_pe")
        exclude_loss = r4c2.toggle("剔除亏损股 (PE≤0)", value=False, key="scr_no_loss")
        pb_range = r4c3.slider("市净率 PB 区间", 0.0, 50.0, (0.0, 50.0), step=0.5, key="scr_pb")
        sort_by = r4c4.selectbox(
            "排序字段",
            options=list(SORT_FIELD_LABELS.keys()),
            index=0,
            format_func=lambda k: SORT_FIELD_LABELS[k],
            key="scr_sort_by",
        )
        sort_dir = r4c5.selectbox("顺序", options=["降序", "升序"], index=0, key="scr_sort_dir")

    criteria = ScreenerCriteria(
        boards=boards,
        exclude_st=exclude_st,
        pct_chg_range=pct_range,
        min_amount_yi=float(min_amount),
        min_volume_wan_lots=float(min_vol_wan),
        turnover_range=(turnover_range[0], 100.0 if turnover_range[1] >= 60.0 else turnover_range[1]),
        min_volume_ratio=float(min_vol_ratio),
        total_mv_range=(total_mv_range[0], 30000.0 if total_mv_range[1] >= 25000.0 else total_mv_range[1]),
        circ_mv_range=(circ_mv_range[0], 30000.0 if circ_mv_range[1] >= 25000.0 else circ_mv_range[1]),
        pe_range=(pe_range[0], 500.0 if pe_range[1] >= 300.0 else pe_range[1]),
        exclude_loss_pe=exclude_loss,
        pb_range=(pb_range[0], 100.0 if pb_range[1] >= 50.0 else pb_range[1]),
        industries=industries,
        keyword=keyword,
        sort_by=sort_by,
        ascending=(sort_dir == "升序"),
    )

    filtered = apply_screener_filters(df_all, criteria)
    existing_wl_codes = {w.code for w in wl_store.load_watchlist()}

    top_bar1, top_bar2, top_bar3 = st.columns([2.6, 1.4, 1.2])
    top_bar1.markdown(f"#### 筛选结果：共匹配 **{len(filtered)}** 只标的（展示前 200 条）")

    show_df = filtered.head(200).copy()
    display_scr = pd.DataFrame(
        {
            "自选状态": show_df["code"].map(lambda c: "⭐ 已在自选" if c in existing_wl_codes else "未加入"),
            "代码": show_df["code"],
            "名称": show_df["name"],
            "板块": show_df["board"],
            "行业": show_df["industry"],
            "最新价": show_df["price"],
            "涨跌幅(%)": show_df["pct_chg"],
            "成交额(亿)": show_df["amount"],
            "成交量(万手)": (show_df["volume"] / 10000.0).round(2),
            "换手率(%)": show_df["turnover_rate"],
            "量比": show_df["volume_ratio"],
            "动态PE": show_df["pe_ttm"],
            "PB": show_df["pb"],
            "总市值(亿)": show_df["total_mv"],
            "流通市值(亿)": show_df["circ_mv"],
        }
    )

    csv_bytes = display_scr.to_csv(index=False).encode("utf-8-sig")
    top_bar3.download_button(
        "📥 导出筛选 CSV",
        data=csv_bytes,
        file_name=f"a_share_screener_{snapshot.updated_at[:10]}.csv",
        mime="text/csv",
        width="stretch",
    )

    if show_df.empty:
        st.info("没有符合当前筛选条件的标的，请适当放宽筛选区间。")
        return

    scr_sel = st.dataframe(
        display_scr,
        width="stretch",
        hide_index=True,
        height=430,
        on_select="rerun",
        selection_mode="multi-row",
        key="screener_result_table",
        column_config={
            "最新价": st.column_config.NumberColumn(format="¥%.2f"),
            "涨跌幅(%)": st.column_config.NumberColumn(format="%+.2f%%"),
            "成交额(亿)": st.column_config.NumberColumn(format="%.2f"),
            "成交量(万手)": st.column_config.NumberColumn(format="%.2f"),
            "换手率(%)": st.column_config.NumberColumn(format="%.2f%%"),
            "量比": st.column_config.NumberColumn(format="%.2f"),
            "动态PE": st.column_config.NumberColumn(format="%.1f"),
            "PB": st.column_config.NumberColumn(format="%.2f"),
            "总市值(亿)": st.column_config.NumberColumn(format="%.1f"),
            "流通市值(亿)": st.column_config.NumberColumn(format="%.1f"),
        },
    )

    # 支持表格勾选一键加入自选股，也提供快速多选下拉加入
    picked_indices = []
    try:
        picked_indices = list(scr_sel.selection.rows)
    except Exception:
        picked_indices = []

    add_c1, add_c2 = st.columns([2.5, 1.5])
    quick_options = show_df["code"].tolist()
    code_to_row = {r["code"]: r for r in show_df.to_dict("records")}
    default_picks = [show_df.iloc[idx]["code"] for idx in picked_indices if idx < len(show_df)]
    picked_codes = add_c1.multiselect(
        "快捷加入自选股（可直接勾选上方表格行，或在此选择）",
        options=quick_options,
        default=default_picks,
        format_func=lambda c: f"{c} {code_to_row[c]['name']}（¥{code_to_row[c]['price']:.2f}）",
        key="scr_add_wl_pick",
    )
    add_c2.markdown("<div style='height:1.7rem;'></div>", unsafe_allow_html=True)
    if add_c2.button("⭐ 一键加入自选股", type="primary", width="stretch", key="scr_add_wl_btn"):
        if not picked_codes:
            st.warning("请先在表格中勾选或选择至少 1 只股票。")
        else:
            added, skipped = [], []
            for code in picked_codes:
                row = code_to_row[code]
                ok, _ = wl_store.add_symbol(code=code, name=str(row["name"]), ref_price=float(row["price"]))
                (added if ok else skipped).append(f"{code} {row['name']}")
            if added:
                st.success(f"已成功加入自选股：{', '.join(added)}")
            if skipped:
                st.info(f"以下标的已在自选股中：{', '.join(skipped)}")
            st.rerun()


def _render_alert_center_tab(wl_store: WatchlistStore) -> None:
    """渲染【信号提醒中心与规则总览】独立全量面板。"""
    alerts = wl_store.load_alerts()
    watchlist = wl_store.load_watchlist()

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("历史提醒总数", f"{len(alerts)} 条")
    c2.metric("未读提醒", f"{sum(1 for a in alerts if not a.read)} 条")
    c3.metric("买入信号", f"{sum(1 for a in alerts if a.signal_type == 'BUY')} 条")
    c4.metric("卖出/风控信号", f"{sum(1 for a in alerts if a.signal_type == 'SELL')} 条")

    f1, f2, f3, f4 = st.columns([1.4, 1.4, 1.2, 1.2])
    sig_flt = f1.selectbox("信号类型", ["全部", "仅买入信号", "仅卖出/风控信号"], key="ac_sig_flt")
    read_flt = f2.selectbox("阅读状态", ["全部", "仅未读", "仅已读"], key="ac_read_flt")
    if f3.button("✅ 全部标记已读", width="stretch", key="ac_mark_read"):
        wl_store.mark_all_read()
        st.rerun()
    if f4.button("🗑️ 清空全部提醒", width="stretch", key="ac_clear_all"):
        wl_store.clear_alerts()
        st.rerun()

    filtered = alerts
    if sig_flt == "仅买入信号":
        filtered = [a for a in filtered if a.signal_type == "BUY"]
    elif sig_flt == "仅卖出/风控信号":
        filtered = [a for a in filtered if a.signal_type == "SELL"]
    if read_flt == "仅未读":
        filtered = [a for a in filtered if not a.read]
    elif read_flt == "仅已读":
        filtered = [a for a in filtered if a.read]

    if filtered:
        export_df = pd.DataFrame([a.to_dict() for a in filtered])
        st.download_button(
            "📥 导出提醒记录 CSV",
            data=export_df.to_csv(index=False).encode("utf-8-sig"),
            file_name="signal_alerts_history.csv",
            mime="text/csv",
        )
    _render_alert_cards(filtered, max_items=60)

    st.markdown("---")
    st.markdown("#### 📑 全部自选股监控规则一览")
    if watchlist:
        rule_rows = [
            {
                "代码": it.code,
                "名称": it.name,
                "监控开关": "启用" if it.rules.enabled else "暂停",
                "突破买价": it.rules.buy_breakout_price,
                "低吸买价": it.rules.buy_dip_price,
                "涨幅提醒(%)": it.rules.buy_min_pct_chg,
                "量比提醒": it.rules.buy_min_volume_ratio,
                "放量拉升": f"≥{it.rules.buy_surge_pct}% & 量比≥{it.rules.buy_surge_vol_ratio}"
                if it.rules.buy_surge_enabled
                else "关闭",
                "止盈价": it.rules.sell_take_profit_price,
                "止损价": it.rules.sell_stop_loss_price,
                "跌幅止损(%)": f"-{it.rules.sell_max_drop_pct}%" if it.rules.sell_max_drop_pct else None,
                "备注": it.rules.note,
            }
            for it in watchlist
        ]
        st.dataframe(pd.DataFrame(rule_rows), width="stretch", hide_index=True)


def main() -> None:
    st.set_page_config(
        page_title="A股选股、盘中盯盘与买卖信号提醒系统",
        page_icon="📡",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    _inject_custom_css()

    password_enabled = _require_optional_password()

    if "snapshot_refresh_nonce" not in st.session_state:
        st.session_state["snapshot_refresh_nonce"] = 0
    if "force_live_snapshot" not in st.session_state:
        st.session_state["force_live_snapshot"] = False

    snap_mgr, wl_store, _ = _get_managers()

    # --- 左侧全局控制栏 ---
    st.sidebar.markdown("## 📡 盯盘与行情控制")
    data_mode = st.sidebar.selectbox(
        "行情数据源模式",
        options=["auto", "mock"],
        index=0,
        format_func=lambda k: (
            "自动（实时/本地缓存，限流自动降级）" if k == "auto" else "内置模拟行情（离线演示盘中波动）"
        ),
    )

    auto_refresh = st.sidebar.toggle("开启盘中定时自动刷新", value=True, help="仅局部定时刷新盯盘看板，不卡死选股页面。")
    interval_label = st.sidebar.selectbox(
        "自动刷新频率",
        options=list(REFRESH_INTERVAL_OPTIONS.keys()),
        index=1,  # 默认 2 分钟
        disabled=not auto_refresh,
    )
    refresh_seconds = REFRESH_INTERVAL_OPTIONS[interval_label]

    if st.sidebar.button("🌐 刷新全市场行情快照", width="stretch"):
        st.session_state["snapshot_refresh_nonce"] += 1
        st.session_state["force_live_snapshot"] = (data_mode != "mock")
        _load_full_market_snapshot.clear()
        st.rerun()

    # 加载全市场快照（首次优先读取本地缓存实现秒开）
    with st.spinner("正在加载 A股全市场行情快照..."):
        snapshot = _load_full_market_snapshot(
            mode=data_mode,
            refresh_nonce=st.session_state["snapshot_refresh_nonce"],
            force_live=st.session_state["force_live_snapshot"],
        )
    st.session_state["force_live_snapshot"] = False

    # 左侧快捷添加 / 移除自选股
    st.sidebar.markdown("---")
    st.sidebar.markdown("### ⭐ 快速管理自选股")
    with st.sidebar.form("sidebar_add_wl", clear_on_submit=True):
        new_code = st.text_input("输入 6 位 A股代码", placeholder="如 600036 / 300059")
        add_submit = st.form_submit_button("➕ 加入自选股", width="stretch")
    if add_submit and new_code.strip():
        clean = new_code.strip().zfill(6)
        match = snapshot.df[snapshot.df["code"] == clean] if not snapshot.df.empty else pd.DataFrame()
        name = str(match.iloc[0]["name"]) if not match.empty else clean
        ref_p = float(match.iloc[0]["price"]) if not match.empty else None
        ok, msg = wl_store.add_symbol(clean, name=name, ref_price=ref_p)
        if ok:
            st.sidebar.success(msg)
            st.rerun()
        else:
            st.sidebar.warning(msg)

    current_wl = wl_store.load_watchlist()
    if current_wl:
        rm_code = st.sidebar.selectbox(
            "选择要移除的自选股",
            options=[w.code for w in current_wl],
            format_func=lambda c: f"{c} {next((w.name for w in current_wl if w.code == c), '')}",
            key="sidebar_rm_select",
        )
        if st.sidebar.button("➖ 移除所选自选股", width="stretch"):
            ok, msg = wl_store.remove_symbol(rm_code)
            if ok:
                st.sidebar.info(msg)
                st.rerun()

    if password_enabled:
        st.sidebar.markdown("---")
        if st.sidebar.button("🔒 退出登录", width="stretch"):
            st.session_state["authenticated"] = False
            st.rerun()

    # --- 顶部全局英雄横幅与数据状态 ---
    unread_total = sum(1 for a in wl_store.load_alerts() if not a.read)
    disp_status = st.session_state.get("latest_monitor_status", snapshot.status)
    disp_time = st.session_state.get("latest_monitor_time", snapshot.updated_at)

    st.markdown(
        f"""
        <div class="hero-header">
            <div class="hero-title">📡 A股选股、盘中盯盘与买卖信号提醒系统</div>
            <p class="hero-sub">全市场多因子条件选股 · 自选股盘中定时自动扫描 · 灵活突破/低吸/止盈止损信号实时提醒</p>
            <div class="status-row">
                {_status_badge_html(disp_status)}
                <span class="badge badge-meta">更新时间：{disp_time}</span>
                <span class="badge badge-meta">全市场标的：{len(snapshot.df)} 只</span>
                <span class="badge badge-meta">自选监控：{len(current_wl)} 只</span>
                <span class="badge badge-meta">未读提醒：{unread_total} 条</span>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # --- 主界面标签页：首屏聚焦三大核心功能，历史回测降级至第 4 个辅助标签页 ---
    tab_monitor, tab_screener, tab_alerts, tab_backtest = st.tabs(
        [
            "📡 自选盯盘与信号提醒",
            "🔎 自定义条件选股器",
            f"🔔 信号提醒中心（{unread_total} 未读）" if unread_total > 0 else "🔔 信号提醒中心",
            "📊 历史回测（辅助）",
        ]
    )

    with tab_monitor:
        _render_monitor_hub(
            data_mode=data_mode,
            auto_refresh_enabled=auto_refresh,
            refresh_seconds=refresh_seconds,
            full_snapshot_df=snapshot.df,
        )

    with tab_screener:
        _render_screener_tab(snapshot, wl_store)

    with tab_alerts:
        _render_alert_center_tab(wl_store)

    with tab_backtest:
        render_auxiliary_backtest_tab(PROJECT_ROOT)


if __name__ == "__main__":
    main()
