"""AkShare 数据源适配层：支持多接口自动回退与前复权 (qfq) 清洗。"""

from __future__ import annotations

import logging
from typing import Callable, List, Tuple

import pandas as pd

from data.base import BaseDataProvider, clean_ohlcv_df

logger = logging.getLogger(__name__)


def _to_exchange_symbol(symbol: str, is_index: bool = False) -> str:
    """将 6 位数字代码转换为带交易所前缀的代码（如 000001 -> sz000001，000300 -> sh000300）。"""
    code = str(symbol).strip().zfill(6)
    if is_index:
        if code.startswith("399"):
            return f"sz{code}"
        return f"sh{code}"

    if code.startswith(("6", "9")):
        return f"sh{code}"
    if code.startswith(("4", "8")):
        return f"bj{code}"
    return f"sz{code}"


def _compact_date(date_str: str) -> str:
    return pd.Timestamp(date_str).strftime("%Y%m%d")


class AkShareProvider(BaseDataProvider):
    """基于免费开源 AkShare 的 A股前复权日线与指数数据提供器。

    兼容 AkShare 1.20+ 新命名与旧版本命名，并按「腾讯 -> 东方财富 -> 新浪」顺序自动容错回退，
    避免单一上游接口临时限流导致整个流程失败。
    """

    source_name = "akshare"

    def _import_akshare(self):
        try:
            import akshare as ak  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "未安装 akshare，请执行 `pip install akshare` 或在配置中切换 data.source='mock'"
            ) from exc
        return ak

    def _normalize_em_df(self, df: pd.DataFrame, volume_in_lots: bool = True) -> pd.DataFrame:
        rename_map = {
            "日期": "date",
            "开盘": "open",
            "收盘": "close",
            "最高": "high",
            "最低": "low",
            "成交量": "volume",
            "成交额": "amount",
            "涨跌幅": "pct_chg",
        }
        out = df.rename(columns=rename_map).copy()
        if volume_in_lots and "volume" in out.columns:
            # 东方财富个股历史接口成交量单位为“手”（1手=100股），统一换算为“股”
            out["volume"] = pd.to_numeric(out["volume"], errors="coerce") * 100.0
        return clean_ohlcv_df(out)

    def _normalize_en_df(self, df: pd.DataFrame, start_date: str, end_date: str) -> pd.DataFrame:
        out = df.copy()
        if "date" not in out.columns and "日期" in out.columns:
            out = out.rename(columns={"日期": "date"})
        cleaned = clean_ohlcv_df(out)
        if cleaned.empty:
            return cleaned
        mask = (cleaned["date"] >= pd.Timestamp(start_date)) & (
            cleaned["date"] <= pd.Timestamp(end_date)
        )
        return cleaned.loc[mask].reset_index(drop=True)

    def fetch_stock_daily(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        adjust: str = "qfq",
        is_st: bool = False,
    ) -> pd.DataFrame:
        del is_st
        ak = self._import_akshare()
        code = str(symbol).strip().zfill(6)
        ex_symbol = _to_exchange_symbol(code, is_index=False)
        s_compact = _compact_date(start_date)
        e_compact = _compact_date(end_date)

        attempts: List[Tuple[str, Callable[[], pd.DataFrame]]] = []

        # 1. 腾讯接口（稳定性高，成交量单位为股）
        if hasattr(ak, "stock_zh_a_hist_tx"):
            attempts.append(
                (
                    "stock_zh_a_hist_tx",
                    lambda: self._normalize_en_df(
                        ak.stock_zh_a_hist_tx(
                            symbol=ex_symbol,
                            start_date=s_compact,
                            end_date=e_compact,
                            adjust=adjust,
                        ),
                        start_date,
                        end_date,
                    ),
                )
            )

        # 2. 东方财富接口（兼容 1.20+ 的 stock_zh_a_hist_em 与旧版 stock_zh_a_hist）
        em_fn_name = (
            "stock_zh_a_hist_em"
            if hasattr(ak, "stock_zh_a_hist_em")
            else ("stock_zh_a_hist" if hasattr(ak, "stock_zh_a_hist") else None)
        )
        if em_fn_name:
            em_fn = getattr(ak, em_fn_name)
            attempts.append(
                (
                    em_fn_name,
                    lambda fn=em_fn: self._normalize_em_df(
                        fn(
                            symbol=code,
                            period="daily",
                            start_date=s_compact,
                            end_date=e_compact,
                            adjust=adjust,
                        ),
                        volume_in_lots=True,
                    ),
                )
            )

        # 3. 新浪接口回退
        sina_fn_name = (
            "stock_zh_a_hist_sina"
            if hasattr(ak, "stock_zh_a_hist_sina")
            else ("stock_zh_a_daily" if hasattr(ak, "stock_zh_a_daily") else None)
        )
        if sina_fn_name:
            sina_fn = getattr(ak, sina_fn_name)
            attempts.append(
                (
                    sina_fn_name,
                    lambda fn=sina_fn: self._normalize_en_df(
                        fn(
                            symbol=ex_symbol,
                            start_date=s_compact,
                            end_date=e_compact,
                            adjust=adjust,
                        ),
                        start_date,
                        end_date,
                    ),
                )
            )

        errors: List[str] = []
        for name, fetcher in attempts:
            try:
                df = fetcher()
                if df is not None and not df.empty:
                    logger.info("AkShare[%s] 拉取个股 %s 成功，共 %d 行", name, code, len(df))
                    return df
            except Exception as exc:
                errors.append(f"{name}: {type(exc).__name__}({exc})")
                logger.warning("AkShare[%s] 拉取个股 %s 失败: %s", name, code, exc)

        raise RuntimeError(f"AkShare 拉取个股 {code} 失败: " + " | ".join(errors))

    def fetch_index_daily(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
    ) -> pd.DataFrame:
        ak = self._import_akshare()
        code = str(symbol).strip().zfill(6)
        ex_symbol = _to_exchange_symbol(code, is_index=True)
        s_compact = _compact_date(start_date)
        e_compact = _compact_date(end_date)

        attempts: List[Tuple[str, Callable[[], pd.DataFrame]]] = []

        # 1. 腾讯指数日线接口
        if hasattr(ak, "index_zh_daily_tx"):
            attempts.append(
                (
                    "index_zh_daily_tx",
                    lambda: self._normalize_en_df(
                        ak.index_zh_daily_tx(symbol=ex_symbol),
                        start_date,
                        end_date,
                    ),
                )
            )

        # 2. 东方财富指数接口
        em_idx_name = (
            "index_zh_hist_em"
            if hasattr(ak, "index_zh_hist_em")
            else ("index_zh_a_hist" if hasattr(ak, "index_zh_a_hist") else None)
        )
        if em_idx_name:
            em_idx_fn = getattr(ak, em_idx_name)
            attempts.append(
                (
                    em_idx_name,
                    lambda fn=em_idx_fn: self._normalize_em_df(
                        fn(
                            symbol=code,
                            period="daily",
                            start_date=s_compact,
                            end_date=e_compact,
                        ),
                        volume_in_lots=False,
                    ),
                )
            )

        # 3. 新浪指数接口
        sina_idx_name = (
            "index_zh_daily_sina"
            if hasattr(ak, "index_zh_daily_sina")
            else ("stock_zh_index_daily" if hasattr(ak, "stock_zh_index_daily") else None)
        )
        if sina_idx_name:
            sina_idx_fn = getattr(ak, sina_idx_name)
            attempts.append(
                (
                    sina_idx_name,
                    lambda fn=sina_idx_fn: self._normalize_en_df(
                        fn(symbol=ex_symbol),
                        start_date,
                        end_date,
                    ),
                )
            )

        errors: List[str] = []
        for name, fetcher in attempts:
            try:
                df = fetcher()
                if df is not None and not df.empty:
                    logger.info("AkShare[%s] 拉取指数 %s 成功，共 %d 行", name, code, len(df))
                    return df
            except Exception as exc:
                errors.append(f"{name}: {type(exc).__name__}({exc})")
                logger.warning("AkShare[%s] 拉取指数 %s 失败: %s", name, code, exc)

        raise RuntimeError(f"AkShare 拉取指数 {code} 失败: " + " | ".join(errors))
