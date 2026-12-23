"""A股全市场与自选股实时行情快照加载器（支持 AkShare 实时、本地缓存与模拟兜底）。"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import numpy as np
import pandas as pd
import requests

from backtest.rules import get_board_type
from screener.mock_market import BOARD_LABEL_MAP, _SAMPLE_UNIVERSE, generate_mock_market_snapshot

logger = logging.getLogger(__name__)
BEIJING_TZ = timezone(timedelta(hours=8))

# 已知热门标的行业映射表（用于补齐腾讯/新浪接口缺少的行业字段）
KNOWN_INDUSTRY_MAP: Dict[str, str] = {item[0]: item[2] for item in _SAMPLE_UNIVERSE}

SNAPSHOT_COLUMNS = [
    "code",
    "name",
    "board",
    "is_st",
    "industry",
    "price",
    "pct_chg",
    "change",
    "open",
    "high",
    "low",
    "prev_close",
    "volume",
    "amount",
    "turnover_rate",
    "volume_ratio",
    "pe_ttm",
    "pb",
    "total_mv",
    "circ_mv",
    "quote_time",
]


@dataclass
class SnapshotResult:
    """统一行情快照返回对象，携带数据状态与更新时间。"""

    df: pd.DataFrame
    status: str  # "实时" | "缓存" | "模拟"
    updated_at: str  # YYYY-MM-DD HH:MM:SS（北京时间）
    source_detail: str = ""
    notice: str = ""


def _now_bjt_str() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _strip_code(raw: object) -> str:
    s = re.sub(r"^[a-zA-Z]+", "", str(raw or "").strip())
    return s.zfill(6) if s.isdigit() else s


def _to_tx_symbol(code: str) -> str:
    c = _strip_code(code)
    if c.startswith(("6", "9")):
        return f"sh{c}"
    if c.startswith(("4", "8", "92")):
        return f"bj{c}"
    return f"sz{c}"


def _classify_board(code: str) -> str:
    b = get_board_type(code, is_st=False)
    return BOARD_LABEL_MAP.get(b, "主板")


def _infer_industry(code: str, name: str, raw_industry: str = "") -> str:
    if raw_industry and str(raw_industry).strip() not in {"", "nan", "None", "-"}:
        return str(raw_industry).strip()
    if code in KNOWN_INDUSTRY_MAP:
        return KNOWN_INDUSTRY_MAP[code]
    n = str(name)
    keyword_rules = [
        ("银行", "银行"),
        ("证券", "证券"),
        ("保险", "保险"),
        ("酒", "白酒食品"),
        ("药", "医药生物"),
        ("医疗", "医疗器械"),
        ("生物", "医药生物"),
        ("芯片", "半导体"),
        ("微电", "半导体"),
        ("半导", "半导体"),
        ("软件", "软件服务"),
        ("科技", "科技电子"),
        ("电子", "消费电子"),
        ("光电", "光学光电子"),
        ("通信", "通信设备"),
        ("电池", "新能源"),
        ("能源", "新能源"),
        ("光伏", "光伏储能"),
        ("锂", "锂电材料"),
        ("汽车", "汽车整车"),
        ("电力", "电力公用"),
        ("矿", "有色矿业"),
        ("钢", "钢铁冶金"),
        ("化工", "基础化工"),
        ("地产", "房地产"),
        ("建", "建筑建材"),
        ("航", "航空航天"),
        ("军工", "国防军工"),
        ("传媒", "文化传媒"),
    ]
    for kw, ind in keyword_rules:
        if kw in n:
            return ind
    return f"{_classify_board(code)}综合"


def _safe_float(val: object, default: float = np.nan) -> float:
    try:
        if val is None or str(val).strip() in {"", "-", "--", "nan", "None"}:
            return default
        return float(val)
    except Exception:
        return default


def _normalize_snapshot_df(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=SNAPSHOT_COLUMNS)

    out = df.copy()
    out["code"] = out["code"].map(_strip_code)
    out = out[out["code"].str.fullmatch(r"\d{6}", na=False)].drop_duplicates(subset=["code"], keep="first")
    out["name"] = out["name"].astype(str).str.strip()
    out["board"] = out["code"].map(_classify_board)
    out["is_st"] = out["name"].str.upper().str.contains("ST", na=False)
    if "industry" not in out.columns:
        out["industry"] = ""
    out["industry"] = [
        _infer_industry(c, n, ind)
        for c, n, ind in zip(out["code"], out["name"], out["industry"])
    ]

    num_cols = [
        "price",
        "pct_chg",
        "change",
        "open",
        "high",
        "low",
        "prev_close",
        "volume",
        "amount",
        "turnover_rate",
        "volume_ratio",
        "pe_ttm",
        "pb",
        "total_mv",
        "circ_mv",
    ]
    for col in num_cols:
        if col not in out.columns:
            out[col] = np.nan
        out[col] = pd.to_numeric(out[col], errors="coerce")

    # 剔除无效价格（停牌退市等无报价记录保留或置0，默认仅保留有效报价 > 0）
    out = out[out["price"].notna() & (out["price"] > 0)].copy()

    if "quote_time" not in out.columns:
        out["quote_time"] = datetime.now(BEIJING_TZ).strftime("%H:%M:%S")

    return out[SNAPSHOT_COLUMNS].reset_index(drop=True)


class MarketSnapshotManager:
    """全市场行情快照与自选股快速实时报价管理器。"""

    def __init__(self, storage_dir: str | Path) -> None:
        self.storage_dir = Path(storage_dir)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.cache_csv_path = self.storage_dir / "market_snapshot_cache.csv"
        self.meta_json_path = self.storage_dir / "market_snapshot_meta.json"

    def _save_cache(self, df: pd.DataFrame, updated_at: str, source_detail: str) -> None:
        tmp_csv = self.cache_csv_path.with_suffix(".csv.tmp")
        df.to_csv(tmp_csv, index=False, encoding="utf-8")
        tmp_csv.replace(self.cache_csv_path)

        meta = {
            "updated_at": updated_at,
            "source_detail": source_detail,
            "rows": len(df),
        }
        tmp_meta = self.meta_json_path.with_suffix(".json.tmp")
        tmp_meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_meta.replace(self.meta_json_path)

    def load_cached_snapshot(self) -> Optional[SnapshotResult]:
        """读取仓库中保存的本地全市场行情快照缓存。"""
        if not self.cache_csv_path.exists():
            return None
        try:
            df = pd.read_csv(self.cache_csv_path, dtype={"code": str})
            norm = _normalize_snapshot_df(df)
            if norm.empty:
                return None
            updated_at = "未知时间"
            source_detail = "本地 CSV 缓存"
            if self.meta_json_path.exists():
                meta = json.loads(self.meta_json_path.read_text(encoding="utf-8"))
                updated_at = str(meta.get("updated_at", updated_at))
                source_detail = str(meta.get("source_detail", source_detail))
            return SnapshotResult(
                df=norm,
                status="缓存",
                updated_at=updated_at,
                source_detail=source_detail,
            )
        except Exception as exc:
            logger.warning("读取本地行情快照缓存失败: %s", exc)
            return None

    def _fetch_akshare_em(self) -> pd.DataFrame:
        import akshare as ak  # type: ignore[import-untyped]

        raw = ak.stock_zh_a_spot_em()
        if raw is None or raw.empty:
            raise RuntimeError("stock_zh_a_spot_em 返回空数据")

        df = pd.DataFrame(
            {
                "code": raw.get("代码"),
                "name": raw.get("名称"),
                "price": raw.get("最新价"),
                "pct_chg": raw.get("涨跌幅"),
                "change": raw.get("涨跌额"),
                "open": raw.get("今开"),
                "high": raw.get("最高"),
                "low": raw.get("最低"),
                "prev_close": raw.get("昨收"),
                "volume": raw.get("成交量"),  # 手
                "amount": pd.to_numeric(raw.get("成交额"), errors="coerce") / 1e8,  # 元 -> 亿元
                "turnover_rate": raw.get("换手率"),
                "volume_ratio": raw.get("量比"),
                "pe_ttm": raw.get("市盈率-动态"),
                "pb": raw.get("市净率"),
                "total_mv": pd.to_numeric(raw.get("总市值"), errors="coerce") / 1e8,
                "circ_mv": pd.to_numeric(raw.get("流通市值"), errors="coerce") / 1e8,
            }
        )
        return _normalize_snapshot_df(df)

    def _fetch_akshare_tx(self) -> pd.DataFrame:
        import akshare as ak  # type: ignore[import-untyped]

        if not hasattr(ak, "stock_zh_a_spot_tx"):
            raise RuntimeError("当前 AkShare 版本无 stock_zh_a_spot_tx 接口")
        raw = ak.stock_zh_a_spot_tx()
        if raw is None or raw.empty:
            raise RuntimeError("stock_zh_a_spot_tx 返回空数据")

        price = pd.to_numeric(raw.get("zxj"), errors="coerce")
        change = pd.to_numeric(raw.get("zd"), errors="coerce").fillna(0.0)
        prev_close = (price - change).round(2)
        zf = pd.to_numeric(raw.get("zf"), errors="coerce").fillna(0.0)
        half_span = prev_close * (zf / 200.0)
        est_high = np.maximum(price, prev_close + half_span).round(2)
        est_low = np.minimum(price, np.maximum(0.01, prev_close - half_span)).round(2)

        df = pd.DataFrame(
            {
                "code": raw.get("code"),
                "name": raw.get("name"),
                "price": price,
                "pct_chg": raw.get("zdf"),
                "change": change,
                "open": prev_close,
                "high": est_high,
                "low": est_low,
                "prev_close": prev_close,
                "volume": raw.get("volume"),  # 手
                "amount": pd.to_numeric(raw.get("turnover"), errors="coerce") / 1e4,  # 万元 -> 亿元
                "turnover_rate": raw.get("hsl"),
                "volume_ratio": raw.get("lb"),
                "pe_ttm": raw.get("pe_ttm"),
                "pb": raw.get("pn"),
                "total_mv": raw.get("zsz"),  # 亿元
                "circ_mv": raw.get("ltsz"),  # 亿元
            }
        )
        return _normalize_snapshot_df(df)

    def fetch_live_market_snapshot(self) -> SnapshotResult:
        """强制尝试从 AkShare 获取 A股全市场实时行情快照（东财 -> 腾讯自动回退）。"""
        errors: List[str] = []
        for label, fn in (
            ("AkShare 东方财富 (stock_zh_a_spot_em)", self._fetch_akshare_em),
            ("AkShare 腾讯证券 (stock_zh_a_spot_tx)", self._fetch_akshare_tx),
        ):
            try:
                df = fn()
                if not df.empty:
                    now_str = _now_bjt_str()
                    self._save_cache(df, updated_at=now_str, source_detail=label)
                    return SnapshotResult(
                        df=df,
                        status="实时",
                        updated_at=now_str,
                        source_detail=label,
                    )
            except Exception as exc:
                errors.append(f"{label}: {type(exc).__name__}")
                logger.warning("拉取 %s 失败: %s", label, exc)
        raise RuntimeError("实时行情拉取失败: " + " | ".join(errors))

    def get_market_snapshot(
        self,
        mode: str = "auto",
        prefer_cache_first: bool = True,
        tick_salt: int = 0,
    ) -> SnapshotResult:
        """获取全市场行情快照。

        - mode='mock': 直接返回内置模拟全市场快照（支持 tick_salt 波动）
        - mode='live': 强制尝试实时拉取，失败则按「缓存 -> 模拟」优雅降级
        - mode='auto': 若 prefer_cache_first=True 且存在本地缓存则毫秒级秒开；否则尝试实时并降级
        """
        if mode == "mock":
            return SnapshotResult(
                df=generate_mock_market_snapshot(tick_salt=tick_salt),
                status="模拟",
                updated_at=_now_bjt_str(),
                source_detail="内置全市场仿真快照",
                notice="当前为「模拟行情」模式，每次刷新将产生合理盘中微幅波动，便于离线测试盯盘与提醒。",
            )

        if mode == "auto" and prefer_cache_first:
            cached = self.load_cached_snapshot()
            if cached is not None:
                cached.notice = (
                    f"已优先加载本地缓存行情（共 {len(cached.df)} 只 A股，快照时间 {cached.updated_at}），"
                    "点击「刷新全市场行情」可尝试拉取最新实时快照。"
                )
                return cached

        try:
            return self.fetch_live_market_snapshot()
        except Exception as exc:
            cached = self.load_cached_snapshot()
            if cached is not None:
                cached.notice = (
                    f"实时全市场接口暂时超时或限流（{exc}），已自动回退至本地缓存快照（{cached.updated_at}）。"
                )
                return cached
            return SnapshotResult(
                df=generate_mock_market_snapshot(tick_salt=tick_salt),
                status="模拟",
                updated_at=_now_bjt_str(),
                source_detail="内置全市场仿真快照（降级）",
                notice=f"实时行情拉取失败且无本地缓存（{exc}），已自动切换为内置模拟全市场快照。",
            )

    def fetch_watchlist_quotes_fast(
        self,
        codes: Sequence[str],
        mode: str = "auto",
        fallback_snapshot: Optional[pd.DataFrame] = None,
        tick_salt: int = 0,
        timeout: float = 5.0,
    ) -> SnapshotResult:
        """专为盘中定时盯盘设计的毫秒级自选股实时报价接口（单次批量请求，不阻塞界面）。"""
        clean_codes = [_strip_code(c) for c in codes if str(c).strip()]
        if not clean_codes:
            return SnapshotResult(df=pd.DataFrame(columns=SNAPSHOT_COLUMNS), status="缓存", updated_at=_now_bjt_str())

        if mode == "mock":
            mock_df = generate_mock_market_snapshot(tick_salt=tick_salt)
            return SnapshotResult(
                df=mock_df,
                status="模拟",
                updated_at=_now_bjt_str(),
                source_detail="盘中模拟波动报价",
            )

        # 使用腾讯证券轻量批量实时接口（支持海外节点，20只标的仅需约 0.2 秒且含精确今开/最高/最低）
        try:
            tx_syms = ",".join(_to_tx_symbol(c) for c in clean_codes)
            resp = requests.get(f"https://qt.gtimg.cn/q={tx_syms}", timeout=timeout)
            resp.raise_for_status()
            resp.encoding = "gbk"

            rows: List[Dict[str, object]] = []
            now_hms = datetime.now(BEIJING_TZ).strftime("%H:%M:%S")
            for line in resp.text.strip().splitlines():
                if '="' not in line or "~" not in line:
                    continue
                payload = line.split('="', 1)[1].rstrip('";')
                parts = payload.split("~")
                if len(parts) < 50:
                    continue
                code = _strip_code(parts[2])
                price = _safe_float(parts[3], 0.0)
                if price <= 0:
                    continue
                prev_c = _safe_float(parts[4], price)
                open_p = _safe_float(parts[5], prev_c)
                vol_lots = _safe_float(parts[6], 0.0)
                change = _safe_float(parts[31], round(price - prev_c, 2))
                pct_chg = _safe_float(parts[32], 0.0)
                high_p = _safe_float(parts[33], max(open_p, price))
                low_p = _safe_float(parts[34], min(open_p, price))
                amt_wan = _safe_float(parts[37], 0.0)
                turnover = _safe_float(parts[38], 0.0)
                pe_ttm = _safe_float(parts[39], np.nan)
                circ_mv = _safe_float(parts[44], np.nan)
                total_mv = _safe_float(parts[45], np.nan)
                pb = _safe_float(parts[46], np.nan)
                vol_ratio = _safe_float(parts[49], 1.0)

                rows.append(
                    {
                        "code": code,
                        "name": parts[1].strip(),
                        "price": price,
                        "pct_chg": pct_chg,
                        "change": change,
                        "open": open_p,
                        "high": high_p,
                        "low": low_p,
                        "prev_close": prev_c,
                        "volume": vol_lots,
                        "amount": round(amt_wan / 10000.0, 2),  # 万元 -> 亿元
                        "turnover_rate": turnover,
                        "volume_ratio": vol_ratio,
                        "pe_ttm": pe_ttm,
                        "pb": pb,
                        "total_mv": total_mv,
                        "circ_mv": circ_mv,
                        "quote_time": now_hms,
                    }
                )

            if rows:
                df = _normalize_snapshot_df(pd.DataFrame(rows))
                return SnapshotResult(
                    df=df,
                    status="实时",
                    updated_at=_now_bjt_str(),
                    source_detail="实时盘中逐笔汇总报价",
                )
        except Exception as exc:
            logger.warning("自选股快速实时报价拉取失败（%s），自动回退缓存/模拟。", exc)

        # 回退 1：已传入的全市场快照或本地缓存
        if fallback_snapshot is not None and not fallback_snapshot.empty:
            return SnapshotResult(
                df=fallback_snapshot,
                status="缓存",
                updated_at=_now_bjt_str(),
                source_detail="本地全市场缓存回退",
                notice="实时盘中报价暂时不可达，已使用本地缓存数据展示自选股行情。",
            )

        cached = self.load_cached_snapshot()
        if cached is not None:
            cached.notice = "实时盘中报价暂时不可达，已自动回退至本地缓存快照。"
            return cached

        # 回退 2：内置模拟数据
        return SnapshotResult(
            df=generate_mock_market_snapshot(tick_salt=tick_salt),
            status="模拟",
            updated_at=_now_bjt_str(),
            source_detail="内置模拟行情兜底",
            notice="当前无法连接实时行情且无本地缓存，已使用模拟行情维持盯盘演示。",
        )
