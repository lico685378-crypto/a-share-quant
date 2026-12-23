"""回测引擎核心数据结构：委托、成交、持仓、组合快照与回测结果。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

import pandas as pd


@dataclass
class Position:
    """单只股票持仓状态（显式区分可卖股数与 T+1 冻结股数）。"""

    symbol: str
    available_shares: int = 0  # 当日可卖股数（T-1 及之前买入）
    frozen_shares: int = 0  # 当日新买入股数（T+1 冻结，次日开盘前解冻）
    avg_cost: float = 0.0  # 持仓每股成本（含买入费用）
    last_price: float = 0.0  # 最近有效收盘价（停牌日沿用）
    highest_close: float = 0.0  # 持仓期间最高收盘价（用于移动止盈）
    entry_date: Optional[pd.Timestamp] = None

    @property
    def total_shares(self) -> int:
        return self.available_shares + self.frozen_shares

    @property
    def market_value(self) -> float:
        return self.total_shares * self.last_price

    def roll_day_t_plus_1(self) -> None:
        """新交易日开盘前执行 T+1 交收解冻。"""
        if self.frozen_shares > 0:
            self.available_shares += self.frozen_shares
            self.frozen_shares = 0


@dataclass
class Order:
    """待撮合委托（通常在 T 日收盘由策略或风控生成，T+1 日开盘执行）。"""

    signal_date: pd.Timestamp
    symbol: str
    side: str  # BUY | SELL
    target_weight: Optional[float] = None  # 买入时使用目标仓位比例
    shares: Optional[int] = None  # 显式指定股数（卖出全部或部分）
    reason: str = ""
    source: str = "strategy"  # strategy | risk


@dataclass
class TradeRecord:
    """已成交明细记录。"""

    trade_date: pd.Timestamp
    signal_date: pd.Timestamp
    symbol: str
    name: str
    side: str
    shares: int
    raw_price: float
    exec_price: float
    gross_amount: float
    commission: float
    stamp_duty: float
    transfer_fee: float
    total_fee: float
    slippage_cost: float
    net_cash_flow: float
    realized_pnl: float
    realized_return_pct: float
    reason: str
    source: str

    def to_dict(self) -> Dict[str, object]:
        return {
            "trade_date": self.trade_date.strftime("%Y-%m-%d"),
            "signal_date": self.signal_date.strftime("%Y-%m-%d"),
            "symbol": self.symbol,
            "name": self.name,
            "side": self.side,
            "shares": self.shares,
            "raw_price": round(self.raw_price, 4),
            "exec_price": round(self.exec_price, 4),
            "gross_amount": round(self.gross_amount, 2),
            "commission": round(self.commission, 2),
            "stamp_duty": round(self.stamp_duty, 2),
            "transfer_fee": round(self.transfer_fee, 2),
            "total_fee": round(self.total_fee, 2),
            "slippage_cost": round(self.slippage_cost, 2),
            "net_cash_flow": round(self.net_cash_flow, 2),
            "realized_pnl": round(self.realized_pnl, 2),
            "realized_return_pct": round(self.realized_return_pct * 100.0, 2),
            "reason": self.reason,
            "source": self.source,
        }


@dataclass
class RejectedOrder:
    """因 A股规则（T+1/涨跌停/停牌/资金不足/风控熔断）未成交的委托日志。"""

    attempt_date: pd.Timestamp
    signal_date: pd.Timestamp
    symbol: str
    side: str
    reason: str
    detail: str


@dataclass
class PortfolioSnapshot:
    """每日收盘后组合状态快照。"""

    date: pd.Timestamp
    cash: float
    market_value: float
    total_equity: float
    position_ratio: float
    daily_return: float
    cum_return: float
    drawdown: float
    holdings_count: int


@dataclass
class BacktestResult:
    """回测完整输出结果。"""

    equity_curve: pd.DataFrame
    trades: List[TradeRecord]
    rejected_orders: List[RejectedOrder]
    benchmark_curve: pd.DataFrame
    data_source_used: str
    initial_cash: float
    final_equity: float
    metadata: Dict[str, object] = field(default_factory=dict)
    risk_alerts: List[object] = field(default_factory=list)
    prepared_data: Dict[str, pd.DataFrame] = field(default_factory=dict)
    signal_records: List[Dict[str, object]] = field(default_factory=list)

    def trades_df(self) -> pd.DataFrame:
        if not self.trades:
            return pd.DataFrame(
                columns=[
                    "trade_date",
                    "signal_date",
                    "symbol",
                    "name",
                    "side",
                    "shares",
                    "raw_price",
                    "exec_price",
                    "gross_amount",
                    "commission",
                    "stamp_duty",
                    "transfer_fee",
                    "total_fee",
                    "slippage_cost",
                    "net_cash_flow",
                    "realized_pnl",
                    "realized_return_pct",
                    "reason",
                    "source",
                ]
            )
        return pd.DataFrame([t.to_dict() for t in self.trades])

    def rejected_orders_df(self) -> pd.DataFrame:
        if not self.rejected_orders:
            return pd.DataFrame(
                columns=["attempt_date", "signal_date", "symbol", "side", "reason", "detail"]
            )
        return pd.DataFrame(
            [
                {
                    "attempt_date": r.attempt_date.strftime("%Y-%m-%d"),
                    "signal_date": r.signal_date.strftime("%Y-%m-%d"),
                    "symbol": r.symbol,
                    "side": r.side,
                    "reason": r.reason,
                    "detail": r.detail,
                }
                for r in self.rejected_orders
            ]
        )

    def risk_alerts_df(self) -> pd.DataFrame:
        if not self.risk_alerts:
            return pd.DataFrame(columns=["date", "level", "rule", "symbol", "message"])
        return pd.DataFrame(
            [
                {
                    "date": pd.Timestamp(getattr(a, "date")).strftime("%Y-%m-%d"),
                    "level": getattr(a, "level", "INFO"),
                    "rule": getattr(a, "rule", ""),
                    "symbol": getattr(a, "symbol", "PORTFOLIO"),
                    "message": getattr(a, "message", ""),
                }
                for a in self.risk_alerts
            ]
        )

    def signals_df(self) -> pd.DataFrame:
        if not self.signal_records:
            return pd.DataFrame(columns=["signal_date", "symbol", "side", "price", "source", "reason"])
        return pd.DataFrame(self.signal_records)
