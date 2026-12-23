"""盘中盯盘扫描与买卖信号判定引擎（内置同一分钟防重复刷屏机制）。"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Mapping, Optional, Tuple

import pandas as pd

from monitor.models import AlertEvent, SignalRule, WatchlistItem

BEIJING_TZ = timezone(timedelta(hours=8))


def _make_alert_id(code: str, rule_key: str, minute_key: str) -> str:
    raw = f"{code}|{rule_key}|{minute_key}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:12]


def _format_distance_summary(price: float, rules: SignalRule) -> str:
    """计算当前价格与用户设定的关键提醒价（突破/低吸/止盈/止损）的百分比差距。"""
    if price <= 0:
        return "暂无有效价格"
    parts: List[str] = []
    if rules.buy_breakout_price and rules.buy_breakout_price > 0:
        diff = (rules.buy_breakout_price / price - 1.0) * 100.0
        parts.append(
            f"突破买({rules.buy_breakout_price:.2f}): {'已触发' if diff <= 0 else f'差+{diff:.1f}%'}"
        )
    if rules.buy_dip_price and rules.buy_dip_price > 0:
        diff = (rules.buy_dip_price / price - 1.0) * 100.0
        parts.append(
            f"低吸({rules.buy_dip_price:.2f}): {'已触发' if diff >= 0 else f'差{diff:.1f}%'}"
        )
    if rules.sell_take_profit_price and rules.sell_take_profit_price > 0:
        diff = (rules.sell_take_profit_price / price - 1.0) * 100.0
        parts.append(
            f"止盈({rules.sell_take_profit_price:.2f}): {'已触发' if diff <= 0 else f'差+{diff:.1f}%'}"
        )
    if rules.sell_stop_loss_price and rules.sell_stop_loss_price > 0:
        diff = (rules.sell_stop_loss_price / price - 1.0) * 100.0
        parts.append(
            f"止损({rules.sell_stop_loss_price:.2f}): {'已触发' if diff >= 0 else f'差{diff:.1f}%'}"
        )
    return " | ".join(parts) if parts else "未设价格线（仅按涨跌幅/量比监控）"


class SignalMonitorEngine:
    """扫描自选股实时行情并判定全部买入与卖出/风控信号。"""

    def evaluate_item(
        self,
        item: WatchlistItem,
        quote: Mapping[str, object],
        now: Optional[datetime] = None,
    ) -> List[AlertEvent]:
        """针对单只自选股与单条行情快照评估全部规则，返回触发的 AlertEvent 列表。"""
        rules = item.rules
        if not rules.enabled:
            return []

        price = float(quote.get("price", 0.0) or 0.0)
        if price <= 0:
            return []

        pct_chg = float(quote.get("pct_chg", 0.0) or 0.0)
        vol_ratio = float(quote.get("volume_ratio", 0.0) or 0.0)
        name = str(quote.get("name") or item.name or item.code)

        ts = now or datetime.now(BEIJING_TZ)
        triggered_at = ts.strftime("%Y-%m-%d %H:%M:%S")
        minute_key = ts.strftime("%Y-%m-%d %H:%M")

        events: List[AlertEvent] = []

        def _emit(signal_type: str, rule_key: str, reason: str) -> None:
            events.append(
                AlertEvent(
                    alert_id=_make_alert_id(item.code, rule_key, minute_key),
                    triggered_at=triggered_at,
                    minute_key=minute_key,
                    code=item.code,
                    name=name,
                    signal_type=signal_type,
                    rule_key=rule_key,
                    trigger_price=round(price, 2),
                    pct_chg=round(pct_chg, 2),
                    volume_ratio=round(vol_ratio, 2),
                    reason=reason,
                    read=False,
                )
            )

        # --- 一、买入信号判定 ---
        if rules.buy_breakout_price is not None and price >= rules.buy_breakout_price:
            _emit(
                "BUY",
                "buy_breakout_price",
                f"股价 {price:.2f} 向上突破设定买入价 {rules.buy_breakout_price:.2f}",
            )

        if rules.buy_dip_price is not None and price <= rules.buy_dip_price:
            _emit(
                "BUY",
                "buy_dip_price",
                f"股价 {price:.2f} 回落至低吸参考价 {rules.buy_dip_price:.2f} 及以下",
            )

        if rules.buy_min_pct_chg is not None and pct_chg >= rules.buy_min_pct_chg:
            _emit(
                "BUY",
                "buy_min_pct_chg",
                f"日内涨幅 {pct_chg:+.2f}% >= 设定阈值 +{rules.buy_min_pct_chg:.2f}%",
            )

        if rules.buy_min_volume_ratio is not None and vol_ratio >= rules.buy_min_volume_ratio:
            _emit(
                "BUY",
                "buy_min_volume_ratio",
                f"实时量比 {vol_ratio:.2f} >= 设定放量阈值 {rules.buy_min_volume_ratio:.2f}",
            )

        if (
            rules.buy_surge_enabled
            and pct_chg >= rules.buy_surge_pct
            and vol_ratio >= rules.buy_surge_vol_ratio
        ):
            _emit(
                "BUY",
                "buy_volume_surge",
                f"触发放量拉升：涨幅 {pct_chg:+.2f}% >= +{rules.buy_surge_pct:.1f}% 且量比 {vol_ratio:.2f} >= {rules.buy_surge_vol_ratio:.1f}",
            )

        # --- 二、卖出 / 风控信号判定 ---
        if rules.sell_take_profit_price is not None and price >= rules.sell_take_profit_price:
            _emit(
                "SELL",
                "sell_take_profit_price",
                f"股价 {price:.2f} 达到止盈目标价 {rules.sell_take_profit_price:.2f}",
            )

        if rules.sell_stop_loss_price is not None and price <= rules.sell_stop_loss_price:
            _emit(
                "SELL",
                "sell_stop_loss_price",
                f"股价 {price:.2f} 跌破止损价 {rules.sell_stop_loss_price:.2f}（风控提示）",
            )

        if rules.sell_max_drop_pct is not None and pct_chg <= -abs(rules.sell_max_drop_pct):
            _emit(
                "SELL",
                "sell_max_drop_pct",
                f"日内跌幅 {pct_chg:+.2f}% <= 止损跌幅阈值 -{abs(rules.sell_max_drop_pct):.2f}%",
            )

        return events

    def scan_watchlist(
        self,
        watchlist: List[WatchlistItem],
        snapshot_df: pd.DataFrame,
        existing_alerts: Optional[List[AlertEvent]] = None,
        now: Optional[datetime] = None,
    ) -> Tuple[List[AlertEvent], pd.DataFrame]:
        """批量扫描所有自选股，去重生成新提醒并返回盯盘看板 DataFrame。"""
        ts = now or datetime.now(BEIJING_TZ)

        quote_map: Dict[str, Dict[str, object]] = {}
        if snapshot_df is not None and not snapshot_df.empty:
            for rec in snapshot_df.to_dict("records"):
                c = str(rec.get("code", "")).strip().zfill(6)
                quote_map[c] = rec

        # 构建同一分钟防重复刷屏集合：(code, rule_key, minute_key)
        existing_keys = {
            (e.code, e.rule_key, e.minute_key) for e in (existing_alerts or [])
        }

        newly_triggered: List[AlertEvent] = []
        board_rows: List[Dict[str, object]] = []

        for item in watchlist:
            quote = quote_map.get(item.code)
            if quote is None:
                board_rows.append(
                    {
                        "code": item.code,
                        "name": item.name,
                        "price": float("nan"),
                        "pct_chg": float("nan"),
                        "open": float("nan"),
                        "high": float("nan"),
                        "low": float("nan"),
                        "amount": float("nan"),
                        "turnover_rate": float("nan"),
                        "volume_ratio": float("nan"),
                        "pe_ttm": float("nan"),
                        "total_mv": float("nan"),
                        "status": "⚠️ 暂无行情" if item.rules.enabled else "⏸️ 已暂停",
                        "distance": "当前快照中未匹配该代码",
                        "triggered_summary": "",
                    }
                )
                continue

            item_events = self.evaluate_item(item, quote, now=ts)
            for ev in item_events:
                dedup_key = (ev.code, ev.rule_key, ev.minute_key)
                if dedup_key not in existing_keys:
                    existing_keys.add(dedup_key)
                    newly_triggered.append(ev)

            if not item.rules.enabled:
                status_text = "⏸️ 已暂停"
            elif any(e.signal_type == "SELL" for e in item_events) and any(
                e.signal_type == "BUY" for e in item_events
            ):
                status_text = "⚡ 买卖双触发"
            elif any(e.signal_type == "SELL" for e in item_events):
                status_text = "🟢 卖出/风控信号"
            elif any(e.signal_type == "BUY" for e in item_events):
                status_text = "🔴 买入信号"
            else:
                status_text = "👀 监控中"

            price = float(quote.get("price", 0.0) or 0.0)
            board_rows.append(
                {
                    "code": item.code,
                    "name": str(quote.get("name") or item.name),
                    "price": round(price, 2),
                    "pct_chg": round(float(quote.get("pct_chg", 0.0) or 0.0), 2),
                    "open": round(float(quote.get("open", 0.0) or 0.0), 2),
                    "high": round(float(quote.get("high", 0.0) or 0.0), 2),
                    "low": round(float(quote.get("low", 0.0) or 0.0), 2),
                    "amount": round(float(quote.get("amount", 0.0) or 0.0), 2),
                    "turnover_rate": round(float(quote.get("turnover_rate", 0.0) or 0.0), 2),
                    "volume_ratio": round(float(quote.get("volume_ratio", 0.0) or 0.0), 2),
                    "pe_ttm": round(float(quote.get("pe_ttm", 0.0) or 0.0), 2),
                    "total_mv": round(float(quote.get("total_mv", 0.0) or 0.0), 2),
                    "status": status_text,
                    "distance": _format_distance_summary(price, item.rules),
                    "triggered_summary": "；".join(e.reason for e in item_events),
                }
            )

        return newly_triggered, pd.DataFrame(board_rows)
