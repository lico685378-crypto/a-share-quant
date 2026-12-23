"""自选股与信号提醒本地 JSON 持久化存储（storage/watchlist.json & storage/signal_alerts.json）。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

from monitor.models import AlertEvent, SignalRule, WatchlistItem

BEIJING_TZ = timezone(timedelta(hours=8))
MAX_STORED_ALERTS = 300


def _now_str() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _default_watchlist() -> List[WatchlistItem]:
    """初次打开系统时预置的 5 只常见 A股样例自选股及默认买卖提醒规则。"""
    now = _now_str()
    return [
        WatchlistItem(
            code="000001",
            name="平安银行",
            added_at=now,
            rules=SignalRule(
                enabled=True,
                buy_breakout_price=11.80,
                buy_dip_price=10.60,
                buy_min_pct_chg=3.0,
                buy_min_volume_ratio=1.6,
                sell_take_profit_price=12.60,
                sell_stop_loss_price=10.20,
                sell_max_drop_pct=3.5,
                note="主板蓝筹示例：突破 11.80 关注，跌破 10.20 止损",
            ),
        ),
        WatchlistItem(
            code="600519",
            name="贵州茅台",
            added_at=now,
            rules=SignalRule(
                enabled=True,
                buy_breakout_price=1560.00,
                buy_dip_price=1450.00,
                buy_min_pct_chg=2.5,
                sell_take_profit_price=1680.00,
                sell_stop_loss_price=1410.00,
                sell_max_drop_pct=3.0,
                note="白酒核心权重：回踩 1450 低吸观察",
            ),
        ),
        WatchlistItem(
            code="300750",
            name="宁德时代",
            added_at=now,
            rules=SignalRule(
                enabled=True,
                buy_breakout_price=255.00,
                buy_dip_price=235.00,
                buy_surge_enabled=True,
                buy_surge_pct=3.0,
                buy_surge_vol_ratio=1.5,
                sell_take_profit_price=285.00,
                sell_stop_loss_price=228.00,
                sell_max_drop_pct=4.5,
                note="创业板新能源龙头：关注放量拉升突破信号",
            ),
        ),
        WatchlistItem(
            code="002594",
            name="比亚迪",
            added_at=now,
            rules=SignalRule(
                enabled=True,
                buy_breakout_price=292.00,
                buy_dip_price=268.00,
                buy_min_volume_ratio=1.8,
                sell_take_profit_price=318.00,
                sell_stop_loss_price=258.00,
                sell_max_drop_pct=4.0,
                note="新能源汽车核心标的",
            ),
        ),
        WatchlistItem(
            code="688981",
            name="中芯国际",
            added_at=now,
            rules=SignalRule(
                enabled=True,
                buy_breakout_price=91.50,
                buy_dip_price=82.00,
                buy_surge_enabled=True,
                buy_surge_pct=4.0,
                buy_surge_vol_ratio=1.8,
                sell_take_profit_price=105.00,
                sell_stop_loss_price=78.00,
                sell_max_drop_pct=5.0,
                note="科创板半导体弹性标的（±20% 涨跌幅）",
            ),
        ),
    ]


class WatchlistStore:
    """负责自选股列表、个股提醒规则及历史提醒事件的 JSON 读写。"""

    def __init__(
        self,
        watchlist_path: str | Path,
        alerts_path: Optional[str | Path] = None,
        seed_defaults: bool = True,
    ) -> None:
        self.watchlist_path = Path(watchlist_path)
        self.alerts_path = (
            Path(alerts_path)
            if alerts_path is not None
            else self.watchlist_path.parent / "signal_alerts.json"
        )
        self.watchlist_path.parent.mkdir(parents=True, exist_ok=True)
        self.alerts_path.parent.mkdir(parents=True, exist_ok=True)
        if seed_defaults and not self.watchlist_path.exists():
            self.save_watchlist(_default_watchlist())

    @staticmethod
    def _atomic_write_json(path: Path, payload: object) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    def load_watchlist(self) -> List[WatchlistItem]:
        if not self.watchlist_path.exists():
            return []
        try:
            raw = json.loads(self.watchlist_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        if not isinstance(raw, list):
            return []
        items: List[WatchlistItem] = []
        seen = set()
        for entry in raw:
            if not isinstance(entry, dict) or "code" not in entry:
                continue
            item = WatchlistItem.from_dict(entry)
            if item.code not in seen:
                seen.add(item.code)
                items.append(item)
        return items

    def save_watchlist(self, items: List[WatchlistItem]) -> None:
        self._atomic_write_json(self.watchlist_path, [it.to_dict() for it in items])

    def add_symbol(
        self,
        code: str,
        name: str = "",
        ref_price: Optional[float] = None,
        rules: Optional[SignalRule] = None,
    ) -> tuple[bool, str]:
        """新增自选股；若传入参考价且未指定规则，自动预填合理的突破/止损/止盈参考值。"""
        norm = str(code).strip().zfill(6)
        if not norm.isdigit() or len(norm) != 6:
            return False, f"无效的 6 位 A股代码：{code}"

        items = self.load_watchlist()
        if any(it.code == norm for it in items):
            return False, f"{norm} 已在自选股列表中。"

        if rules is None:
            if ref_price and ref_price > 0:
                rules = SignalRule(
                    enabled=True,
                    buy_breakout_price=round(ref_price * 1.03, 2),
                    buy_dip_price=round(ref_price * 0.95, 2),
                    buy_min_pct_chg=3.0,
                    sell_take_profit_price=round(ref_price * 1.10, 2),
                    sell_stop_loss_price=round(ref_price * 0.93, 2),
                    sell_max_drop_pct=4.0,
                )
            else:
                rules = SignalRule(enabled=True, buy_min_pct_chg=3.0, sell_max_drop_pct=4.0)

        items.append(
            WatchlistItem(
                code=norm,
                name=name.strip() or norm,
                added_at=_now_str(),
                rules=rules,
            )
        )
        self.save_watchlist(items)
        return True, f"已将 {norm} {name or ''} 加入自选股。"

    def remove_symbol(self, code: str) -> tuple[bool, str]:
        norm = str(code).strip().zfill(6)
        items = self.load_watchlist()
        new_items = [it for it in items if it.code != norm]
        if len(new_items) == len(items):
            return False, f"自选股中未找到 {norm}。"
        self.save_watchlist(new_items)
        return True, f"已从自选股移除 {norm}。"

    def update_rules(self, code: str, rules: SignalRule, name: Optional[str] = None) -> bool:
        norm = str(code).strip().zfill(6)
        items = self.load_watchlist()
        updated = False
        for it in items:
            if it.code == norm:
                it.rules = rules
                if name:
                    it.name = name
                updated = True
                break
        if updated:
            self.save_watchlist(items)
        return updated

    def load_alerts(self) -> List[AlertEvent]:
        if not self.alerts_path.exists():
            return []
        try:
            raw = json.loads(self.alerts_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        if not isinstance(raw, list):
            return []
        events = [AlertEvent.from_dict(x) for x in raw if isinstance(x, dict) and "alert_id" in x]
        events.sort(key=lambda e: e.triggered_at, reverse=True)
        return events

    def save_alerts(self, events: List[AlertEvent]) -> None:
        sorted_events = sorted(events, key=lambda e: e.triggered_at, reverse=True)[:MAX_STORED_ALERTS]
        self._atomic_write_json(self.alerts_path, [e.to_dict() for e in sorted_events])

    def append_alerts(self, new_events: List[AlertEvent]) -> List[AlertEvent]:
        existing = self.load_alerts()
        if not new_events:
            return existing
        merged = new_events + existing
        self.save_alerts(merged)
        return self.load_alerts()

    def mark_all_read(self) -> List[AlertEvent]:
        events = self.load_alerts()
        for ev in events:
            ev.read = True
        self.save_alerts(events)
        return events

    def clear_alerts(self) -> None:
        self.save_alerts([])
