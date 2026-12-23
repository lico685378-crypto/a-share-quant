"""风控提醒通知接口：内置控制台与日志文件输出，预留企业微信/钉钉/邮件扩展接口。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

import pandas as pd


@dataclass(frozen=True)
class RiskAlert:
    """标准化风控事件提醒对象。"""

    date: pd.Timestamp
    level: str  # INFO | WARNING | CRITICAL
    rule: str
    symbol: str
    message: str

    def format_line(self) -> str:
        dt_str = self.date.strftime("%Y-%m-%d")
        sym_str = self.symbol or "PORTFOLIO"
        return f"[{dt_str}] [{self.level:<8}] [{self.rule}] ({sym_str}) {self.message}"


class BaseAlertHandler(ABC):
    """提醒通道抽象基类（后续可扩展钉钉/企业微信/飞书/邮件/Telegram 通知）。"""

    @abstractmethod
    def emit(self, alert: RiskAlert) -> None:
        """发送或记录一条风控提醒。"""


class ConsoleAlertHandler(BaseAlertHandler):
    """控制台提醒处理器。"""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled

    def emit(self, alert: RiskAlert) -> None:
        if self.enabled:
            print(f"[RISK ALERT] {alert.format_line()}")


class FileAlertHandler(BaseAlertHandler):
    """日志文件提醒处理器。"""

    def __init__(self, log_path: str | Path, truncate_on_init: bool = True) -> None:
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        if truncate_on_init:
            self.log_path.write_text("", encoding="utf-8")

    def emit(self, alert: RiskAlert) -> None:
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(alert.format_line() + "\n")


class AlertDispatcher:
    """统一风控提醒分发器，支持挂载多个输出通道并保留历史告警列表。"""

    def __init__(self, handlers: Optional[List[BaseAlertHandler]] = None) -> None:
        self.handlers: List[BaseAlertHandler] = list(handlers or [])
        self.history: List[RiskAlert] = []

    def add_handler(self, handler: BaseAlertHandler) -> None:
        self.handlers.append(handler)

    def notify(
        self,
        date: pd.Timestamp,
        level: str,
        rule: str,
        message: str,
        symbol: str = "PORTFOLIO",
    ) -> RiskAlert:
        alert = RiskAlert(
            date=date,
            level=level.upper(),
            rule=rule,
            symbol=symbol,
            message=message,
        )
        self.history.append(alert)
        for handler in self.handlers:
            handler.emit(alert)
        return alert
