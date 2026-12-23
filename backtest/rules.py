"""A股交易规则封装：板块涨跌幅、涨跌停判定、整手取整、滑点与税费计算。"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Mapping, Tuple

import math

from config.loader import CostConfig

LOT_SIZE = 100


@dataclass(frozen=True)
class TradeCostBreakdown:
    """单笔成交价格与成本明细。"""

    raw_price: float
    exec_price: float
    shares: int
    gross_amount: float
    commission: float
    stamp_duty: float
    transfer_fee: float
    slippage_cost: float

    @property
    def total_fee(self) -> float:
        return self.commission + self.stamp_duty + self.transfer_fee

    @property
    def total_cost_with_slippage(self) -> float:
        return self.total_fee + self.slippage_cost


def get_board_type(symbol: str, is_st: bool = False) -> str:
    """根据股票代码前缀与 ST 标记识别 A股板块。"""
    code = str(symbol).strip().zfill(6)
    if is_st:
        return "ST"
    if code.startswith(("300", "301")):
        return "CHINEXT"  # 创业板 20%
    if code.startswith(("688", "689")):
        return "STAR"  # 科创板 20%
    if code.startswith(("8", "43", "920")):
        return "BSE"  # 北交所 30%
    return "MAIN"  # 沪深主板 10%


def get_limit_pct(symbol: str, is_st: bool = False) -> float:
    """返回对应板块的涨跌停幅度比例（例如 0.10 表示 ±10%）。"""
    board = get_board_type(symbol, is_st=is_st)
    mapping = {
        "ST": 0.05,
        "MAIN": 0.10,
        "CHINEXT": 0.20,
        "STAR": 0.20,
        "BSE": 0.30,
    }
    return mapping[board]


def round_price_half_up(price: float) -> float:
    """按 A股交易所价格最小变动单位（0.01元）四舍五入。"""
    return float(Decimal(str(price)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def calc_limit_prices(prev_close: float, limit_pct: float) -> Tuple[float, float]:
    """根据前收盘价与涨跌幅限制计算当日涨停价与跌停价。"""
    if prev_close <= 0 or math.isnan(prev_close):
        return float("inf"), 0.0
    limit_up = round_price_half_up(prev_close * (1.0 + limit_pct))
    limit_down = round_price_half_up(prev_close * (1.0 - limit_pct))
    return limit_up, limit_down


def is_price_limit_up(
    price: float,
    prev_close: float,
    limit_pct: float,
    price_tol: float = 1e-4,
    pct_tol: float = 0.0015,
) -> bool:
    """判定某价格是否触及涨停。

    假设说明：
    1. 未复权价格下，交易所按 round_half_up(prev_close * (1 + limit_pct), 2) 确定涨停价；
    2. 由于回测统一使用前复权 (qfq) 数据，历史分红送转缩放可能导致复权价与四舍五入涨停价存在微小偏差，
       因此同时结合「价格 >= 涨停价 - 容差」或「涨幅 >= limit_pct - 0.15%」进行判定。
    """
    if prev_close <= 0 or price <= 0 or math.isnan(prev_close) or math.isnan(price):
        return False
    limit_up, _ = calc_limit_prices(prev_close, limit_pct)
    pct_change = price / prev_close - 1.0
    return (price >= limit_up - price_tol) or (pct_change >= limit_pct - pct_tol)


def is_price_limit_down(
    price: float,
    prev_close: float,
    limit_pct: float,
    price_tol: float = 1e-4,
    pct_tol: float = 0.0015,
) -> bool:
    """判定某价格是否触及跌停（与涨停判定对称，兼顾前复权数值容差）。"""
    if prev_close <= 0 or price <= 0 or math.isnan(prev_close) or math.isnan(price):
        return False
    _, limit_down = calc_limit_prices(prev_close, limit_pct)
    pct_change = price / prev_close - 1.0
    return (price <= limit_down + price_tol) or (pct_change <= -(limit_pct - pct_tol))


def is_bar_suspended(bar: Mapping[str, object] | None) -> bool:
    """判定某交易日标的处于停牌或无有效交易数据状态。"""
    if bar is None:
        return True
    if bool(bar.get("is_suspended", False)):
        return True
    volume = float(bar.get("volume", 0.0))
    open_p = float(bar.get("open", 0.0))
    close_p = float(bar.get("close", 0.0))
    if math.isnan(volume) or math.isnan(open_p) or math.isnan(close_p):
        return True
    return volume <= 0.0 or open_p <= 0.0 or close_p <= 0.0


def check_buy_tradable(
    bar: Mapping[str, object] | None,
    limit_pct: float,
    execution_price: str = "open",
    limit_check_mode: str = "open",
) -> Tuple[bool, str]:
    """检查当日是否允许买入撮合。

    涨跌停触发假设：
    - 默认 T 日收盘产生信号、T+1 日开盘价撮合（execution_price='open'）：
      * 当 limit_check_mode='open' 时：若成交日开盘价即触及涨停（如一字涨停或高开涨停），视为买盘排单无法成交，禁止买入。
      * 当 limit_check_mode='open_or_close' 时：若成交日开盘价或收盘价任一触及涨停，均禁止买入（更保守假设）。
    - 若配置为收盘价撮合（execution_price='close'），则按收盘价是否涨停判定。
    """
    if is_bar_suspended(bar):
        return False, "SUSPENDED"

    assert bar is not None
    prev_close = float(bar.get("prev_close", 0.0))
    open_p = float(bar.get("open", 0.0))
    close_p = float(bar.get("close", 0.0))

    if execution_price == "close":
        if is_price_limit_up(close_p, prev_close, limit_pct):
            return False, "LIMIT_UP_CLOSE"
        return True, "OK"

    if is_price_limit_up(open_p, prev_close, limit_pct):
        return False, "LIMIT_UP_OPEN"

    if limit_check_mode == "open_or_close" and is_price_limit_up(close_p, prev_close, limit_pct):
        return False, "LIMIT_UP_CLOSE"

    return True, "OK"


def check_sell_tradable(
    bar: Mapping[str, object] | None,
    limit_pct: float,
    execution_price: str = "open",
    limit_check_mode: str = "open",
) -> Tuple[bool, str]:
    """检查当日是否允许卖出撮合。

    涨跌停触发假设：
    - 默认 T+1 日开盘价撮合（execution_price='open'）：
      * 当 limit_check_mode='open' 时：若成交日开盘价即触及跌停（如一字跌停），视为卖单封死无法成交，禁止卖出。
      * 当 limit_check_mode='open_or_close' 时：若开盘价或收盘价任一触及跌停，均禁止卖出。
    - 若配置为收盘价撮合（execution_price='close'），则按收盘价是否跌停判定。
    """
    if is_bar_suspended(bar):
        return False, "SUSPENDED"

    assert bar is not None
    prev_close = float(bar.get("prev_close", 0.0))
    open_p = float(bar.get("open", 0.0))
    close_p = float(bar.get("close", 0.0))

    if execution_price == "close":
        if is_price_limit_down(close_p, prev_close, limit_pct):
            return False, "LIMIT_DOWN_CLOSE"
        return True, "OK"

    if is_price_limit_down(open_p, prev_close, limit_pct):
        return False, "LIMIT_DOWN_OPEN"

    if limit_check_mode == "open_or_close" and is_price_limit_down(close_p, prev_close, limit_pct):
        return False, "LIMIT_DOWN_CLOSE"

    return True, "OK"


def round_down_to_lot(shares: float, lot_size: int = LOT_SIZE) -> int:
    """A股买入数量按 100 股（1手）向下取整。"""
    if shares <= 0 or math.isnan(shares):
        return 0
    return int(shares // lot_size) * lot_size


def calculate_trade_costs(
    side: str,
    raw_price: float,
    shares: int,
    costs: CostConfig,
) -> TradeCostBreakdown:
    """计算滑点后的实际成交价及佣金（含最低5元）、印花税、过户费。"""
    side_upper = side.upper()
    if side_upper not in {"BUY", "SELL"}:
        raise ValueError(f"非法方向 side={side}")
    if shares <= 0 or raw_price <= 0:
        return TradeCostBreakdown(
            raw_price=raw_price,
            exec_price=raw_price,
            shares=0,
            gross_amount=0.0,
            commission=0.0,
            stamp_duty=0.0,
            transfer_fee=0.0,
            slippage_cost=0.0,
        )

    slip_ratio = costs.slippage_bps / 10000.0
    if side_upper == "BUY":
        exec_price = raw_price * (1.0 + slip_ratio)
        comm_rate = costs.buy_commission_rate
        stamp_rate = 0.0
    else:
        exec_price = raw_price * (1.0 - slip_ratio)
        comm_rate = costs.sell_commission_rate
        stamp_rate = costs.stamp_duty_rate

    gross_amount = exec_price * shares
    commission = max(costs.min_commission, gross_amount * comm_rate)
    stamp_duty = gross_amount * stamp_rate
    transfer_fee = gross_amount * costs.transfer_fee_rate
    slippage_cost = abs(exec_price - raw_price) * shares

    return TradeCostBreakdown(
        raw_price=raw_price,
        exec_price=exec_price,
        shares=shares,
        gross_amount=gross_amount,
        commission=commission,
        stamp_duty=stamp_duty,
        transfer_fee=transfer_fee,
        slippage_cost=slippage_cost,
    )


def max_affordable_lot_shares(
    available_cash: float,
    raw_price: float,
    costs: CostConfig,
    lot_size: int = LOT_SIZE,
) -> int:
    """在考虑滑点、最低佣金和过户费的前提下，计算当前资金可买入的最大整手股数。"""
    if available_cash <= costs.min_commission or raw_price <= 0:
        return 0

    slip_ratio = costs.slippage_bps / 10000.0
    exec_price = raw_price * (1.0 + slip_ratio)
    approx_rate = 1.0 + costs.buy_commission_rate + costs.transfer_fee_rate
    est_shares = round_down_to_lot(available_cash / (exec_price * approx_rate), lot_size=lot_size)

    while est_shares >= lot_size:
        breakdown = calculate_trade_costs("BUY", raw_price, est_shares, costs)
        if breakdown.gross_amount + breakdown.total_fee <= available_cash + 1e-9:
            return est_shares
        est_shares -= lot_size
    return 0
