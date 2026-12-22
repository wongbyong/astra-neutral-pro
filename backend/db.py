"""Persistent storage layer: DuckDB for analytical market cache + SQLite for private authenticated portfolios."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import duckdb
import pandas as pd

from backend.config import DB_PATH, PORTFOLIO_DB_PATH

_duck_lock = threading.Lock()
_sqlite_lock = threading.Lock()


def get_duck() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(DB_PATH))
    return con


def init_databases() -> None:
    """Initialize DuckDB market data cache tables and SQLite private portfolio vault."""
    with _duck_lock:
        con = get_duck()
        try:
            con.execute("""
                CREATE TABLE IF NOT EXISTS ohlcv_cache (
                    market VARCHAR,
                    symbol VARCHAR,
                    trade_date DATE,
                    open DOUBLE,
                    high DOUBLE,
                    low DOUBLE,
                    close DOUBLE,
                    volume DOUBLE,
                    amount DOUBLE,
                    source VARCHAR,
                    fetched_at TIMESTAMP,
                    PRIMARY KEY (market, symbol, trade_date)
                )
            """)
            con.execute("""
                CREATE TABLE IF NOT EXISTS kv_cache (
                    cache_key VARCHAR PRIMARY KEY,
                    payload_json VARCHAR,
                    source VARCHAR,
                    fetched_at DOUBLE,
                    ttl_seconds INTEGER
                )
            """)
        finally:
            con.close()

    with _sqlite_lock:
        conn = sqlite3.connect(str(PORTFOLIO_DB_PATH))
        try:
            cur = conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    salt TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    username TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES users(id)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS holdings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    market TEXT NOT NULL,
                    asset_type TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    name TEXT NOT NULL,
                    direction TEXT NOT NULL DEFAULT 'LONG',
                    quantity REAL NOT NULL,
                    entry_price REAL NOT NULL,
                    entry_date TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    multiplier REAL NOT NULL DEFAULT 1.0,
                    margin_rate REAL NOT NULL DEFAULT 1.0,
                    fees_paid REAL NOT NULL DEFAULT 0.0,
                    realized_pnl REAL NOT NULL DEFAULT 0.0,
                    notes TEXT DEFAULT '',
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES users(id)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS cash_accounts (
                    user_id INTEGER NOT NULL,
                    currency TEXT NOT NULL,
                    cash_available REAL NOT NULL DEFAULT 0.0,
                    futures_margin_cash REAL NOT NULL DEFAULT 0.0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, currency),
                    FOREIGN KEY(user_id) REFERENCES users(id)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS pending_plans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    market TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    plan_name TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    plan_json TEXT NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES users(id)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS user_settings (
                    user_id INTEGER PRIMARY KEY,
                    settings_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES users(id)
                )
            """)
            conn.commit()
        finally:
            conn.close()


# ---------- DuckDB Cache Helpers ----------

def cache_get(key: str) -> Optional[Dict[str, Any]]:
    now = time.time()
    with _duck_lock:
        con = get_duck()
        try:
            row = con.execute(
                "SELECT payload_json, source, fetched_at, ttl_seconds FROM kv_cache WHERE cache_key = ?",
                [key],
            ).fetchone()
            if not row:
                return None
            payload_json, source, fetched_at, ttl_seconds = row
            age = now - float(fetched_at)
            if age > int(ttl_seconds):
                return None
            return {
                "data": json.loads(payload_json),
                "source": source,
                "fetched_at": float(fetched_at),
                "age_seconds": round(age, 1),
                "from_cache": True,
            }
        finally:
            con.close()


def cache_get_stale(key: str) -> Optional[Dict[str, Any]]:
    """Retrieve last cached value even if TTL expired (explicitly flagged stale, never fabricated)."""
    now = time.time()
    with _duck_lock:
        con = get_duck()
        try:
            row = con.execute(
                "SELECT payload_json, source, fetched_at, ttl_seconds FROM kv_cache WHERE cache_key = ?",
                [key],
            ).fetchone()
            if not row:
                return None
            payload_json, source, fetched_at, _ = row
            return {
                "data": json.loads(payload_json),
                "source": source,
                "fetched_at": float(fetched_at),
                "age_seconds": round(now - float(fetched_at), 1),
                "from_cache": True,
                "stale": True,
            }
        finally:
            con.close()


def cache_set(key: str, data: Any, source: str, ttl_seconds: int) -> None:
    payload = json.dumps(data, ensure_ascii=False, default=str)
    now = time.time()
    with _duck_lock:
        con = get_duck()
        try:
            con.execute(
                """
                INSERT OR REPLACE INTO kv_cache (cache_key, payload_json, source, fetched_at, ttl_seconds)
                VALUES (?, ?, ?, ?, ?)
                """,
                [key, payload, source, now, ttl_seconds],
            )
        finally:
            con.close()


def save_ohlcv_df(market: str, symbol: str, df: pd.DataFrame, source: str) -> None:
    if df is None or df.empty:
        return
    work = df.copy()
    work["market"] = market
    work["symbol"] = symbol
    work["source"] = source
    work["fetched_at"] = datetime.now(timezone.utc).replace(tzinfo=None)
    if "amount" not in work.columns:
        work["amount"] = work["close"] * work["volume"]
    cols = ["market", "symbol", "trade_date", "open", "high", "low", "close", "volume", "amount", "source", "fetched_at"]
    work = work[cols].dropna(subset=["trade_date", "close"])
    with _duck_lock:
        con = get_duck()
        try:
            con.register("tmp_ohlcv", work)
            con.execute("""
                INSERT OR REPLACE INTO ohlcv_cache
                SELECT market, symbol, CAST(trade_date AS DATE),
                       CAST(open AS DOUBLE), CAST(high AS DOUBLE), CAST(low AS DOUBLE),
                       CAST(close AS DOUBLE), CAST(volume AS DOUBLE), CAST(amount AS DOUBLE),
                       source, fetched_at
                FROM tmp_ohlcv
            """)
        finally:
            con.close()


def load_ohlcv_df(market: str, symbol: str, min_rows: int = 30) -> Optional[Dict[str, Any]]:
    with _duck_lock:
        con = get_duck()
        try:
            df = con.execute(
                """
                SELECT trade_date, open, high, low, close, volume, amount, source, fetched_at
                FROM ohlcv_cache
                WHERE market = ? AND symbol = ?
                ORDER BY trade_date ASC
                """,
                [market, symbol],
            ).fetchdf()
            if df.empty or len(df) < min_rows:
                return None
            source = str(df["source"].iloc[-1])
            fetched_at = pd.to_datetime(df["fetched_at"].max())
            return {"df": df.drop(columns=["source", "fetched_at"]), "source": source, "fetched_at": fetched_at}
        finally:
            con.close()


# ---------- Private Auth & Vault Helpers ----------

def _hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()


def register_user(username: str, password: str) -> Dict[str, Any]:
    username = username.strip()
    if len(username) < 3 or len(password) < 6:
        raise ValueError("用户名至少3位，密码至少6位")
    salt = secrets.token_hex(16)
    pw_hash = _hash_password(password, salt)
    now_iso = datetime.now(timezone.utc).isoformat()
    with _sqlite_lock:
        conn = sqlite3.connect(str(PORTFOLIO_DB_PATH))
        try:
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO users (username, password_hash, salt, created_at) VALUES (?, ?, ?, ?)",
                (username, pw_hash, salt, now_iso),
            )
            user_id = cur.lastrowid
            cur.execute(
                "INSERT INTO cash_accounts (user_id, currency, cash_available, futures_margin_cash, updated_at) VALUES (?, 'CNY', 1000000, 300000, ?)",
                (user_id, now_iso),
            )
            cur.execute(
                "INSERT INTO cash_accounts (user_id, currency, cash_available, futures_margin_cash, updated_at) VALUES (?, 'USD', 150000, 50000, ?)",
                (user_id, now_iso),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            raise ValueError("该用户名已存在")
        finally:
            conn.close()
    return create_session(username, password)


def create_session(username: str, password: str) -> Dict[str, Any]:
    with _sqlite_lock:
        conn = sqlite3.connect(str(PORTFOLIO_DB_PATH))
        try:
            cur = conn.cursor()
            row = cur.execute(
                "SELECT id, password_hash, salt FROM users WHERE username = ?",
                (username.strip(),),
            ).fetchone()
            if not row:
                raise ValueError("用户名或密码错误")
            user_id, stored_hash, salt = row
            check_hash = _hash_password(password, salt)
            if not hmac.compare_digest(stored_hash, check_hash):
                raise ValueError("用户名或密码错误")
            token = secrets.token_urlsafe(32)
            expires_at = time.time() + 86400 * 7
            cur.execute(
                "INSERT INTO sessions (token, user_id, username, expires_at) VALUES (?, ?, ?, ?)",
                (token, user_id, username.strip(), expires_at),
            )
            conn.commit()
            return {"token": token, "user_id": user_id, "username": username.strip(), "expires_at": expires_at}
        finally:
            conn.close()


def verify_token(token: Optional[str]) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    clean = token.replace("Bearer ", "").strip()
    with _sqlite_lock:
        conn = sqlite3.connect(str(PORTFOLIO_DB_PATH))
        try:
            row = conn.execute(
                "SELECT user_id, username, expires_at FROM sessions WHERE token = ?",
                (clean,),
            ).fetchone()
            if not row:
                return None
            user_id, username, expires_at = row
            if time.time() > float(expires_at):
                return None
            return {"user_id": user_id, "username": username}
        finally:
            conn.close()


def delete_session(token: str) -> None:
    clean = token.replace("Bearer ", "").strip()
    with _sqlite_lock:
        conn = sqlite3.connect(str(PORTFOLIO_DB_PATH))
        try:
            conn.execute("DELETE FROM sessions WHERE token = ?", (clean,))
            conn.commit()
        finally:
            conn.close()


def get_sqlite_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(PORTFOLIO_DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn
