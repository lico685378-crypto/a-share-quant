"""A股核心交易规则、防未来函数、风控与 SQLite 增量缓存单元测试。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List

import pandas as pd
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backtest.engine import AShareBacktestEngine
from backtest.models import Position
from backtest.rules import (
    calc_limit_prices,
    calculate_trade_costs,
    check_buy_tradable,
    check_sell_tradable,
    get_board_type,
    get_limit_pct,
    max_affordable_lot_shares,
    round_down_to_lot,
)
from config.loader import (
    BacktestConfig,
    BenchmarkConfig,
    CostConfig,
    DataConfig,
    ReportConfig,
    RiskConfig,
    StrategyConfig,
    SymbolSpec,
    SystemConfig,
)
from data.manager import DataManager
from data.mock_provider import MockDataProvider
from data.storage import SQLiteMarketStore
from strategy.base import BaseStrategy, Signal


def _make_config(tmp_path: Path, symbols: List[SymbolSpec], **kwargs) -> SystemConfig:
    risk_cfg = kwargs.get(
        "risk",
        RiskConfig(
            max_single_position_pct=1.0,
            max_total_position_pct=1.0,
            stop_loss_pct=0.0,
            trailing_stop_pct=0.0,
            max_drawdown_circuit_breaker=0.50,
            alert_log_path=str(tmp_path / "risk_alerts.log"),
        ),
    )
    return SystemConfig(
        symbols=symbols,
        benchmark=BenchmarkConfig(code="000300", name="沪深300"),
        data=DataConfig(source="mock", db_path=str(tmp_path / "test.db")),
        backtest=kwargs.get(
            "backtest",
            BacktestConfig(
                start_date="2024-01-02",
                end_date="2024-01-12",
                initial_cash=100_000.0,
                execution_price="open",
                limit_check_mode="open",
            ),
        ),
        costs=kwargs.get("costs", CostConfig()),
        strategy=StrategyConfig(name="custom", params={}),
        risk=risk_cfg,
        report=ReportConfig(output_dir=str(tmp_path / "out"), save_plots=False),
        base_dir=tmp_path,
    )


def _make_bars(rows: List[dict]) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"])
    return df


class _ScriptedStrategy(BaseStrategy):
    """按日期脚本发出信号的测试策略，同时校验历史切片绝不含未来数据。"""

    def __init__(self, script: Dict[str, List[tuple[str, str]]]) -> None:
        super().__init__()
        self.script = script
        self.seen_max_dates: List[tuple[pd.Timestamp, pd.Timestamp]] = []

    def generate_signals(
        self,
        current_date: pd.Timestamp,
        history: Dict[str, pd.DataFrame],
        positions: Dict[str, Position],
        cash: float,
        total_equity: float,
    ) -> List[Signal]:
        del positions, cash, total_equity
        for df in history.values():
            if not df.empty:
                max_dt = pd.Timestamp(df["date"].max())
                self.seen_max_dates.append((current_date, max_dt))
                assert max_dt <= current_date, f"发现未来函数泄漏: {max_dt} > {current_date}"

        key = current_date.strftime("%Y-%m-%d")
        out: List[Signal] = []
        for sym, action in self.script.get(key, []):
            out.append(Signal(date=current_date, symbol=sym, action=action, reason="script"))
        return out


def test_board_and_limit_pct_rules():
    assert get_board_type("000001") == "MAIN"
    assert get_limit_pct("000001") == pytest.approx(0.10)
    assert get_board_type("600519") == "MAIN"
    assert get_limit_pct("600519") == pytest.approx(0.10)

    assert get_board_type("300750") == "CHINEXT"
    assert get_limit_pct("300750") == pytest.approx(0.20)
    assert get_board_type("688981") == "STAR"
    assert get_limit_pct("688981") == pytest.approx(0.20)

    assert get_board_type("000001", is_st=True) == "ST"
    assert get_limit_pct("000001", is_st=True) == pytest.approx(0.05)

    lim_up, lim_dn = calc_limit_prices(10.00, 0.10)
    assert lim_up == 11.00
    assert lim_dn == 9.00


def test_limit_up_down_and_suspension_checks():
    # 主板 10% 一字涨停不可买
    bar_up = {"open": 11.00, "close": 11.00, "prev_close": 10.00, "volume": 100000, "is_suspended": False}
    ok, reason = check_buy_tradable(bar_up, limit_pct=0.10, execution_price="open", limit_check_mode="open")
    assert not ok and reason == "LIMIT_UP_OPEN"

    # 创业板 20% 下，+10% 仍可买入
    ok2, reason2 = check_buy_tradable(bar_up, limit_pct=0.20, execution_price="open", limit_check_mode="open")
    assert ok2 and reason2 == "OK"

    # ST 5% 跌停不可卖
    bar_st_dn = {"open": 9.50, "close": 9.50, "prev_close": 10.00, "volume": 50000, "is_suspended": False}
    ok3, reason3 = check_sell_tradable(bar_st_dn, limit_pct=0.05, execution_price="open", limit_check_mode="open")
    assert not ok3 and reason3 == "LIMIT_DOWN_OPEN"

    # 停牌（成交量为 0）买卖均禁止
    bar_susp = {"open": 10.00, "close": 10.00, "prev_close": 10.00, "volume": 0.0, "is_suspended": False}
    assert check_buy_tradable(bar_susp, 0.10)[0] is False
    assert check_sell_tradable(bar_susp, 0.10)[0] is False


def test_lot_rounding_and_trade_costs():
    assert round_down_to_lot(299.9) == 200
    assert round_down_to_lot(99.9) == 0

    costs = CostConfig(
        buy_commission_rate=0.00025,
        sell_commission_rate=0.00025,
        min_commission=5.0,
        stamp_duty_rate=0.0005,
        transfer_fee_rate=0.00001,
        slippage_bps=10.0,  # 0.1%
    )
    # 小额成交触发最低 5 元佣金，且买入不收印花税
    buy_c = calculate_trade_costs("BUY", raw_price=10.0, shares=100, costs=costs)
    assert buy_c.exec_price == pytest.approx(10.01)
    assert buy_c.commission == pytest.approx(5.0)
    assert buy_c.stamp_duty == pytest.approx(0.0)
    assert buy_c.transfer_fee == pytest.approx(1001.0 * 0.00001)

    # 卖出收取印花税、佣金、过户费且价格下浮滑点
    sell_c = calculate_trade_costs("SELL", raw_price=100.0, shares=1000, costs=costs)
    assert sell_c.exec_price == pytest.approx(99.9)
    assert sell_c.commission == pytest.approx(99900.0 * 0.00025)
    assert sell_c.stamp_duty == pytest.approx(99900.0 * 0.0005)
    assert sell_c.transfer_fee == pytest.approx(99900.0 * 0.00001)

    # 资金刚好只够买 1 手 + 费用
    shares = max_affordable_lot_shares(1010.0, raw_price=10.0, costs=costs)
    assert shares == 100
    shares_zero = max_affordable_lot_shares(1002.0, raw_price=10.0, costs=costs)
    assert shares_zero == 0


def test_t_plus_1_and_no_lookahead_and_suspension_in_engine(tmp_path: Path):
    cfg = _make_config(tmp_path, [SymbolSpec(code="000001", name="平安银行")])
    bars = _make_bars(
        [
            # Day 1: T日收盘发 BUY -> Day 2 开盘成交
            {"date": "2024-01-02", "open": 10.0, "high": 10.2, "low": 9.9, "close": 10.0, "volume": 1e6, "amount": 1e7, "prev_close": 10.0, "pct_chg": 0.0, "is_suspended": False},
            # Day 2: 正常开盘 10.20 买入成交；Day 2 收盘发 SELL -> Day 3 开盘停牌无法卖出
            {"date": "2024-01-03", "open": 10.2, "high": 10.5, "low": 10.1, "close": 10.4, "volume": 1e6, "amount": 1e7, "prev_close": 10.0, "pct_chg": 4.0, "is_suspended": False},
            # Day 3: 停牌（volume=0），卖出被拒，净值沿用 Day 2 收盘 10.4
            {"date": "2024-01-04", "open": 10.4, "high": 10.4, "low": 10.4, "close": 10.4, "volume": 0.0, "amount": 0.0, "prev_close": 10.4, "pct_chg": 0.0, "is_suspended": True},
            # Day 4: 一字跌停（9.36），前日发 SELL 仍被跌停拦截
            {"date": "2024-01-05", "open": 9.36, "high": 9.36, "low": 9.36, "close": 9.36, "volume": 5e5, "amount": 4.68e6, "prev_close": 10.4, "pct_chg": -10.0, "is_suspended": False},
            # Day 5: 正常开盘 9.50，前日发 SELL 成功卖出
            {"date": "2024-01-08", "open": 9.5, "high": 9.8, "low": 9.4, "close": 9.6, "volume": 1e6, "amount": 9.5e6, "prev_close": 9.36, "pct_chg": 2.56, "is_suspended": False},
        ]
    )
    bench = bars[["date", "close"]].copy()

    strat = _ScriptedStrategy(
        {
            "2024-01-02": [("000001", "BUY")],
            "2024-01-03": [("000001", "SELL")],
            "2024-01-04": [("000001", "SELL")],
            "2024-01-05": [("000001", "SELL")],
        }
    )

    engine = AShareBacktestEngine(cfg, strat, console_alerts=False)
    res = engine.run({"000001": bars}, bench, data_source_used="unit_test")

    # 校验 T 日信号在 T+1 日开盘成交（共 1 买 1 卖）
    assert len(res.trades) == 2
    buy_t, sell_t = res.trades[0], res.trades[1]
    assert buy_t.signal_date.strftime("%Y-%m-%d") == "2024-01-02"
    assert buy_t.trade_date.strftime("%Y-%m-%d") == "2024-01-03"
    assert buy_t.raw_price == pytest.approx(10.2)
    assert buy_t.shares % 100 == 0

    assert sell_t.trade_date.strftime("%Y-%m-%d") == "2024-01-08"
    assert sell_t.raw_price == pytest.approx(9.5)

    # 校验停牌日与跌停日的拦截原因
    reasons = [r.reason for r in res.rejected_orders]
    assert "SUSPENDED" in reasons
    assert "LIMIT_DOWN_OPEN" in reasons

    # 校验 Position 的 T+1 冻结与解冻机制
    pos = Position(symbol="000001", available_shares=0, frozen_shares=500)
    assert pos.total_shares == 500 and pos.available_shares == 0
    pos.roll_day_t_plus_1()
    assert pos.available_shares == 500 and pos.frozen_shares == 0


def test_risk_stop_loss_and_circuit_breaker(tmp_path: Path):
    risk_cfg = RiskConfig(
        max_single_position_pct=0.5,
        max_total_position_pct=0.9,
        stop_loss_pct=0.08,
        trailing_stop_pct=0.10,
        trailing_stop_activation_pct=0.05,
        max_drawdown_circuit_breaker=0.04,
        halt_buy_on_circuit_breaker=True,
        alert_log_path=str(tmp_path / "alerts.log"),
    )
    cfg = _make_config(tmp_path, [SymbolSpec(code="000001", name="平安银行")], risk=risk_cfg)
    bars = _make_bars(
        [
            {"date": "2024-01-02", "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "volume": 1e6, "amount": 1e7, "prev_close": 10.0, "pct_chg": 0.0, "is_suspended": False},
            # Day 2 开盘 10.0 买入 50% 仓位；收盘大跌至 9.10（-9% 触发固定止损 + 组合回撤 > 4% 触发熔断）
            {"date": "2024-01-03", "open": 10.0, "high": 10.0, "low": 9.1, "close": 9.1, "volume": 1e6, "amount": 9.5e6, "prev_close": 10.0, "pct_chg": -9.0, "is_suspended": False},
            # Day 3 开盘 9.20 执行风控止损卖出
            {"date": "2024-01-04", "open": 9.2, "high": 9.3, "low": 9.1, "close": 9.25, "volume": 1e6, "amount": 9.2e6, "prev_close": 9.1, "pct_chg": 1.65, "is_suspended": False},
            # Day 4 尝试重新买入应被回撤熔断拦截
            {"date": "2024-01-05", "open": 9.3, "high": 9.4, "low": 9.2, "close": 9.35, "volume": 1e6, "amount": 9.3e6, "prev_close": 9.25, "pct_chg": 1.08, "is_suspended": False},
        ]
    )
    bench = bars[["date", "close"]].copy()
    strat = _ScriptedStrategy(
        {
            "2024-01-02": [("000001", "BUY")],
            "2024-01-04": [("000001", "BUY")],
        }
    )

    engine = AShareBacktestEngine(cfg, strat, console_alerts=False)
    res = engine.run({"000001": bars}, bench, data_source_used="unit_test")

    # 校验风控触发了止损平仓，且次日再买被熔断拦截
    assert any(t.side == "SELL" and t.source == "risk" for t in res.trades)
    assert any(r.reason == "RISK_CIRCUIT_BREAKER" for r in res.rejected_orders)
    log_text = (tmp_path / "alerts.log").read_text(encoding="utf-8")
    assert "FIXED_STOP_LOSS" in log_text
    assert "MAX_DRAWDOWN_CIRCUIT_BREAKER" in log_text


def test_sqlite_incremental_update(tmp_path: Path):
    cfg = _make_config(tmp_path, [SymbolSpec(code="000001", name="平安银行")])
    store = SQLiteMarketStore(tmp_path / "inc.db")
    dm = DataManager(cfg, store=store, mock_provider=MockDataProvider(seed=7))

    # 首次拉取 2023 年
    src1, st1 = dm.update_all(
        source_override="mock",
        start_date="2023-03-01",
        end_date="2023-09-30",
        warmup_calendar_days=0,
    )
    assert src1 == "mock"
    assert st1[0].rows_written > 100

    # 再次拉取相同区间应 100% 命中缓存，无重复拉取
    _, st2 = dm.update_all(
        source_override="mock",
        start_date="2023-03-01",
        end_date="2023-09-30",
        warmup_calendar_days=0,
    )
    assert st2[0].fetched_ranges == []
    assert st2[0].rows_written == 0

    # 向后扩展日期区间，仅增量拉取新增区间
    _, st3 = dm.update_all(
        source_override="mock",
        start_date="2023-03-01",
        end_date="2023-12-31",
        warmup_calendar_days=0,
    )
    assert len(st3[0].fetched_ranges) == 1
    assert st3[0].fetched_ranges[0][0] >= "2023-09-29"
    assert st3[0].rows_written > 40
