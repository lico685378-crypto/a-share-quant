"""自定义条件选股器：多维度 A股行情筛选与排序引擎。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Tuple

import pandas as pd

ALL_BOARDS: Tuple[str, ...] = ("主板", "创业板", "科创板", "北交所")

SORT_FIELD_LABELS = {
    "pct_chg": "涨跌幅 (%)",
    "amount": "成交额 (亿元)",
    "volume_ratio": "量比",
    "turnover_rate": "换手率 (%)",
    "pe_ttm": "动态市盈率 (PE)",
    "pb": "市净率 (PB)",
    "total_mv": "总市值 (亿元)",
    "circ_mv": "流通市值 (亿元)",
    "price": "最新价 (元)",
}


@dataclass
class ScreenerCriteria:
    """选股器筛选条件集合。"""

    boards: List[str] = field(default_factory=lambda: list(ALL_BOARDS))
    exclude_st: bool = True
    pct_chg_range: Tuple[float, float] = (-20.0, 20.0)
    min_amount_yi: float = 0.0  # 成交额下限（亿元）
    min_volume_wan_lots: float = 0.0  # 成交量下限（万手）
    turnover_range: Tuple[float, float] = (0.0, 100.0)  # 换手率区间（%）
    min_volume_ratio: float = 0.0  # 量比下限
    total_mv_range: Tuple[float, float] = (0.0, 30000.0)  # 总市值区间（亿元）
    circ_mv_range: Tuple[float, float] = (0.0, 30000.0)  # 流通市值区间（亿元）
    pe_range: Tuple[float, float] = (-500.0, 500.0)  # 动态 PE 区间
    exclude_loss_pe: bool = False  # 剔除亏损股（PE <= 0 或缺失）
    pb_range: Tuple[float, float] = (0.0, 100.0)  # 市净率 PB 区间
    industries: List[str] = field(default_factory=list)  # 行业过滤（空表示全部）
    keyword: str = ""  # 代码 / 名称 / 行业模糊匹配
    sort_by: str = "pct_chg"
    ascending: bool = False


def apply_screener_filters(
    df: pd.DataFrame,
    criteria: ScreenerCriteria,
) -> pd.DataFrame:
    """根据 ScreenerCriteria 对 A股全市场快照执行多条件筛选与排序。"""
    if df is None or df.empty:
        return pd.DataFrame()

    out = df.copy()

    # 1. 板块与 ST 过滤
    if criteria.boards:
        out = out[out["board"].isin(criteria.boards)]
    if criteria.exclude_st and "is_st" in out.columns:
        out = out[~out["is_st"].astype(bool)]

    # 2. 行业过滤
    if criteria.industries and "industry" in out.columns:
        out = out[out["industry"].isin(criteria.industries)]

    # 3. 关键词 / 代码搜索
    kw = criteria.keyword.strip()
    if kw:
        kw_lower = kw.lower()
        code_hit = out["code"].astype(str).str.lower().str.contains(kw_lower, regex=False, na=False)
        name_hit = out["name"].astype(str).str.lower().str.contains(kw_lower, regex=False, na=False)
        ind_hit = (
            out["industry"].astype(str).str.lower().str.contains(kw_lower, regex=False, na=False)
            if "industry" in out.columns
            else pd.Series(False, index=out.index)
        )
        out = out[code_hit | name_hit | ind_hit]

    # 4. 涨跌幅、成交额、成交量、换手率、量比
    low_pct, high_pct = criteria.pct_chg_range
    out = out[out["pct_chg"].between(low_pct, high_pct, inclusive="both")]

    if criteria.min_amount_yi > 0:
        out = out[out["amount"] >= criteria.min_amount_yi]

    if criteria.min_volume_wan_lots > 0:
        out = out[out["volume"] >= criteria.min_volume_wan_lots * 10000.0]

    low_to, high_to = criteria.turnover_range
    if low_to > 0 or high_to < 100.0:
        out = out[out["turnover_rate"].between(low_to, high_to, inclusive="both")]

    if criteria.min_volume_ratio > 0:
        out = out[out["volume_ratio"] >= criteria.min_volume_ratio]

    # 5. 总市值与流通市值（亿元）
    low_tmv, high_tmv = criteria.total_mv_range
    if low_tmv > 0 or high_tmv < 30000.0:
        out = out[out["total_mv"].between(low_tmv, high_tmv, inclusive="both")]

    low_cmv, high_cmv = criteria.circ_mv_range
    if low_cmv > 0 or high_cmv < 30000.0:
        out = out[out["circ_mv"].between(low_cmv, high_cmv, inclusive="both")]

    # 6. 动态市盈率 PE 与市净率 PB
    low_pe, high_pe = criteria.pe_range
    if criteria.exclude_loss_pe:
        out = out[out["pe_ttm"].notna() & (out["pe_ttm"] > 0)]
    if low_pe > -500.0 or high_pe < 500.0 or criteria.exclude_loss_pe:
        effective_low_pe = max(low_pe, 0.0001) if criteria.exclude_loss_pe else low_pe
        out = out[out["pe_ttm"].between(effective_low_pe, high_pe, inclusive="both")]

    low_pb, high_pb = criteria.pb_range
    if low_pb > 0 or high_pb < 100.0:
        out = out[out["pb"].between(low_pb, high_pb, inclusive="both")]

    # 7. 排序
    sort_col = criteria.sort_by if criteria.sort_by in out.columns else "pct_chg"
    out = out.sort_values(by=sort_col, ascending=criteria.ascending, na_position="last")
    return out.reset_index(drop=True)
