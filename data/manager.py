"""统一数据管理门面：整合 AkShare、模拟数据源与 SQLite 增量缓存。"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Dict, List, Optional, Tuple

import pandas as pd

from config.loader import SymbolSpec, SystemConfig
from data.akshare_provider import AkShareProvider
from data.base import BaseDataProvider
from data.mock_provider import MockDataProvider
from data.storage import SQLiteMarketStore

logger = logging.getLogger(__name__)


@dataclass
class UpdateStats:
    """单次数据更新统计结果。"""

    symbol: str
    asset_type: str
    source_used: str
    fetched_ranges: List[Tuple[str, str]]
    rows_written: int
    total_cached_rows: int


class DataManager:
    """统一行情数据接口，负责本地缓存命中检查、增量补齐与数据源自动降级。"""

    def __init__(
        self,
        config: SystemConfig,
        store: Optional[SQLiteMarketStore] = None,
        akshare_provider: Optional[BaseDataProvider] = None,
        mock_provider: Optional[BaseDataProvider] = None,
    ) -> None:
        self.config = config
        self.store = store or SQLiteMarketStore(config.data.resolved_db_path(config.base_dir))
        self.akshare_provider = akshare_provider or AkShareProvider()
        self.mock_provider = mock_provider or MockDataProvider(seed=config.data.mock_seed)

    def _compute_missing_ranges(
        self,
        req_start: str,
        req_end: str,
        cached_min: Optional[str],
        cached_max: Optional[str],
        force_refresh: bool = False,
    ) -> List[Tuple[str, str]]:
        """计算相对本地缓存缺失的时间区间，实现增量更新、避免重复拉取。

        注：前复权（qfq）数据在标的经历新除权除息后历史复权因子会微调；
        日常增量补齐仅拉取缺失日期区间，若需全量重对齐复权因子，可传入 force_refresh=True。
        """
        s_ts = pd.Timestamp(req_start)
        e_ts = pd.Timestamp(req_end)
        if s_ts > e_ts:
            return []

        if force_refresh or cached_min is None or cached_max is None:
            return [(s_ts.strftime("%Y-%m-%d"), e_ts.strftime("%Y-%m-%d"))]

        c_min = pd.Timestamp(cached_min)
        c_max = pd.Timestamp(cached_max)
        missing: List[Tuple[str, str]] = []

        # 允许首尾最多 5 个自然日缓冲（处理周末/节假日边界导致请求首尾并非交易日的情况）
        if s_ts < c_min - timedelta(days=5):
            left_end = c_min - timedelta(days=1)
            if s_ts <= left_end:
                missing.append((s_ts.strftime("%Y-%m-%d"), left_end.strftime("%Y-%m-%d")))

        if e_ts > c_max + timedelta(days=5):
            right_start = c_max + timedelta(days=1)
            if right_start <= e_ts:
                missing.append((right_start.strftime("%Y-%m-%d"), e_ts.strftime("%Y-%m-%d")))

        return missing

    def _sync_single(
        self,
        symbol: str,
        asset_type: str,
        start_date: str,
        end_date: str,
        provider: BaseDataProvider,
        adjust: str,
        is_st: bool = False,
        force_refresh: bool = False,
    ) -> UpdateStats:
        source_name = provider.source_name
        if force_refresh:
            self.store.delete_bars(symbol, asset_type, adjust, source_name)

        c_min, c_max = self.store.get_date_bounds(symbol, asset_type, adjust, source_name)
        missing_ranges = self._compute_missing_ranges(
            start_date, end_date, c_min, c_max, force_refresh=force_refresh
        )

        written = 0
        for r_start, r_end in missing_ranges:
            if asset_type == "stock":
                df = provider.fetch_stock_daily(
                    symbol=symbol,
                    start_date=r_start,
                    end_date=r_end,
                    adjust=adjust,
                    is_st=is_st,
                )
            else:
                df = provider.fetch_index_daily(
                    symbol=symbol,
                    start_date=r_start,
                    end_date=r_end,
                )
            written += self.store.save_bars(symbol, asset_type, adjust, source_name, df)

        total_rows = self.store.count_rows(symbol, asset_type, adjust, source_name)
        return UpdateStats(
            symbol=symbol,
            asset_type=asset_type,
            source_used=source_name,
            fetched_ranges=missing_ranges,
            rows_written=written,
            total_cached_rows=total_rows,
        )

    def _with_warmup_start(self, start_date: str, warmup_calendar_days: int = 90) -> str:
        """在回测起始日前额外预留预热自然日，确保慢速均线与量能指标在回测首日即有效。"""
        s = pd.Timestamp(start_date) - timedelta(days=warmup_calendar_days)
        return s.strftime("%Y-%m-%d")

    def has_usable_cache(
        self,
        source: str,
        start_date: str,
        end_date: str,
    ) -> bool:
        """检查本地 SQLite 是否已缓存全部所选标的与基准在指定区间内的有效数据。"""
        for spec in self.config.symbols:
            df = self.store.load_bars(
                symbol=spec.code,
                asset_type="stock",
                adjust=self.config.data.adjust,
                source=source,
                start_date=start_date,
                end_date=end_date,
            )
            if df.empty:
                return False
        bench_df = self.store.load_bars(
            symbol=self.config.benchmark.code,
            asset_type="index",
            adjust="none",
            source=source,
            start_date=start_date,
            end_date=end_date,
        )
        return not bench_df.empty

    def update_all(
        self,
        source_override: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        force_refresh: bool = False,
        warmup_calendar_days: int = 90,
    ) -> Tuple[str, List[UpdateStats]]:
        """更新配置中全部标的与基准指数的本地 SQLite 缓存，支持增量更新与自动降级。"""
        self.last_notice: str = ""
        mode = source_override or self.config.data.source
        raw_start = start_date or min(self.config.data.start_date, self.config.backtest.start_date)
        fetch_start = self._with_warmup_start(raw_start, warmup_calendar_days=warmup_calendar_days)
        fetch_end = end_date or max(self.config.data.end_date, self.config.backtest.end_date)
        adjust = self.config.data.adjust

        def _run_with_provider(provider: BaseDataProvider) -> List[UpdateStats]:
            stats: List[UpdateStats] = []
            for spec in self.config.symbols:
                stats.append(
                    self._sync_single(
                        symbol=spec.code,
                        asset_type="stock",
                        start_date=fetch_start,
                        end_date=fetch_end,
                        provider=provider,
                        adjust=adjust,
                        is_st=spec.is_st,
                        force_refresh=force_refresh,
                    )
                )
            stats.append(
                self._sync_single(
                    symbol=self.config.benchmark.code,
                    asset_type="index",
                    start_date=fetch_start,
                    end_date=fetch_end,
                    provider=provider,
                    adjust="none",
                    force_refresh=force_refresh,
                )
            )
            return stats

        if mode == "mock":
            return "mock", _run_with_provider(self.mock_provider)

        if mode == "akshare":
            return "akshare", _run_with_provider(self.akshare_provider)

        # auto 模式：优先 akshare（若本地已有完整缓存则零网络请求）；
        # 若增量抓取超时或限流，优先回退到仓库自带的本地 akshare 缓存，最后才降级为 mock。
        try:
            stats = _run_with_provider(self.akshare_provider)
            return "akshare", stats
        except Exception as exc:
            logger.warning("AkShare 在 auto 模式下实时拉取失败（%s），尝试回退本地缓存。", exc)
            if not force_refresh and self.has_usable_cache("akshare", fetch_start, fetch_end):
                self.last_notice = (
                    "当前实时行情接口超时或限流，已自动使用仓库自带的本地 AkShare 历史缓存数据继续回测。"
                )
                cached_stats = [
                    UpdateStats(
                        symbol=spec.code,
                        asset_type="stock",
                        source_used="akshare",
                        fetched_ranges=[],
                        rows_written=0,
                        total_cached_rows=self.store.count_rows(
                            spec.code, "stock", adjust, "akshare"
                        ),
                    )
                    for spec in self.config.symbols
                ]
                cached_stats.append(
                    UpdateStats(
                        symbol=self.config.benchmark.code,
                        asset_type="index",
                        source_used="akshare",
                        fetched_ranges=[],
                        rows_written=0,
                        total_cached_rows=self.store.count_rows(
                            self.config.benchmark.code, "index", "none", "akshare"
                        ),
                    )
                )
                return "akshare", cached_stats

            self.last_notice = (
                "实时行情接口暂时不可用且本地缺少所选标的缓存，已自动降级为内置模拟 A股数据以保证界面正常运行。"
            )
            stats = _run_with_provider(self.mock_provider)
            return "mock", stats

    def load_market_data(
        self,
        source_override: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        auto_update: bool = True,
        force_refresh: bool = False,
        warmup_calendar_days: int = 90,
    ) -> Tuple[str, Dict[str, pd.DataFrame], pd.DataFrame]:
        """统一读取回测所需的个股日线字典与沪深300基准日线 DataFrame。"""
        self.last_notice = ""
        bt_start = start_date or self.config.backtest.start_date
        bt_end = end_date or self.config.backtest.end_date
        load_start = self._with_warmup_start(bt_start, warmup_calendar_days=warmup_calendar_days)
        mode = source_override or self.config.data.source

        if auto_update:
            try:
                source_used, _ = self.update_all(
                    source_override=mode,
                    start_date=bt_start,
                    end_date=bt_end,
                    force_refresh=force_refresh,
                    warmup_calendar_days=warmup_calendar_days,
                )
            except Exception as exc:
                # 即使处于强制 akshare 模式，若本地已有缓存也优先友好降级而非白屏
                if mode == "akshare" and self.has_usable_cache("akshare", load_start, bt_end):
                    logger.warning("AkShare 在线更新失败（%s），回退至本地缓存。", exc)
                    self.last_notice = (
                        "AkShare 实时接口连接超时或被限流，已自动改用仓库内置的本地缓存数据展示结果。"
                    )
                    source_used = "akshare"
                else:
                    raise
        else:
            if mode == "auto":
                if self.has_usable_cache("akshare", load_start, bt_end):
                    source_used = "akshare"
                else:
                    source_used = "mock"
            else:
                source_used = mode

        stock_data: Dict[str, pd.DataFrame] = {}
        for spec in self.config.symbols:
            df = self.store.load_bars(
                symbol=spec.code,
                asset_type="stock",
                adjust=self.config.data.adjust,
                source=source_used,
                start_date=load_start,
                end_date=bt_end,
            )
            if df.empty:
                raise RuntimeError(
                    f"本地缓存中缺少标的 {spec.code} (source={source_used}) 的数据，请先运行 update 命令。"
                )
            stock_data[spec.code] = df

        benchmark_df = self.store.load_bars(
            symbol=self.config.benchmark.code,
            asset_type="index",
            adjust="none",
            source=source_used,
            start_date=load_start,
            end_date=bt_end,
        )
        if benchmark_df.empty:
            raise RuntimeError(
                f"本地缓存中缺少基准指数 {self.config.benchmark.code} (source={source_used}) 的数据。"
            )

        return source_used, stock_data, benchmark_df

    def get_symbol_spec(self, symbol: str) -> SymbolSpec:
        return self.config.symbol_map.get(symbol, SymbolSpec(code=symbol))
