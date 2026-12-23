"""自选股盘中盯盘与买卖信号规则数据模型。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Optional


@dataclass
class SignalRule:
    """单只自选股的灵活买卖提醒规则配置（支持全部独立开关/置空）。"""

    enabled: bool = True
    # --- 买入信号条件 ---
    buy_breakout_price: Optional[float] = None  # 股价向上突破设定价（元）
    buy_dip_price: Optional[float] = None  # 股价向下跌破低吸价（元）
    buy_min_pct_chg: Optional[float] = None  # 日内涨幅 >= X%
    buy_min_volume_ratio: Optional[float] = None  # 量比 >= X
    buy_surge_enabled: bool = False  # 放量拉升组合（涨幅 & 量比同时满足）
    buy_surge_pct: float = 3.0  # 放量拉升：涨幅阈值（%）
    buy_surge_vol_ratio: float = 1.8  # 放量拉升：量比阈值

    # --- 卖出 / 风控信号条件 ---
    sell_take_profit_price: Optional[float] = None  # 股价达到止盈价（元）
    sell_stop_loss_price: Optional[float] = None  # 股价跌破止损价（元）
    sell_max_drop_pct: Optional[float] = None  # 日内跌幅 <= -X%（填写正数如 4.0 表示 -4%）

    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Optional[Dict[str, Any]]) -> "SignalRule":
        if not raw:
            return cls()

        def _opt_float(key: str) -> Optional[float]:
            val = raw.get(key)
            if val is None or val == "" or val == 0:
                return None
            return float(val)

        return cls(
            enabled=bool(raw.get("enabled", True)),
            buy_breakout_price=_opt_float("buy_breakout_price"),
            buy_dip_price=_opt_float("buy_dip_price"),
            buy_min_pct_chg=_opt_float("buy_min_pct_chg"),
            buy_min_volume_ratio=_opt_float("buy_min_volume_ratio"),
            buy_surge_enabled=bool(raw.get("buy_surge_enabled", False)),
            buy_surge_pct=float(raw.get("buy_surge_pct", 3.0)),
            buy_surge_vol_ratio=float(raw.get("buy_surge_vol_ratio", 1.8)),
            sell_take_profit_price=_opt_float("sell_take_profit_price"),
            sell_stop_loss_price=_opt_float("sell_stop_loss_price"),
            sell_max_drop_pct=_opt_float("sell_max_drop_pct"),
            note=str(raw.get("note", "")),
        )


@dataclass
class WatchlistItem:
    """单条自选股配置记录。"""

    code: str
    name: str
    added_at: str
    rules: SignalRule = field(default_factory=SignalRule)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "added_at": self.added_at,
            "rules": self.rules.to_dict(),
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "WatchlistItem":
        return cls(
            code=str(raw["code"]).strip().zfill(6),
            name=str(raw.get("name", raw["code"])).strip(),
            added_at=str(raw.get("added_at", "")),
            rules=SignalRule.from_dict(raw.get("rules")),
        )


@dataclass
class AlertEvent:
    """触发后的买卖信号提醒事件。"""

    alert_id: str
    triggered_at: str  # YYYY-MM-DD HH:MM:SS
    minute_key: str  # YYYY-MM-DD HH:MM（同一分钟防重复刷屏键）
    code: str
    name: str
    signal_type: str  # BUY | SELL
    rule_key: str
    trigger_price: float
    pct_chg: float
    volume_ratio: float
    reason: str
    read: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "AlertEvent":
        return cls(
            alert_id=str(raw["alert_id"]),
            triggered_at=str(raw["triggered_at"]),
            minute_key=str(raw["minute_key"]),
            code=str(raw["code"]).strip().zfill(6),
            name=str(raw.get("name", "")),
            signal_type=str(raw["signal_type"]).upper(),
            rule_key=str(raw["rule_key"]),
            trigger_price=float(raw.get("trigger_price", 0.0)),
            pct_chg=float(raw.get("pct_chg", 0.0)),
            volume_ratio=float(raw.get("volume_ratio", 0.0)),
            reason=str(raw.get("reason", "")),
            read=bool(raw.get("read", False)),
        )
