#!/usr/bin/env python3
"""A股量化研究与回测系统 — Streamlit + Plotly 中文交互式 Web 界面。

启动命令：
    streamlit run app.py
"""

from __future__ import annotations

import copy
import datetime as dt
import hmac
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backtest.engine import AShareBacktestEngine
from backtest.models import BacktestResult
from backtest.rules import get_board_type, get_limit_pct
from config.loader import SymbolSpec, SystemConfig, load_config
from data.manager import DataManager, UpdateStats
from report.charts import (
    ALERT_RULE_CN,
    REJECT_REASON_CN,
    build_equity_and_drawdown_figure,
    build_risk_summary_figure,
    build_stock_kline_figure,
)
from report.metrics import compute_performance_metrics
from strategy import create_strategy

# 常见 A股股票与指数参考名称（用于手动输入代码时友好展示）
KNOWN_STOCK_NAMES: Dict[str, str] = {
    "000001": "平安银行",
    "600519": "贵州茅台",
    "300750": "宁德时代",
    "600036": "招商银行",
    "000858": "五粮液",
    "002594": "比亚迪",
    "601318": "中国平安",
    "688981": "中芯国际",
    "000333": "美的集团",
    "600900": "长江电力",
}

BENCHMARK_PRESETS: Dict[str, str] = {
    "000300": "沪深300",
    "000905": "中证500",
    "000001": "上证指数",
    "399006": "创业板指",
    "000016": "上证50",
}

BOARD_NAME_CN: Dict[str, str] = {
    "MAIN": "主板 ±10%",
    "CHINEXT": "创业板 ±20%",
    "STAR": "科创板 ±20%",
    "ST": "ST ±5%",
    "BSE": "北交所 ±30%",
}

SOURCE_LABELS: Dict[str, str] = {
    "auto": "AkShare（优先实时/缓存，异常降级模拟）",
    "akshare": "AkShare（强制实时/本地缓存）",
    "mock": "内置模拟 A股数据（离线快速验证）",
}


def _inject_custom_css() -> None:
    st.markdown(
        """
        <style>
        .block-container {
            padding-top: 1.4rem;
            padding-bottom: 2.2rem;
            max-width: 1420px;
        }
        .hero-header {
            background: linear-gradient(135deg, #0f172a 0%, #1e3a8a 60%, #1d4ed8 100%);
            color: #ffffff;
            padding: 1.25rem 1.55rem;
            border-radius: 14px;
            margin-bottom: 1.15rem;
            box-shadow: 0 6px 18px rgba(15, 23, 42, 0.12);
        }
        .hero-title {
            font-size: 1.55rem;
            font-weight: 700;
            margin: 0 0 0.35rem 0;
            letter-spacing: 0.3px;
        }
        .hero-subtitle {
            font-size: 0.92rem;
            color: #dbeafe;
            margin: 0;
        }
        .pill-row {
            margin-top: 0.65rem;
            display: flex;
            flex-wrap: wrap;
            gap: 0.45rem;
        }
        .pill {
            display: inline-block;
            padding: 0.18rem 0.62rem;
            border-radius: 999px;
            font-size: 0.78rem;
            font-weight: 500;
            background: rgba(255, 255, 255, 0.16);
            color: #f8fafc;
            border: 1px solid rgba(255, 255, 255, 0.24);
        }
        div[data-testid="stMetric"] {
            background-color: #ffffff;
            border: 1px solid #e2e8f0;
            border-radius: 12px;
            padding: 0.75rem 0.95rem;
            box-shadow: 0 2px 6px rgba(15, 23, 42, 0.04);
        }
        div[data-testid="stMetricLabel"] p {
            font-size: 0.84rem !important;
            color: #475569 !important;
            font-weight: 600 !important;
        }
        div[data-testid="stMetricValue"] {
            font-size: 1.45rem !important;
            font-weight: 700 !important;
            color: #0f172a !important;
        }
        section[data-testid="stSidebar"] {
            background-color: #f8fafc;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


@st.cache_resource(show_spinner=False)
def _load_default_config() -> SystemConfig:
    return load_config(PROJECT_ROOT / "config" / "settings.yaml")


def _parse_manual_symbols(raw_text: str, existing_map: Dict[str, SymbolSpec]) -> Tuple[List[SymbolSpec], List[str]]:
    """解析用户手动输入的 A股代码（支持逗号/空格/换行分隔，及 ST:000001 前缀）。"""
    specs: List[SymbolSpec] = []
    invalid: List[str] = []
    if not raw_text.strip():
        return specs, invalid

    tokens = [t.strip() for t in re.split(r"[,，;\s]+", raw_text.strip()) if t.strip()]
    for token in tokens:
        is_st = False
        code_part = token
        if token.upper().startswith(("ST:", "*ST:")):
            is_st = True
            code_part = token.split(":", 1)[1].strip()
        if not re.fullmatch(r"\d{6}", code_part):
            invalid.append(token)
            continue
        if code_part in existing_map:
            base = existing_map[code_part]
            specs.append(SymbolSpec(code=code_part, name=base.name, is_st=base.is_st or is_st))
        else:
            name = KNOWN_STOCK_NAMES.get(code_part, f"{'ST' if is_st else ''}标的{code_part}")
            specs.append(SymbolSpec(code=code_part, name=name, is_st=is_st))
    return specs, invalid


def _build_runtime_config(base_cfg: SystemConfig, params: Dict[str, Any]) -> SystemConfig:
    """根据侧边栏表单参数组装完整 SystemConfig（不修改全局默认配置对象）。"""
    cfg = copy.deepcopy(base_cfg)
    cfg.symbols = [
        SymbolSpec(code=s["code"], name=s["name"], is_st=bool(s["is_st"]))
        for s in params["symbols"]
    ]
    cfg.benchmark.code = params["benchmark_code"]
    cfg.benchmark.name = params["benchmark_name"]

    cfg.data.source = params["data_source"]
    cfg.data.start_date = params["start_date"]
    cfg.data.end_date = params["end_date"]

    cfg.backtest.start_date = params["start_date"]
    cfg.backtest.end_date = params["end_date"]
    cfg.backtest.initial_cash = float(params["initial_cash"])
    cfg.backtest.limit_check_mode = params["limit_check_mode"]

    cfg.strategy.name = "ma_volume"
    cfg.strategy.params = {
        "fast_window": int(params["fast_window"]),
        "slow_window": int(params["slow_window"]),
        "enable_volume_filter": bool(params["enable_volume_filter"]),
        "volume_window": int(params["volume_window"]),
        "volume_ratio": float(params["volume_ratio"]),
    }

    cfg.costs.buy_commission_rate = float(params["commission_rate"])
    cfg.costs.sell_commission_rate = float(params["commission_rate"])
    cfg.costs.min_commission = float(params["min_commission"])
    cfg.costs.stamp_duty_rate = float(params["stamp_duty_rate"])
    cfg.costs.transfer_fee_rate = float(params["transfer_fee_rate"])
    cfg.costs.slippage_bps = float(params["slippage_bps"])

    cfg.risk.max_single_position_pct = float(params["max_single_position_pct"])
    cfg.risk.max_total_position_pct = float(params["max_total_position_pct"])
    cfg.risk.stop_loss_pct = float(params["stop_loss_pct"])
    cfg.risk.trailing_stop_pct = float(params["trailing_stop_pct"])
    cfg.risk.trailing_stop_activation_pct = float(params["trailing_stop_activation_pct"])
    cfg.risk.max_drawdown_circuit_breaker = float(params["max_drawdown_circuit_breaker"])
    return cfg


def _get_configured_password() -> Optional[str]:
    """安全读取 Streamlit Secrets 中的可选 APP_PASSWORD（未配置 secrets.toml 时不报错）。"""
    try:
        raw = st.secrets.get("APP_PASSWORD", "")
    except Exception:
        return None
    pwd = str(raw).strip() if raw is not None else ""
    return pwd or None


def _require_optional_password() -> bool:
    """若配置了 APP_PASSWORD 则渲染中文密码验证界面；返回当前是否开启了密码保护。"""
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
                <p class="hero-subtitle">A股量化研究与回测平台已启用密码保护，请输入访问密码继续。</p>
            </div>
            """,
            unsafe_allow_html=True,
        )
        with st.form("login_form", clear_on_submit=False):
            entered = st.text_input("访问密码", type="password", placeholder="请输入 APP_PASSWORD")
            submitted = st.form_submit_button("进入看板", type="primary", width="stretch")

        if submitted:
            if hmac.compare_digest(entered, expected):
                st.session_state["authenticated"] = True
                st.rerun()
            else:
                st.error("密码不正确，请检查后重试。")
        st.caption("提示：如需关闭密码保护，请在 Streamlit Cloud 的 App settings -> Secrets 中移除 APP_PASSWORD。")
    st.stop()


@st.cache_data(show_spinner=False, ttl=1800)
def _run_cached_backtest(
    params_key: Dict[str, Any],
    cache_version: int,
) -> Tuple[BacktestResult, Dict[str, Any], str]:
    """缓存化的端到端回测执行：优先读取本地 SQLite 缓存，网络异常时友好降级。"""
    del cache_version  # 用于点击“更新本地数据”后触发缓存失效
    base_cfg = _load_default_config()
    cfg = _build_runtime_config(base_cfg, params_key)

    dm = DataManager(cfg)
    source_used, stock_data, benchmark_df = dm.load_market_data(
        source_override=cfg.data.source,
        start_date=cfg.backtest.start_date,
        end_date=cfg.backtest.end_date,
        auto_update=True,
    )

    strategy = create_strategy(cfg.strategy.name, cfg.strategy.params)
    engine = AShareBacktestEngine(
        config=cfg,
        strategy=strategy,
        console_alerts=False,
    )
    result = engine.run(
        stock_data=stock_data,
        benchmark_df=benchmark_df,
        data_source_used=source_used,
    )
    metrics = compute_performance_metrics(
        result=result,
        risk_free_rate=cfg.report.risk_free_rate,
        trading_days_per_year=cfg.report.trading_days_per_year,
    )
    return result, metrics, dm.last_notice


def _execute_data_update(
    cfg: SystemConfig, force_refresh: bool = False
) -> Tuple[str, List[UpdateStats], str]:
    """执行增量数据更新（直接复用 DataManager，并返回友好降级提示）。"""
    dm = DataManager(cfg)
    src, stats = dm.update_all(
        source_override=cfg.data.source,
        start_date=cfg.backtest.start_date,
        end_date=cfg.backtest.end_date,
        force_refresh=force_refresh,
    )
    return src, stats, dm.last_notice


def _render_sidebar(default_cfg: SystemConfig) -> Tuple[Dict[str, Any], bool, bool, bool]:
    """渲染左侧中文参数配置栏并返回参数字典与按钮触发状态。"""
    st.sidebar.markdown("## ⚙️ 策略与回测参数")
    st.sidebar.caption("初始默认值自动读取自 `config/settings.yaml`")

    # 1. 数据设置
    st.sidebar.markdown("### 1. 数据设置")
    source_options = ["auto", "akshare", "mock"]
    default_src_idx = source_options.index(default_cfg.data.source) if default_cfg.data.source in source_options else 0
    data_source = st.sidebar.selectbox(
        "数据源模式",
        options=source_options,
        index=default_src_idx,
        format_func=lambda k: SOURCE_LABELS[k],
        help="推荐使用自动模式：优先使用 AkShare 真实 A股前复权数据并缓存至 SQLite，网络受限时自动切换模拟数据。",
    )

    pool_map = {s.code: s for s in default_cfg.symbols}
    pool_codes = [s.code for s in default_cfg.symbols]
    selected_codes = st.sidebar.multiselect(
        "标的池勾选（A股代码）",
        options=pool_codes,
        default=pool_codes,
        format_func=lambda c: (
            f"{c} {pool_map[c].name} ({BOARD_NAME_CN[get_board_type(c, pool_map[c].is_st)]})"
        ),
    )

    manual_input = st.sidebar.text_input(
        "手动补充 A股代码（可选）",
        value="",
        placeholder="如 600036, 688981 或 ST:000001",
        help="支持 6 位 A股代码，逗号或空格分隔；如需标记为 ST 股（±5% 涨跌停），请加 ST: 前缀。",
    )

    bench_preset_options = list(BENCHMARK_PRESETS.keys()) + ["custom"]
    default_bench = default_cfg.benchmark.code
    bench_idx = bench_preset_options.index(default_bench) if default_bench in BENCHMARK_PRESETS else len(bench_preset_options) - 1
    bench_choice = st.sidebar.selectbox(
        "业绩基准指数",
        options=bench_preset_options,
        index=bench_idx,
        format_func=lambda k: "自定义指数代码" if k == "custom" else f"{k} {BENCHMARK_PRESETS[k]}",
    )
    if bench_choice == "custom":
        benchmark_code = st.sidebar.text_input("自定义基准代码（6位）", value=default_bench).strip().zfill(6)
        benchmark_name = BENCHMARK_PRESETS.get(benchmark_code, f"指数 {benchmark_code}")
    else:
        benchmark_code = bench_choice
        benchmark_name = BENCHMARK_PRESETS[bench_choice]

    col_d1, col_d2 = st.sidebar.columns(2)
    default_start = dt.date.fromisoformat(default_cfg.backtest.start_date)
    default_end = dt.date.fromisoformat(default_cfg.backtest.end_date)
    start_date_val = col_d1.date_input("开始日期", value=default_start)
    end_date_val = col_d2.date_input("结束日期", value=default_end)

    initial_cash = st.sidebar.number_input(
        "初始资金（元）",
        min_value=10_000.0,
        max_value=100_000_000.0,
        value=float(default_cfg.backtest.initial_cash),
        step=100_000.0,
        format="%.0f",
    )

    # 2. 策略参数
    st.sidebar.markdown("---")
    st.sidebar.markdown("### 2. 策略参数（双均线 + 量能过滤）")
    col_ma1, col_ma2 = st.sidebar.columns(2)
    fast_window = col_ma1.number_input(
        "快线周期 (日)",
        min_value=2,
        max_value=120,
        value=int(default_cfg.strategy.params.get("fast_window", 10)),
        step=1,
    )
    slow_window = col_ma2.number_input(
        "慢线周期 (日)",
        min_value=5,
        max_value=250,
        value=int(default_cfg.strategy.params.get("slow_window", 30)),
        step=1,
    )

    enable_volume_filter = st.sidebar.toggle(
        "启用成交量放量过滤",
        value=bool(default_cfg.strategy.params.get("enable_volume_filter", True)),
        help="开启后，金叉当日成交量需达到过去均量的指定倍数才触发买入信号。",
    )
    col_v1, col_v2 = st.sidebar.columns(2)
    volume_window = col_v1.number_input(
        "均量周期 (日)",
        min_value=3,
        max_value=120,
        value=int(default_cfg.strategy.params.get("volume_window", 20)),
        step=1,
        disabled=not enable_volume_filter,
    )
    volume_ratio = col_v2.number_input(
        "放量倍数",
        min_value=0.5,
        max_value=5.0,
        value=float(default_cfg.strategy.params.get("volume_ratio", 1.1)),
        step=0.1,
        format="%.2f",
        disabled=not enable_volume_filter,
    )

    # 3. 交易成本与风控参数
    st.sidebar.markdown("---")
    st.sidebar.markdown("### 3. 交易成本与风控参数")
    col_c1, col_c2 = st.sidebar.columns(2)
    commission_bp = col_c1.number_input(
        "佣金率 (万分之)",
        min_value=0.0,
        max_value=30.0,
        value=round(default_cfg.costs.buy_commission_rate * 10000.0, 2),
        step=0.5,
        format="%.2f",
        help="例如 2.50 表示万分之2.5（0.025%）。",
    )
    min_commission = col_c2.number_input(
        "最低佣金 (元)",
        min_value=0.0,
        max_value=50.0,
        value=float(default_cfg.costs.min_commission),
        step=1.0,
        format="%.1f",
    )

    col_c3, col_c4 = st.sidebar.columns(2)
    stamp_duty_pct = col_c3.number_input(
        "卖出印花税 (%)",
        min_value=0.0,
        max_value=0.50,
        value=round(default_cfg.costs.stamp_duty_rate * 100.0, 3),
        step=0.01,
        format="%.3f",
        help="A股仅卖出收取印花税，当前默认 0.05%。",
    )
    slippage_bps = col_c4.number_input(
        "单边滑点 (bps)",
        min_value=0.0,
        max_value=100.0,
        value=float(default_cfg.costs.slippage_bps),
        step=1.0,
        format="%.1f",
        help="1 bps = 0.01%，5 bps 表示买入上浮 0.05%、卖出下浮 0.05%。",
    )

    max_single_pct = st.sidebar.slider(
        "单票最大仓位上限 (%)",
        min_value=10,
        max_value=100,
        value=int(round(default_cfg.risk.max_single_position_pct * 100)),
        step=5,
    )
    col_r1, col_r2 = st.sidebar.columns(2)
    stop_loss_pct = col_r1.number_input(
        "固定止损 (%)",
        min_value=0.0,
        max_value=50.0,
        value=round(default_cfg.risk.stop_loss_pct * 100.0, 1),
        step=1.0,
        format="%.1f",
        help="设为 0 表示关闭固定止损。",
    )
    trailing_stop_pct = col_r2.number_input(
        "移动止盈 (%)",
        min_value=0.0,
        max_value=50.0,
        value=round(default_cfg.risk.trailing_stop_pct * 100.0, 1),
        step=1.0,
        format="%.1f",
        help="持仓盈利后自高点回撤达到该比例时触发止盈，设为 0 表示关闭。",
    )

    with st.sidebar.expander("高级风控与撮合设置", expanded=False):
        max_total_pct = st.slider(
            "组合总仓位上限 (%)",
            min_value=20,
            max_value=100,
            value=int(round(default_cfg.risk.max_total_position_pct * 100)),
            step=5,
        )
        trailing_act_pct = st.number_input(
            "移动止盈激活盈利门槛 (%)",
            min_value=0.0,
            max_value=50.0,
            value=round(default_cfg.risk.trailing_stop_activation_pct * 100.0, 1),
            step=1.0,
            format="%.1f",
        )
        circuit_breaker_pct = st.number_input(
            "组合最大回撤熔断阈值 (%)",
            min_value=5.0,
            max_value=60.0,
            value=round(default_cfg.risk.max_drawdown_circuit_breaker * 100.0, 1),
            step=1.0,
            format="%.1f",
        )
        limit_check_mode = st.selectbox(
            "涨跌停拦截判定模式",
            options=["open", "open_or_close"],
            index=0 if default_cfg.backtest.limit_check_mode == "open" else 1,
            format_func=lambda m: (
                "仅按开盘价涨跌停判定（默认）" if m == "open" else "开盘或收盘任一涨跌停均限制（更保守）"
            ),
        )
        transfer_fee_bp = st.number_input(
            "过户费率 (万分之)",
            min_value=0.0,
            max_value=5.0,
            value=round(default_cfg.costs.transfer_fee_rate * 10000.0, 2),
            step=0.05,
            format="%.2f",
        )
        force_refresh = st.checkbox(
            "更新数据时强制全量重拉（除权复权校准）",
            value=False,
        )

    # 汇总标的列表
    manual_specs, invalid_tokens = _parse_manual_symbols(manual_input, pool_map)
    if invalid_tokens:
        st.sidebar.warning(f"以下输入不是有效的 6 位 A股代码，已忽略：{', '.join(invalid_tokens)}")

    combined_symbols: List[Dict[str, Any]] = []
    seen = set()
    for code in selected_codes:
        spec = pool_map[code]
        seen.add(code)
        combined_symbols.append({"code": spec.code, "name": spec.name, "is_st": spec.is_st})
    for spec in manual_specs:
        if spec.code not in seen:
            seen.add(spec.code)
            combined_symbols.append({"code": spec.code, "name": spec.name, "is_st": spec.is_st})

    # 4. 操作按钮
    st.sidebar.markdown("---")
    btn_update = st.sidebar.button("🔄 更新本地数据", width="stretch")
    btn_run = st.sidebar.button("🚀 开始回测", type="primary", width="stretch")

    params: Dict[str, Any] = {
        "data_source": data_source,
        "symbols": combined_symbols,
        "benchmark_code": benchmark_code,
        "benchmark_name": benchmark_name,
        "start_date": start_date_val.strftime("%Y-%m-%d"),
        "end_date": end_date_val.strftime("%Y-%m-%d"),
        "initial_cash": float(initial_cash),
        "fast_window": int(fast_window),
        "slow_window": int(slow_window),
        "enable_volume_filter": bool(enable_volume_filter),
        "volume_window": int(volume_window),
        "volume_ratio": float(volume_ratio),
        "commission_rate": commission_bp / 10000.0,
        "min_commission": float(min_commission),
        "stamp_duty_rate": stamp_duty_pct / 100.0,
        "transfer_fee_rate": transfer_fee_bp / 10000.0,
        "slippage_bps": float(slippage_bps),
        "max_single_position_pct": max_single_pct / 100.0,
        "max_total_position_pct": max_total_pct / 100.0,
        "stop_loss_pct": stop_loss_pct / 100.0,
        "trailing_stop_pct": trailing_stop_pct / 100.0,
        "trailing_stop_activation_pct": trailing_act_pct / 100.0,
        "max_drawdown_circuit_breaker": circuit_breaker_pct / 100.0,
        "limit_check_mode": limit_check_mode,
    }
    return params, btn_update, btn_run, force_refresh


def _validate_params(params: Dict[str, Any]) -> str | None:
    if not params["symbols"]:
        return "请至少勾选或输入 1 只有效的 6 位 A股股票代码。"
    if not re.fullmatch(r"\d{6}", str(params["benchmark_code"])):
        return "业绩基准指数代码必须为 6 位数字（例如 000300）。"
    if params["start_date"] >= params["end_date"]:
        return "回测开始日期必须早于结束日期。"
    if params["fast_window"] >= params["slow_window"]:
        return f"快线周期（{params['fast_window']}日）必须小于慢线周期（{params['slow_window']}日）。"
    return None


def _render_kpi_cards(metrics: Dict[str, Any], benchmark_name: str) -> None:
    """顶部 9 项核心 KPI 指标卡片。"""
    pl_val = metrics["profit_loss_ratio"]
    pl_str = "∞" if (isinstance(pl_val, float) and math.isinf(pl_val)) else f"{pl_val:.2f}"

    row1 = st.columns(5)
    row1[0].metric(
        "总收益率",
        f"{metrics['total_return'] * 100:+.2f}%",
        delta=f"期末 ¥{metrics['final_equity']:,.0f}",
        delta_color="off",
        help="回测区间结束时总资产相对初始资金的累计收益率。",
    )
    row1[1].metric(
        "年化收益率",
        f"{metrics['annual_return'] * 100:+.2f}%",
        delta=f"年化波动 {metrics['annual_volatility'] * 100:.2f}%",
        delta_color="off",
        help="按每年 252 个交易日折算的复合年化收益率（CAGR）。",
    )
    row1[2].metric(
        f"基准收益率 ({benchmark_name})",
        f"{metrics['benchmark_total_return'] * 100:+.2f}%",
        delta=f"基准年化 {metrics['benchmark_annual_return'] * 100:+.2f}%",
        delta_color="off",
        help="同期业绩基准指数（默认沪深300）的累计收益率。",
    )
    row1[3].metric(
        "超额收益",
        f"{metrics['excess_total_return'] * 100:+.2f}%",
        delta="跑赢基准" if metrics["excess_total_return"] >= 0 else "跑输基准",
        delta_color="inverse" if metrics["excess_total_return"] < 0 else "normal",
        help="策略总收益率减去同期基准总收益率。",
    )
    row1[4].metric(
        "最大回撤",
        f"-{metrics['max_drawdown'] * 100:.2f}%",
        delta=f"{metrics['max_drawdown_start']} ~ {metrics['max_drawdown_end']}",
        delta_color="off",
        help="回测期内净值从历史峰值回落的最大幅度及对应区间。",
    )

    row2 = st.columns(4)
    row2[0].metric(
        "夏普比率",
        f"{metrics['sharpe_ratio']:.2f}",
        delta=f"卡玛比率 {metrics['calmar_ratio']:.2f}",
        delta_color="off",
        help="单位总风险获得的超额年化收益（无风险利率默认 2%）。",
    )
    row2[1].metric(
        "胜率",
        f"{metrics['win_rate'] * 100:.2f}%",
        delta=f"{metrics['win_count']} 盈 / {metrics['loss_count']} 亏",
        delta_color="off",
        help="已平仓（卖出）交易中实现正收益笔数占比。",
    )
    row2[2].metric(
        "盈亏比",
        pl_str,
        delta=f"均盈 ¥{metrics['avg_win_pnl']:,.0f} / 均亏 ¥{metrics['avg_loss_pnl']:,.0f}",
        delta_color="off",
        help="平均单笔盈利金额与平均单笔亏损金额的比值。",
    )
    row2[3].metric(
        "总成交笔数",
        f"{metrics['total_executions']} 笔",
        delta=f"买 {metrics['buy_count']} / 卖 {metrics['closed_trades']}",
        delta_color="off",
        help="回测期内通过全部 A股规则校验后实际撮合成交的买卖总笔数。",
    )


def _render_tab_equity(result: BacktestResult, metrics: Dict[str, Any], params: Dict[str, Any]) -> None:
    col_opt1, col_opt2 = st.columns([2, 5])
    mode = col_opt1.radio(
        "纵轴展示模式",
        options=["归一化净值 (起点=1.00)", "累计收益率 (%)"],
        horizontal=True,
        label_visibility="collapsed",
    )
    show_pct = mode == "累计收益率 (%)"

    bench_label = f"{params['benchmark_name']} ({params['benchmark_code']})"
    fig = build_equity_and_drawdown_figure(
        result=result,
        benchmark_label=bench_label,
        show_return_pct=show_pct,
    )
    st.plotly_chart(fig, width="stretch")

    c1, c2, c3, c4 = st.columns(4)
    c1.info(f"**日均股票仓位**：{metrics['avg_position_ratio'] * 100:.2f}%")
    c2.info(f"**交易税费合计**：¥{metrics['total_fees']:,.2f}（佣金 ¥{metrics['total_commission']:,.2f} / 印花税 ¥{metrics['total_stamp_duty']:,.2f}）")
    c3.info(f"**估算滑点损耗**：¥{metrics['total_slippage']:,.2f}")
    c4.info(f"**交易天数**：{metrics['trading_days']} 个交易日（{metrics['start_date']} ~ {metrics['end_date']}）")


def _render_tab_kline(result: BacktestResult, params: Dict[str, Any]) -> None:
    symbol_items = params["symbols"]
    symbol_map = {s["code"]: s for s in symbol_items}
    available_codes = [s["code"] for s in symbol_items if s["code"] in result.prepared_data]

    if not available_codes:
        st.warning("当前回测结果中没有可供展示的个股行情数据。")
        return

    col_sel, col_chk = st.columns([3, 2])
    selected_sym = col_sel.selectbox(
        "选择查看标的",
        options=available_codes,
        format_func=lambda c: (
            f"{c} {symbol_map[c]['name']}（{BOARD_NAME_CN[get_board_type(c, symbol_map[c]['is_st'])]}）"
        ),
    )
    show_signals = col_chk.checkbox(
        "同时标出 T 日收盘信号点（空心圆/菱形）",
        value=True,
        help="系统严格遵循 T 日收盘生成信号、T+1 日开盘价成交，同时显示可直观核验无未来函数。",
    )

    trades_df = result.trades_df()
    signals_df = result.signals_df()
    df_bars = result.prepared_data[selected_sym]

    fig = build_stock_kline_figure(
        symbol=selected_sym,
        symbol_name=symbol_map[selected_sym]["name"],
        df_bars=df_bars,
        trades_df=trades_df,
        signals_df=signals_df,
        start_date=params["start_date"],
        end_date=params["end_date"],
        fast_window=params["fast_window"],
        slow_window=params["slow_window"],
        volume_window=params["volume_window"],
        show_signals=show_signals,
    )
    st.plotly_chart(fig, width="stretch")

    # 该标的交易小结
    sym_trades = trades_df[trades_df["symbol"] == selected_sym] if not trades_df.empty else pd.DataFrame()
    if sym_trades.empty:
        st.info(f"标的 **{selected_sym} {symbol_map[selected_sym]['name']}** 在当前参数与回测区间内未触发实际成交。")
    else:
        sells = sym_trades[sym_trades["side"] == "SELL"]
        sym_pnl = float(sells["realized_pnl"].sum()) if not sells.empty else 0.0
        st.caption(
            f"标的 {selected_sym} 共成交 {len(sym_trades)} 笔（买 {int((sym_trades['side'] == 'BUY').sum())} / "
            f"卖 {len(sells)}），已实现累计盈亏：¥{sym_pnl:+,.2f}。"
            f"（紫色 S 标记表示由风控止损或移动止盈触发的卖出）"
        )


def _render_tab_trades(result: BacktestResult, params: Dict[str, Any]) -> None:
    trades_df = result.trades_df()
    if trades_df.empty:
        st.info("本次回测尚未产生任何成交记录，可尝试调短均线周期、关闭或调低成交量过滤倍数。")
        return

    col_f1, col_f2, col_f3, col_dl = st.columns([2.2, 1.5, 1.5, 1.4])
    all_syms = sorted(trades_df["symbol"].unique().tolist())
    filter_syms = col_f1.multiselect("按股票代码筛选", options=all_syms, default=all_syms)
    filter_side = col_f2.selectbox("买卖方向", options=["全部", "买入 (BUY)", "卖出 (SELL)"])
    filter_source = col_f3.selectbox("触发来源", options=["全部", "策略信号 (strategy)", "风控触发 (risk)"])

    filtered = trades_df[trades_df["symbol"].isin(filter_syms)].copy()
    if filter_side == "买入 (BUY)":
        filtered = filtered[filtered["side"] == "BUY"]
    elif filter_side == "卖出 (SELL)":
        filtered = filtered[filtered["side"] == "SELL"]

    if filter_source == "策略信号 (strategy)":
        filtered = filtered[filtered["source"] == "strategy"]
    elif filter_source == "风控触发 (risk)":
        filtered = filtered[filtered["source"] == "risk"]

    display_df = pd.DataFrame(
        {
            "成交日期": filtered["trade_date"],
            "信号日期": filtered["signal_date"],
            "股票代码": filtered["symbol"],
            "股票名称": filtered["name"],
            "方向": filtered["side"].map({"BUY": "买入", "SELL": "卖出"}),
            "成交股数": filtered["shares"],
            "开盘原价": filtered["raw_price"],
            "成交价(含滑点)": filtered["exec_price"],
            "成交金额(元)": filtered["gross_amount"],
            "佣金(元)": filtered["commission"],
            "印花税(元)": filtered["stamp_duty"],
            "过户费(元)": filtered["transfer_fee"],
            "手续费合计(元)": filtered["total_fee"],
            "平仓盈亏(元)": filtered["realized_pnl"],
            "单笔收益率(%)": filtered["realized_return_pct"],
            "来源": filtered["source"].map({"strategy": "策略信号", "risk": "风控触发"}),
            "触发原因": filtered["reason"],
        }
    )

    csv_bytes = display_df.to_csv(index=False).encode("utf-8-sig")
    col_dl.markdown("<div style='height: 1.7rem;'></div>", unsafe_allow_html=True)
    col_dl.download_button(
        label="📥 导出 CSV",
        data=csv_bytes,
        file_name=f"trades_{params['start_date']}_{params['end_date']}.csv",
        mime="text/csv",
        width="stretch",
    )

    st.dataframe(
        display_df,
        width="stretch",
        hide_index=True,
        height=440,
        column_config={
            "成交股数": st.column_config.NumberColumn(format="%d"),
            "开盘原价": st.column_config.NumberColumn(format="%.2f"),
            "成交价(含滑点)": st.column_config.NumberColumn(format="%.4f"),
            "成交金额(元)": st.column_config.NumberColumn(format="¥%,.2f"),
            "佣金(元)": st.column_config.NumberColumn(format="¥%,.2f"),
            "印花税(元)": st.column_config.NumberColumn(format="¥%,.2f"),
            "过户费(元)": st.column_config.NumberColumn(format="¥%,.2f"),
            "手续费合计(元)": st.column_config.NumberColumn(format="¥%,.2f"),
            "平仓盈亏(元)": st.column_config.NumberColumn(format="¥%+,.2f"),
            "单笔收益率(%)": st.column_config.NumberColumn(format="%+.2f%%"),
        },
    )
    st.caption(f"当前筛选共显示 {len(display_df)} 条记录（总计 {len(trades_df)} 条）。")


def _render_tab_risk(result: BacktestResult) -> None:
    alerts_df = result.risk_alerts_df()
    rejected_df = result.rejected_orders_df()

    # 分类汇总统计
    stop_loss_cnt = int((alerts_df["rule"] == "FIXED_STOP_LOSS").sum()) if not alerts_df.empty else 0
    trailing_cnt = int((alerts_df["rule"] == "TRAILING_TAKE_PROFIT").sum()) if not alerts_df.empty else 0
    cb_cnt = int((alerts_df["rule"] == "MAX_DRAWDOWN_CIRCUIT_BREAKER").sum()) if not alerts_df.empty else 0

    limit_cnt = (
        int(rejected_df["reason"].isin(["LIMIT_UP_OPEN", "LIMIT_UP_CLOSE", "LIMIT_DOWN_OPEN", "LIMIT_DOWN_CLOSE"]).sum())
        if not rejected_df.empty
        else 0
    )
    t1_cnt = int((rejected_df["reason"] == "T_PLUS_1_LOCKED").sum()) if not rejected_df.empty else 0
    susp_cnt = int((rejected_df["reason"] == "SUSPENDED").sum()) if not rejected_df.empty else 0

    c1, c2, c3, c4, c5, c6 = st.columns(6)
    c1.metric("固定止损触发", f"{stop_loss_cnt} 次")
    c2.metric("移动止盈触发", f"{trailing_cnt} 次")
    c3.metric("回撤熔断告警", f"{cb_cnt} 次")
    c4.metric("涨跌停无法成交", f"{limit_cnt} 次")
    c5.metric("T+1 交收拦截", f"{t1_cnt} 次")
    c6.metric("停牌日跳过", f"{susp_cnt} 次")

    summary_fig = build_risk_summary_figure(alerts_df, rejected_df)
    if summary_fig is not None:
        st.plotly_chart(summary_fig, width="stretch")
    else:
        st.success("本次回测运行平稳，未发生风控告警或交易规则拦截事件。")

    col_left, col_right = st.columns(2)

    with col_left:
        st.markdown("#### 🚨 风控告警日志")
        if alerts_df.empty:
            st.info("本次回测未触发止损、移动止盈或回撤熔断告警。")
        else:
            show_alerts = pd.DataFrame(
                {
                    "触发日期": alerts_df["date"],
                    "级别": alerts_df["level"],
                    "风控规则": alerts_df["rule"].map(lambda r: ALERT_RULE_CN.get(str(r), str(r))),
                    "标的": alerts_df["symbol"],
                    "详细说明": alerts_df["message"],
                }
            )
            st.dataframe(show_alerts, width="stretch", hide_index=True, height=340)

    with col_right:
        st.markdown("#### ⛔ 交易规则与风控拦截记录")
        if rejected_df.empty:
            st.info("本次回测没有因涨跌停、停牌、T+1 或仓位上限被拦截的委托。")
        else:
            show_rej = pd.DataFrame(
                {
                    "撮合日期": rejected_df["attempt_date"],
                    "信号日期": rejected_df["signal_date"],
                    "标的": rejected_df["symbol"],
                    "方向": rejected_df["side"].map({"BUY": "买入", "SELL": "卖出"}),
                    "拦截类型": rejected_df["reason"].map(lambda r: REJECT_REASON_CN.get(str(r), str(r))),
                    "详情": rejected_df["detail"],
                }
            )
            st.dataframe(show_rej, width="stretch", hide_index=True, height=340)


def main() -> None:
    st.set_page_config(
        page_title="A股量化研究与回测平台",
        page_icon="📈",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    _inject_custom_css()

    password_enabled = _require_optional_password()

    if "cache_version" not in st.session_state:
        st.session_state["cache_version"] = 0
    if "active_params" not in st.session_state:
        st.session_state["active_params"] = None
    if "update_feedback" not in st.session_state:
        st.session_state["update_feedback"] = None

    try:
        default_cfg = _load_default_config()
    except Exception as exc:
        st.error(f"加载默认配置文件 `config/settings.yaml` 失败：{exc}")
        st.stop()

    params, btn_update, btn_run, force_refresh = _render_sidebar(default_cfg)

    if password_enabled:
        st.sidebar.markdown("---")
        if st.sidebar.button("🔒 退出登录", width="stretch"):
            st.session_state["authenticated"] = False
            st.rerun()

    # 首次进入页面时默认使用初始配置自动展示一次回测结果
    if st.session_state["active_params"] is None:
        st.session_state["active_params"] = params

    # 响应「更新本地数据」按钮
    if btn_update:
        err = _validate_params(params)
        if err:
            st.sidebar.error(err)
        else:
            runtime_cfg = _build_runtime_config(default_cfg, params)
            with st.status("正在更新本地 SQLite A股前复权行情缓存...", expanded=True) as status:
                try:
                    st.write(f"目标数据源模式：**{SOURCE_LABELS[params['data_source']]}**")
                    st.write(f"更新标的数：{len(runtime_cfg.symbols)} 只个股 + 1 个基准指数（{runtime_cfg.benchmark.code}）")
                    source_used, stats_list, update_notice = _execute_data_update(
                        runtime_cfg, force_refresh=force_refresh
                    )
                    lines = []
                    if update_notice:
                        lines.append(f"> ⚠️ {update_notice}")
                    for st_item in stats_list:
                        rng = (
                            ", ".join(f"{a}~{b}" for a, b in st_item.fetched_ranges)
                            if st_item.fetched_ranges
                            else "命中本地缓存"
                        )
                        lines.append(
                            f"- `{st_item.symbol}` ({st_item.asset_type})：区间 [{rng}]，本次写入 **{st_item.rows_written}** 行，累计 **{st_item.total_cached_rows}** 行"
                        )
                    st.session_state["cache_version"] += 1
                    st.session_state["update_feedback"] = (source_used, lines)
                    _run_cached_backtest.clear()
                    status.update(
                        label=f"本地数据更新完成（实际数据源：{source_used}）",
                        state="complete",
                        expanded=False,
                    )
                except Exception as exc:
                    status.update(label="数据更新失败（已保留现有缓存）", state="error", expanded=True)
                    st.warning(
                        f"云端实时拉取行情超时或受限：{exc}\n\n"
                        "提示：系统已保留仓库内置的本地 SQLite 缓存数据，可直接继续回测；"
                        "也可切换左侧数据源为「内置模拟 A股数据」，或通过 GitHub Actions 定时更新数据。"
                    )

    if btn_run:
        err = _validate_params(params)
        if err:
            st.error(err)
        else:
            st.session_state["active_params"] = params

    active_params = st.session_state["active_params"]
    validation_err = _validate_params(active_params)
    if validation_err:
        st.warning(validation_err)
        st.stop()

    # 顶部品牌横幅
    sym_tags = " / ".join(f"{s['code']} {s['name']}" for s in active_params["symbols"])
    vol_desc = (
        f"放量≥{active_params['volume_ratio']:.2f}×VOL_MA{active_params['volume_window']}"
        if active_params["enable_volume_filter"]
        else "未开启量能过滤"
    )
    st.markdown(
        f"""
        <div class="hero-header">
            <div class="hero-title">📈 A股量化研究与回测平台</div>
            <p class="hero-subtitle">
                标的池：{sym_tags} &nbsp;|&nbsp; 策略：MA{active_params['fast_window']}/MA{active_params['slow_window']} 双均线交叉（{vol_desc}）
            </p>
            <div class="pill-row">
                <span class="pill">T+1 交收限制</span>
                <span class="pill">分板块涨跌停 5%/10%/20%</span>
                <span class="pill">前复权 qfq · 停牌过滤</span>
                <span class="pill">T日收盘信号 → T+1开盘成交</span>
                <span class="pill">100股整手 · 含佣金/印花税/过户费/滑点</span>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # 若刚刚点击过「更新本地数据」，在顶部折叠展示更新明细
    if st.session_state.get("update_feedback"):
        src_used, detail_lines = st.session_state["update_feedback"]
        with st.expander(f"✅ 最近一次数据更新详情（实际数据源：{src_used}）", expanded=False):
            st.markdown("\n".join(detail_lines))

    # 若用户修改了左侧参数但尚未点击「开始回测」，给出轻提示
    if params != active_params and not btn_run:
        st.info("检测到左侧参数已调整，请点击侧边栏「🚀 开始回测」按钮以应用新参数。")

    # 执行回测（带缓存与异常保护）
    with st.spinner("正在加载前复权行情并运行 A股事件驱动回测..."):
        try:
            result, metrics, data_notice = _run_cached_backtest(
                active_params,
                st.session_state["cache_version"],
            )
        except Exception as exc:
            st.error(
                f"回测运行失败：{exc}\n\n"
                "常见排查建议：\n"
                "1. Streamlit Cloud 位于海外机房，实时拉取新标的可能偶发限流，请优先使用仓库预置标的（000001 / 600519 / 300750）或切换为「内置模拟 A股数据」；\n"
                "2. 请检查股票代码是否为有效 6 位 A股代码且在所选区间内有上市交易记录；\n"
                "3. 可先点击「🔄 更新本地数据」确认数据已写入本地 SQLite 缓存。"
            )
            st.stop()

    if data_notice:
        st.warning(data_notice)
    elif active_params["data_source"] == "auto" and result.data_source_used == "mock":
        st.warning("AkShare 当前不可用或触发限流，已自动降级使用「内置模拟 A股数据」完成本次回测。")

    # 顶部 9 项 KPI 指标卡片
    _render_kpi_cards(metrics, active_params["benchmark_name"])

    st.markdown("<div style='height: 0.6rem;'></div>", unsafe_allow_html=True)

    # 主区域四大交互式标签页
    tab_equity, tab_kline, tab_trades, tab_risk = st.tabs(
        ["📈 资金曲线", "🕯️ 个股买卖点", "📋 成交明细", "🛡️ 风控与日志"]
    )

    with tab_equity:
        _render_tab_equity(result, metrics, active_params)

    with tab_kline:
        _render_tab_kline(result, active_params)

    with tab_trades:
        _render_tab_trades(result, active_params)

    with tab_risk:
        _render_tab_risk(result)


if __name__ == "__main__":
    main()
