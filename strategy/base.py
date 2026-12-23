"""策略抽象基类、信号对象与策略注册表。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Type

import pandas as pd

from backtest.models import Position


@dataclass
class Signal:
    """策略在 T 日收盘生成的交易信号（由引擎安排在 T+1 日开盘撮合）。"""

    date: pd.Timestamp
    symbol: str
    action: str  # BUY | SELL | HOLD
    strength: float = 1.0
    target_weight: Optional[float] = None
    reason: str = ""


class BaseStrategy(ABC):
    """所有量化策略的统一基类，便于后续扩展多因子、趋势跟踪或网格策略。"""

    name: str = "base"

    def __init__(self, params: Optional[Dict[str, Any]] = None) -> None:
        self.params: Dict[str, Any] = dict(params or {})

    def prepare_data(self, market_data: Dict[str, pd.DataFrame]) -> Dict[str, pd.DataFrame]:
        """预计算技术指标或因子列。

        严格约束：所有指标必须为因果计算（仅使用 <= T 日历史数据，严禁使用 shift(-k) 等未来信息）。
        """
        return market_data

    @abstractmethod
    def generate_signals(
        self,
        current_date: pd.Timestamp,
        history: Dict[str, pd.DataFrame],
        positions: Dict[str, Position],
        cash: float,
        total_equity: float,
    ) -> List[Signal]:
        """在 current_date（T 日）收盘后，仅基于截止 T 日的历史数据生成信号。"""


STRATEGY_REGISTRY: Dict[str, Type[BaseStrategy]] = {}


def register_strategy(name: str) -> Callable[[Type[BaseStrategy]], Type[BaseStrategy]]:
    """策略注册装饰器。"""

    def decorator(cls: Type[BaseStrategy]) -> Type[BaseStrategy]:
        cls.name = name
        STRATEGY_REGISTRY[name] = cls
        return cls

    return decorator


def create_strategy(name: str, params: Optional[Dict[str, Any]] = None) -> BaseStrategy:
    """根据配置中的策略名称实例化对应策略。"""
    if name not in STRATEGY_REGISTRY:
        available = ", ".join(sorted(STRATEGY_REGISTRY.keys()))
        raise ValueError(f"未注册的策略 '{name}'，当前可用策略: [{available}]")
    return STRATEGY_REGISTRY[name](params=params)
