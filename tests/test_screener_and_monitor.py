"""自定义条件选股器、自选股持久化、盘中盯盘与买卖信号触发引擎单元测试。"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from monitor.engine import SignalMonitorEngine
from monitor.models import SignalRule, WatchlistItem
from monitor.store import WatchlistStore
from screener.filters import ScreenerCriteria, apply_screener_filters
from screener.mock_market import generate_mock_market_snapshot
from screener.snapshot import MarketSnapshotManager

BJT = timezone(timedelta(hours=8))


def test_screener_multi_condition_filtering_and_sorting():
    df = generate_mock_market_snapshot(tick_salt=0)
    assert len(df) >= 40

    # 1. 仅选创业板 + 科创板，剔除 ST，剔除亏损股（PE<=0），涨幅 >= 2%，量比 >= 1.5
    criteria = ScreenerCriteria(
        boards=["创业板", "科创板"],
        exclude_st=True,
        pct_chg_range=(2.0, 20.0),
        min_amount_yi=15.0,
        min_volume_ratio=1.5,
        exclude_loss_pe=True,
        pe_range=(0.0, 200.0),
        pb_range=(0.0, 30.0),
        sort_by="pct_chg",
        ascending=False,
    )
    res = apply_screener_filters(df, criteria)
    assert not res.empty
    assert set(res["board"]).issubset({"创业板", "科创板"})
    assert (~res["is_st"]).all()
    assert (res["pe_ttm"] > 0).all()
    assert (res["pct_chg"] >= 2.0).all()
    assert (res["volume_ratio"] >= 1.5).all()
    assert (res["amount"] >= 15.0).all()
    # 降序排列校验
    assert res["pct_chg"].is_monotonic_decreasing

    # 2. 关键词与 ST 开关校验
    st_only = apply_screener_filters(
        df,
        ScreenerCriteria(boards=["主板"], exclude_st=False, keyword="ST"),
    )
    assert not st_only.empty
    assert st_only["is_st"].all()

    no_st = apply_screener_filters(
        df,
        ScreenerCriteria(boards=["主板"], exclude_st=True, keyword="ST"),
    )
    assert no_st.empty


def test_watchlist_store_add_remove_and_rule_persistence(tmp_path: Path):
    wl_path = tmp_path / "watchlist.json"
    al_path = tmp_path / "alerts.json"
    store = WatchlistStore(wl_path, al_path, seed_defaults=True)

    initial = store.load_watchlist()
    assert len(initial) >= 3

    # 新增有效股票
    ok, msg = store.add_symbol("600036", name="招商银行", ref_price=38.0)
    assert ok and "600036" in msg
    assert any(it.code == "600036" for it in store.load_watchlist())

    # 重复添加拦截
    ok_dup, _ = store.add_symbol("600036", name="招商银行")
    assert not ok_dup

    # 非法代码拦截
    ok_bad, _ = store.add_symbol("ABC", name="非法")
    assert not ok_bad

    # 更新单票买卖规则并验证持久化
    new_rule = SignalRule(
        enabled=True,
        buy_breakout_price=40.5,
        sell_stop_loss_price=35.0,
        sell_max_drop_pct=4.5,
        note="测试规则",
    )
    assert store.update_rules("600036", new_rule)
    reloaded = {it.code: it for it in store.load_watchlist()}
    assert reloaded["600036"].rules.buy_breakout_price == pytest.approx(40.5)
    assert reloaded["600036"].rules.sell_stop_loss_price == pytest.approx(35.0)
    assert reloaded["600036"].rules.note == "测试规则"

    # 删除股票
    ok_rm, _ = store.remove_symbol("600036")
    assert ok_rm
    assert all(it.code != "600036" for it in store.load_watchlist())


def test_signal_monitor_engine_rules_and_same_minute_dedup():
    engine = SignalMonitorEngine()
    now_t1 = datetime(2026, 12, 23, 10, 15, 10, tzinfo=BJT)
    now_t1_same_min = datetime(2026, 12, 23, 10, 15, 45, tzinfo=BJT)
    now_t2_next_min = datetime(2026, 12, 23, 10, 16, 5, tzinfo=BJT)

    item_buy = WatchlistItem(
        code="300750",
        name="宁德时代",
        added_at="2026-12-23 09:30:00",
        rules=SignalRule(
            enabled=True,
            buy_breakout_price=255.0,
            buy_min_pct_chg=3.0,
            buy_min_volume_ratio=1.5,
            buy_surge_enabled=True,
            buy_surge_pct=3.0,
            buy_surge_vol_ratio=1.5,
        ),
    )
    item_sell = WatchlistItem(
        code="000001",
        name="平安银行",
        added_at="2026-12-23 09:30:00",
        rules=SignalRule(
            enabled=True,
            sell_stop_loss_price=10.50,
            sell_max_drop_pct=3.5,
        ),
    )
    item_paused = WatchlistItem(
        code="600519",
        name="贵州茅台",
        added_at="2026-12-23 09:30:00",
        rules=SignalRule(enabled=False, buy_breakout_price=100.0),
    )

    snap = pd.DataFrame(
        [
            {
                "code": "300750",
                "name": "宁德时代",
                "price": 258.0,
                "pct_chg": 4.2,
                "open": 250.0,
                "high": 259.0,
                "low": 249.0,
                "amount": 85.0,
                "turnover_rate": 0.9,
                "volume_ratio": 1.9,
                "pe_ttm": 21.0,
                "total_mv": 11200.0,
            },
            {
                "code": "000001",
                "name": "平安银行",
                "price": 10.20,
                "pct_chg": -4.1,
                "open": 10.6,
                "high": 10.65,
                "low": 10.15,
                "amount": 16.0,
                "turnover_rate": 0.8,
                "volume_ratio": 1.2,
                "pe_ttm": 5.0,
                "total_mv": 2000.0,
            },
            {
                "code": "600519",
                "name": "贵州茅台",
                "price": 1520.0,
                "pct_chg": 1.0,
                "open": 1510.0,
                "high": 1530.0,
                "low": 1505.0,
                "amount": 40.0,
                "turnover_rate": 0.25,
                "volume_ratio": 1.0,
                "pe_ttm": 22.0,
                "total_mv": 19000.0,
            },
        ]
    )

    # 首次扫描：应同时触发 300750 买入信号和 000001 卖出风控信号，600519 暂停不触发
    ev1, board = engine.scan_watchlist([item_buy, item_sell, item_paused], snap, existing_alerts=[], now=now_t1)
    buy_keys = {e.rule_key for e in ev1 if e.code == "300750" and e.signal_type == "BUY"}
    sell_keys = {e.rule_key for e in ev1 if e.code == "000001" and e.signal_type == "SELL"}
    assert {"buy_breakout_price", "buy_min_pct_chg", "buy_min_volume_ratio", "buy_volume_surge"} == buy_keys
    assert {"sell_stop_loss_price", "sell_max_drop_pct"} == sell_keys
    assert all(e.code != "600519" for e in ev1)
    assert len(board) == 3

    # 同一分钟内再次扫描：应 100% 防重复刷屏，返回 0 条新提醒
    ev_dup, _ = engine.scan_watchlist(
        [item_buy, item_sell, item_paused], snap, existing_alerts=ev1, now=now_t1_same_min
    )
    assert ev_dup == []

    # 进入下一分钟后再次扫描：允许重新产生新提醒
    ev_next, _ = engine.scan_watchlist(
        [item_buy, item_sell, item_paused], snap, existing_alerts=ev1, now=now_t2_next_min
    )
    assert len(ev_next) == len(ev1)


def test_snapshot_manager_offline_fallback(tmp_path: Path):
    mgr = MarketSnapshotManager(tmp_path)
    with patch.object(mgr, "fetch_live_market_snapshot", side_effect=RuntimeError("NO_NETWORK")):
        # 无本地缓存且断网时自动降级为模拟数据
        res_mock = mgr.get_market_snapshot(mode="live", prefer_cache_first=False)
        assert res_mock.status == "模拟"
        assert not res_mock.df.empty

        # 写入缓存后断网应优先回退到缓存
        mgr._save_cache(res_mock.df, updated_at="2026-12-23 15:00:00", source_detail="unit_test_cache")
        res_cache = mgr.get_market_snapshot(mode="live", prefer_cache_first=False)
        assert res_cache.status == "缓存"
        assert len(res_cache.df) == len(res_mock.df)
