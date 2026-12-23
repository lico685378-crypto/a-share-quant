"""内置模拟 A股全市场行情快照生成器（海外限流/断网时兜底，支持盘中轻幅波动仿真）。"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone, timedelta
from typing import List, Tuple

import numpy as np
import pandas as pd

from backtest.rules import get_board_type

BEIJING_TZ = timezone(timedelta(hours=8))

BOARD_LABEL_MAP = {
    "MAIN": "主板",
    "CHINEXT": "创业板",
    "STAR": "科创板",
    "BSE": "北交所",
    "ST": "主板",
}

# 代表性 A股全板块样例池（涵盖主板、创业板、科创板、北交所及 ST，共 45 只，参数贴近真实量级）
# (code, name, industry, is_st, base_price, base_pct, amount_yi, turnover, vol_ratio, pe, pb, total_mv_yi, circ_ratio)
_SAMPLE_UNIVERSE: List[Tuple[str, str, str, bool, float, float, float, float, float, float, float, float, float]] = [
    ("000001", "平安银行", "银行", False, 11.42, 1.87, 18.6, 0.86, 1.35, 5.1, 0.52, 2216.0, 1.00),
    ("600519", "贵州茅台", "白酒", False, 1528.00, 1.24, 48.2, 0.25, 1.18, 22.8, 8.40, 19194.0, 1.00),
    ("300750", "宁德时代", "电池新能源", False, 256.80, 3.62, 86.5, 0.81, 1.72, 21.6, 4.95, 11308.0, 0.89),
    ("002594", "比亚迪", "新能源汽车", False, 286.50, 2.45, 52.3, 1.05, 1.48, 23.4, 5.60, 8335.0, 0.62),
    ("688981", "中芯国际", "半导体", False, 92.40, 4.88, 95.4, 5.20, 2.15, 118.5, 4.85, 7365.0, 0.25),
    ("600036", "招商银行", "银行", False, 38.65, 0.94, 24.5, 0.31, 1.06, 6.6, 0.98, 9747.0, 0.82),
    ("000858", "五粮液", "白酒", False, 146.20, -0.68, 21.8, 0.38, 0.89, 17.5, 4.10, 5675.0, 1.00),
    ("601318", "中国平安", "保险", False, 54.80, 1.52, 36.2, 0.61, 1.28, 7.9, 1.08, 9979.0, 0.59),
    ("000333", "美的集团", "家用电器", False, 73.50, 0.82, 19.4, 0.39, 0.96, 14.2, 2.95, 5624.0, 0.91),
    ("600900", "长江电力", "电力公用", False, 29.40, 0.34, 15.1, 0.21, 0.82, 21.5, 3.40, 7193.0, 0.98),
    ("601899", "紫金矿业", "有色金属", False, 16.85, 2.31, 31.4, 0.91, 1.42, 13.8, 3.55, 4478.0, 0.77),
    ("600276", "恒瑞医药", "医药生物", False, 48.20, 1.15, 22.9, 0.75, 1.21, 49.6, 7.12, 3074.0, 1.00),
    ("300059", "东方财富", "互联网金融", False, 24.65, 5.12, 118.4, 3.65, 2.38, 41.2, 5.10, 3891.0, 0.84),
    ("300308", "中际旭创", "算力光模块", False, 136.40, 6.24, 68.7, 4.52, 2.45, 29.8, 9.20, 1529.0, 0.99),
    ("300502", "新易盛", "算力光模块", False, 118.90, 4.75, 46.2, 6.18, 2.04, 34.5, 11.40, 843.0, 0.88),
    ("300760", "迈瑞医疗", "医疗器械", False, 268.30, -1.12, 14.8, 0.45, 0.85, 24.1, 8.85, 3253.0, 1.00),
    ("300124", "汇川技术", "工业自动化", False, 59.80, 2.18, 20.4, 1.44, 1.32, 31.2, 6.20, 1602.0, 0.88),
    ("300274", "阳光电源", "光伏储能", False, 78.90, -2.35, 29.6, 2.42, 1.15, 15.6, 4.75, 1635.0, 0.76),
    ("300418", "昆仑万维", "人工智能", False, 41.50, 7.42, 42.8, 8.45, 2.86, -42.5, 3.20, 511.0, 0.99),
    ("300033", "同花顺", "互联网金融", False, 276.00, 4.15, 58.3, 7.82, 1.94, 98.4, 21.50, 1484.0, 0.51),
    ("688256", "寒武纪", "人工智能芯片", False, 582.00, 8.65, 76.4, 3.14, 2.68, -285.0, 42.80, 2429.0, 1.00),
    ("688041", "海光信息", "半导体", False, 138.20, 3.92, 44.5, 3.85, 1.88, 162.0, 16.40, 3212.0, 0.38),
    ("688111", "金山办公", "国产软件", False, 304.50, 2.68, 27.6, 1.96, 1.54, 92.5, 13.10, 1408.0, 1.00),
    ("688012", "中微公司", "半导体设备", False, 198.40, 3.15, 25.2, 2.04, 1.62, 68.4, 6.75, 1234.0, 1.00),
    ("688271", "联影医疗", "医疗器械", False, 126.50, -0.95, 7.8, 0.92, 0.78, 52.3, 5.40, 1042.0, 0.67),
    ("688008", "澜起科技", "半导体", False, 67.80, 2.41, 21.5, 2.78, 1.45, 56.2, 7.20, 776.0, 1.00),
    ("688599", "天合光能", "光伏储能", False, 21.30, -3.18, 11.4, 2.46, 1.08, -18.4, 1.65, 464.0, 1.00),
    ("600030", "中信证券", "证券", False, 29.85, 3.25, 64.8, 1.78, 1.95, 21.4, 1.62, 4424.0, 0.82),
    ("601138", "工业富联", "消费电子AI", False, 23.40, 2.85, 38.9, 0.84, 1.52, 19.6, 3.15, 4648.0, 1.00),
    ("002475", "立讯精密", "消费电子", False, 41.20, 1.95, 31.2, 1.06, 1.36, 22.8, 4.65, 2979.0, 0.99),
    ("002230", "科大讯飞", "人工智能", False, 52.60, 4.32, 49.5, 4.35, 2.12, 185.0, 7.10, 1216.0, 0.94),
    ("002371", "北方华创", "半导体设备", False, 412.50, 3.44, 34.8, 1.59, 1.68, 38.6, 7.85, 2201.0, 0.99),
    ("600588", "用友网络", "国产软件", False, 11.85, -1.82, 8.9, 2.21, 0.92, -31.5, 4.10, 405.0, 0.99),
    ("601988", "中国银行", "银行", False, 5.18, 0.58, 14.2, 0.13, 0.95, 6.4, 0.64, 15249.0, 0.72),
    ("600028", "中国石化", "石油石化", False, 6.42, -0.31, 9.8, 0.16, 0.76, 12.1, 0.95, 7815.0, 0.78),
    ("601012", "隆基绿能", "光伏储能", False, 17.65, -2.75, 24.3, 1.81, 1.24, -14.2, 2.05, 1338.0, 1.00),
    ("600893", "航发动力", "国防军工", False, 42.10, 1.68, 13.6, 1.21, 1.31, 78.2, 2.85, 1122.0, 1.00),
    ("000063", "中兴通讯", "通信设备", False, 34.90, 3.12, 41.2, 2.94, 1.76, 17.2, 2.38, 1669.0, 0.84),
    ("603259", "药明康德", "医药生物", False, 56.40, -1.45, 18.7, 1.32, 0.94, 16.8, 2.88, 1638.0, 0.86),
    ("835185", "贝特瑞", "北交所新能源", False, 24.80, 4.65, 5.4, 1.98, 1.85, 18.4, 2.32, 277.0, 0.98),
    ("832982", "锦波生物", "北交所医药", False, 238.50, 5.82, 4.2, 3.72, 2.15, 36.2, 16.80, 211.0, 0.48),
    ("430047", "诺思兰德", "北交所医药", False, 14.90, -2.10, 1.3, 4.95, 1.12, -55.0, 11.20, 41.0, 0.65),
    ("830799", "艾融软件", "北交所软件", False, 56.20, 9.45, 9.6, 14.80, 3.25, 148.0, 29.40, 118.0, 0.56),
    ("000620", "ST新联", "地产建筑", True, 1.86, -4.62, 0.9, 1.68, 1.42, -8.5, 2.45, 109.0, 0.92),
    ("600221", "ST海航", "航空运输", True, 1.54, 4.76, 4.6, 0.72, 2.08, 28.4, 18.50, 665.0, 0.96),
]


def _classify_board_cn(code: str) -> str:
    board = get_board_type(code, is_st=False)
    return BOARD_LABEL_MAP.get(board, "主板")


def generate_mock_market_snapshot(
    tick_salt: int = 0,
    now: datetime | None = None,
) -> pd.DataFrame:
    """生成高仿真的 A股全市场实时行情快照 DataFrame。

    当 tick_salt 变化时（例如盘中定时自动刷新），对价格/量比/成交额施加合理微幅波动，
    便于离线或云端限流环境下完整演示实时盯盘与信号触发。
    """
    ts = now or datetime.now(BEIJING_TZ)
    records = []

    for (
        code,
        name,
        industry,
        is_st,
        base_price,
        base_pct,
        amount_yi,
        turnover,
        vol_ratio,
        pe,
        pb,
        total_mv_yi,
        circ_ratio,
    ) in _SAMPLE_UNIVERSE:
        seed_int = int(hashlib.md5(f"{code}:{tick_salt}".encode("utf-8")).hexdigest()[:8], 16)
        rng = np.random.default_rng(seed_int)

        # 轻微盘中波动（首次 tick_salt=0 保持基准值，后续刷新微幅变动）
        if tick_salt == 0:
            pct_jitter = 0.0
            vol_jitter = 0.0
        else:
            pct_jitter = float(rng.normal(0.0, 0.45))
            vol_jitter = float(rng.normal(0.05, 0.18))

        limit_pct = 5.0 if is_st else (30.0 if _classify_board_cn(code) == "北交所" else (20.0 if _classify_board_cn(code) in {"创业板", "科创板"} else 10.0))
        pct_chg = float(np.clip(base_pct + pct_jitter, -limit_pct, limit_pct))

        prev_close = round(base_price / (1.0 + base_pct / 100.0), 2)
        price = round(prev_close * (1.0 + pct_chg / 100.0), 2)
        change = round(price - prev_close, 2)
        open_p = round(prev_close * (1.0 + float(np.clip(pct_chg * 0.35 + rng.normal(0, 0.25), -limit_pct, limit_pct)) / 100.0), 2)
        high_p = round(min(prev_close * (1.0 + limit_pct / 100.0), max(open_p, price) * (1.0 + abs(float(rng.normal(0.006, 0.004))))), 2)
        low_p = round(max(prev_close * (1.0 - limit_pct / 100.0), min(open_p, price) * (1.0 - abs(float(rng.normal(0.006, 0.004))))), 2)

        cur_vol_ratio = round(max(0.2, vol_ratio + vol_jitter), 2)
        cur_amount_yi = round(max(0.1, amount_yi * (1.0 + max(-0.2, vol_jitter * 0.25))), 2)
        cur_turnover = round(max(0.05, turnover * (1.0 + max(-0.2, vol_jitter * 0.2))), 2)
        # 成交量（手）≈ 成交额（元）/ 成交价 / 100
        volume_lots = round((cur_amount_yi * 1e8) / max(price, 0.01) / 100.0, 0)
        cur_total_mv = round(total_mv_yi * (price / max(base_price, 0.01)), 2)
        cur_circ_mv = round(cur_total_mv * circ_ratio, 2)

        records.append(
            {
                "code": code,
                "name": name,
                "board": _classify_board_cn(code),
                "is_st": bool(is_st),
                "industry": industry,
                "price": price,
                "pct_chg": round(pct_chg, 2),
                "change": change,
                "open": open_p,
                "high": high_p,
                "low": low_p,
                "prev_close": prev_close,
                "volume": volume_lots,
                "amount": cur_amount_yi,
                "turnover_rate": cur_turnover,
                "volume_ratio": cur_vol_ratio,
                "pe_ttm": round(pe, 2),
                "pb": round(pb, 2),
                "total_mv": cur_total_mv,
                "circ_mv": cur_circ_mv,
                "quote_time": ts.strftime("%H:%M:%S"),
            }
        )

    return pd.DataFrame(records)
