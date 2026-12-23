"""SQLite 本地日线行情持久化模块，支持按标的与数据源增量写入和查询。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Tuple

import pandas as pd

from data.base import STANDARD_COLUMNS, clean_ohlcv_df


class SQLiteMarketStore:
    """基于 SQLite 的轻量级本地行情缓存库。"""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS daily_bars (
                    symbol TEXT NOT NULL,
                    asset_type TEXT NOT NULL,
                    adjust TEXT NOT NULL,
                    source TEXT NOT NULL,
                    date TEXT NOT NULL,
                    open REAL,
                    high REAL,
                    low REAL,
                    close REAL,
                    volume REAL,
                    amount REAL,
                    prev_close REAL,
                    pct_chg REAL,
                    is_suspended INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (symbol, asset_type, adjust, source, date)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_daily_bars_lookup
                ON daily_bars (symbol, asset_type, adjust, source, date)
                """
            )
            conn.commit()

    def get_date_bounds(
        self,
        symbol: str,
        asset_type: str,
        adjust: str,
        source: str,
    ) -> Tuple[Optional[str], Optional[str]]:
        """返回某标的在本地缓存中的最早日期与最晚日期（YYYY-MM-DD）。"""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT MIN(date), MAX(date)
                FROM daily_bars
                WHERE symbol = ? AND asset_type = ? AND adjust = ? AND source = ?
                """,
                (symbol, asset_type, adjust, source),
            ).fetchone()
        if not row or (row[0] is None and row[1] is None):
            return None, None
        return str(row[0]), str(row[1])

    def count_rows(
        self,
        symbol: str,
        asset_type: str,
        adjust: str,
        source: str,
    ) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*)
                FROM daily_bars
                WHERE symbol = ? AND asset_type = ? AND adjust = ? AND source = ?
                """,
                (symbol, asset_type, adjust, source),
            ).fetchone()
        return int(row[0]) if row else 0

    def save_bars(
        self,
        symbol: str,
        asset_type: str,
        adjust: str,
        source: str,
        df: pd.DataFrame,
    ) -> int:
        """批量增量写入（INSERT OR REPLACE），避免重复拉取与重复记录。"""
        if df is None or df.empty:
            return 0

        cleaned = clean_ohlcv_df(df)
        now_iso = datetime.now(timezone.utc).isoformat()
        records = [
            (
                symbol,
                asset_type,
                adjust,
                source,
                pd.Timestamp(row.date).strftime("%Y-%m-%d"),
                float(row.open),
                float(row.high),
                float(row.low),
                float(row.close),
                float(row.volume),
                float(row.amount),
                float(row.prev_close) if pd.notna(row.prev_close) else None,
                float(row.pct_chg) if pd.notna(row.pct_chg) else 0.0,
                int(bool(row.is_suspended)),
                now_iso,
            )
            for row in cleaned.itertuples(index=False)
        ]

        with self._connect() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO daily_bars (
                    symbol, asset_type, adjust, source, date,
                    open, high, low, close, volume, amount,
                    prev_close, pct_chg, is_suspended, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                records,
            )
            conn.commit()
        return len(records)

    def load_bars(
        self,
        symbol: str,
        asset_type: str,
        adjust: str,
        source: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> pd.DataFrame:
        """从 SQLite 加载标准化日线 DataFrame，并重新校正连续区间的 prev_close。"""
        query = """
            SELECT date, open, high, low, close, volume, amount,
                   prev_close, pct_chg, is_suspended
            FROM daily_bars
            WHERE symbol = ? AND asset_type = ? AND adjust = ? AND source = ?
        """
        params: List[object] = [symbol, asset_type, adjust, source]
        if start_date:
            query += " AND date >= ?"
            params.append(start_date)
        if end_date:
            query += " AND date <= ?"
            params.append(end_date)
        query += " ORDER BY date ASC"

        with self._connect() as conn:
            df = pd.read_sql_query(query, conn, params=params)

        if df.empty:
            return pd.DataFrame(columns=STANDARD_COLUMNS)

        df["is_suspended"] = df["is_suspended"].astype(bool)
        return clean_ohlcv_df(df)

    def delete_bars(
        self,
        symbol: str,
        asset_type: str,
        adjust: str,
        source: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                DELETE FROM daily_bars
                WHERE symbol = ? AND asset_type = ? AND adjust = ? AND source = ?
                """,
                (symbol, asset_type, adjust, source),
            )
            conn.commit()
