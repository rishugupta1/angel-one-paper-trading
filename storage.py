# =========================================
# STORAGE - PAPER TRADING DATABASE
# =========================================

import os
import json
import math
import hashlib
import sqlite3
import threading
import logging

from datetime import date, datetime
from decimal import Decimal
from contextlib import contextmanager

import numpy as np
import pandas as pd

import config as C

from strategy import (
    empty_candles,
    valid_candles
)


# =========================================
# 01. DATABASE SETTINGS
# =========================================

DATABASE_URL = C.DATABASE_URL

SQLITE_PATH = C.PAPER_DIR / "paper_trading.db"

ENGINE_LOCK_ID = 82710425

DB_CONNECT_TIMEOUT = 10

DB_STATEMENT_TIMEOUT_MS = 15000

DB_LOCK_TIMEOUT_MS = 5000

logger = logging.getLogger("paper_storage")


class WalletConflict(RuntimeError):
    pass


# =========================================
# 02. JSON SERIALIZATION
# =========================================

def json_default(value):

    if isinstance(value, np.generic):

        return value.item()

    if isinstance(
        value,
        (pd.Timestamp, datetime, date)
    ):

        return value.isoformat()

    if isinstance(value, Decimal):

        return float(value)

    raise TypeError(
        f"Unsupported value: {type(value).__name__}"
    )


def encode_json(data):

    return json.dumps(

        data,

        default=json_default,

        allow_nan=False

    )


# =========================================
# 03. STORAGE CLASS
# =========================================

class Storage:

    def __init__(self):

        self._local = threading.local()

        self.database_url = DATABASE_URL

        self.use_postgres = bool(
            self.database_url
        )

        # Render requires persistent PostgreSQL storage.

        if (

            os.getenv("RENDER")

            and not self.use_postgres

        ):

            raise RuntimeError(

                "Render DATABASE_URL is required"

            )

        if self.use_postgres:

            if self.database_url.startswith(
                "postgres://"
            ):

                self.database_url = (

                    "postgresql://"

                    + self.database_url[
                        len("postgres://"):
                    ]

                )

        else:

            SQLITE_PATH.parent.mkdir(

                parents=True,

                exist_ok=True

            )

        self.initialize_database()


    # =====================================
    # 04. DATABASE CONNECTION
    # =====================================

    def connect(self):

        if self.use_postgres:

            import psycopg

            return psycopg.connect(

                self.database_url,

                connect_timeout=DB_CONNECT_TIMEOUT,

                options=(

                    f"-c statement_timeout="
                    f"{DB_STATEMENT_TIMEOUT_MS} "

                    f"-c lock_timeout="
                    f"{DB_LOCK_TIMEOUT_MS}"

                ),

                keepalives=1,

                keepalives_idle=30,

                keepalives_interval=10,

                keepalives_count=3

            )

        connection = sqlite3.connect(

            str(SQLITE_PATH),

            timeout=10

        )

        connection.execute(

            "PRAGMA busy_timeout = 10000"

        )

        return connection


    # =====================================
    # 05. SQL PARAMETERS
    # =====================================

    def sql(self, statement):

        if self.use_postgres:

            return statement.replace(
                "?",
                "%s"
            )

        return statement


    # =====================================
    # 06. SAFE DATABASE TRANSACTION
    # =====================================

    @contextmanager
    def transaction(self):

        use_lease = (

            self.use_postgres

            and getattr(

                self._local,

                "engine_active",

                False

            )

        )

        # Engine transactions use the same connection
        # that owns the PostgreSQL advisory lock.

        connection = (

            self._local.lease_connection

            if use_lease

            else self.connect()

        )

        if use_lease and (

            connection is None

            or connection.closed

        ):

            raise RuntimeError(

                "Database engine lock connection lost"

            )

        cursor = None

        try:

            cursor = connection.cursor()

            yield cursor

            connection.commit()

        except BaseException:

            try:

                connection.rollback()

            except Exception as exc:

                logger.warning(

                    "Database rollback failed: %s",

                    type(exc).__name__

                )

            raise

        finally:

            if cursor is not None:

                try:

                    cursor.close()

                except Exception as exc:

                    logger.warning(

                        "Database cursor close failed: %s",

                        type(exc).__name__

                    )

            # Do not close the connection holding the engine lock.

            if not use_lease:

                try:

                    connection.close()

                except Exception as exc:

                    logger.warning(

                        "Database connection close failed: %s",

                        type(exc).__name__

                    )


    # =====================================
    # 07. CREATE DATABASE TABLES
    # =====================================

    def initialize_database(self):

        with self.transaction() as cursor:

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_wallet (

                    wallet_id INTEGER PRIMARY KEY,

                    revision INTEGER NOT NULL,

                    wallet_data TEXT NOT NULL

                )
                """
            )

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_trades (

                    trade_id TEXT PRIMARY KEY,

                    trade_date TEXT NOT NULL,

                    entry_time TEXT NOT NULL,

                    exit_time TEXT NOT NULL,

                    trade_data TEXT NOT NULL

                )
                """
            )

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS nifty_candles (

                    session_date TEXT NOT NULL,

                    candle_time TEXT NOT NULL,

                    open_price DOUBLE PRECISION NOT NULL,

                    high_price DOUBLE PRECISION NOT NULL,

                    low_price DOUBLE PRECISION NOT NULL,

                    close_price DOUBLE PRECISION NOT NULL,

                    volume DOUBLE PRECISION NOT NULL,

                    PRIMARY KEY (

                        session_date,

                        candle_time

                    )

                )
                """
            )

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS api_cache (

                    cache_key TEXT PRIMARY KEY,

                    cache_data TEXT NOT NULL

                )
                """
            )

        print(

            "Database Ready:",

            "PostgreSQL"

            if self.use_postgres

            else "SQLite"

        )


    # =====================================
    # 08. PREVENT MULTIPLE TRADING ENGINES
    # =====================================

    @contextmanager
    def engine_lock(self):

        if getattr(

            self._local,

            "engine_active",

            False

        ):

            raise RuntimeError(

                "Nested engine lock not allowed"

            )


        # =================================
        # POSTGRESQL ENGINE LOCK
        # =================================

        if self.use_postgres:

            connection = self.connect()

            acquired = False

            try:

                with connection.cursor() as cursor:

                    cursor.execute(

                        "SELECT pg_try_advisory_lock(%s)",

                        (ENGINE_LOCK_ID,)

                    )

                    acquired = bool(

                        cursor.fetchone()[0]

                    )

                connection.commit()

                if not acquired:

                    raise RuntimeError(

                        "Another trading engine is running"

                    )

                self._local.lease_connection = connection

                self._local.engine_active = True

                logger.warning(

                    "PostgreSQL engine lock acquired"

                )

                yield

            finally:

                self._local.engine_active = False

                self._local.lease_connection = None

                if acquired:

                    try:

                        if not connection.closed:

                            connection.rollback()

                            with connection.cursor() as cursor:

                                cursor.execute(

                                    "SELECT pg_advisory_unlock(%s)",

                                    (ENGINE_LOCK_ID,)

                                )

                                unlocked = bool(

                                    cursor.fetchone()[0]

                                )

                            connection.commit()

                            if unlocked:

                                logger.warning(

                                    "PostgreSQL engine lock released"

                                )

                            else:

                                logger.warning(

                                    "PostgreSQL engine lock no longer held"

                                )

                    except Exception as exc:

                        logger.warning(

                            "Engine unlock failed: %s",

                            type(exc).__name__

                        )

                try:

                    connection.close()

                except Exception as exc:

                    logger.warning(

                        "Engine connection close failed: %s",

                        type(exc).__name__

                    )


        # =================================
        # LOCAL SQLITE ENGINE LOCK
        # =================================

        else:

            lock_path = C.PAPER_DIR / ".engine.lock"

            with lock_path.open("a+b") as file:

                file.seek(0, 2)

                if file.tell() == 0:

                    file.write(b"0")

                    file.flush()

                file.seek(0)


                # =============================
                # WINDOWS LOCK
                # =============================

                if os.name == "nt":

                    import msvcrt

                    try:

                        msvcrt.locking(

                            file.fileno(),

                            msvcrt.LK_NBLCK,

                            1

                        )

                    except OSError:

                        raise RuntimeError(

                            "Another trading engine is running"

                        ) from None

                    self._local.engine_active = True

                    try:

                        yield

                    finally:

                        self._local.engine_active = False

                        file.seek(0)

                        msvcrt.locking(

                            file.fileno(),

                            msvcrt.LK_UNLCK,

                            1

                        )


                # =============================
                # LINUX LOCK
                # =============================

                else:

                    import fcntl

                    try:

                        fcntl.flock(

                            file.fileno(),

                            fcntl.LOCK_EX

                            | fcntl.LOCK_NB

                        )

                    except OSError:

                        raise RuntimeError(

                            "Another trading engine is running"

                        ) from None

                    self._local.engine_active = True

                    try:

                        yield

                    finally:

                        self._local.engine_active = False

                        fcntl.flock(

                            file.fileno(),

                            fcntl.LOCK_UN

                        )


    # =====================================
    # 09. VERIFY ACTIVE ENGINE LOCK
    # =====================================

    def require_engine_lock(self):

        if not getattr(

            self._local,

            "engine_active",

            False

        ):

            raise RuntimeError(

                "Wallet write requires active engine_lock"

            )

        if self.use_postgres:

            connection = getattr(

                self._local,

                "lease_connection",

                None

            )

            if (

                connection is None

                or connection.closed

            ):

                raise RuntimeError(

                    "Database engine lock connection lost"

                )


    # =====================================
    # 10. DAILY PAPER SETTINGS
    # =====================================

    def daily_settings(self, session_date):

        return {

            "date": str(session_date),

            "trades_today": 0,

            "daily_gross": 0.0,

            "peak_daily_profit": 0.0,

            "stop_for_day": False,

            "pending_trail_exit": False,

            "exit_request": None,

            "last_bar": None

        }


    # =====================================
    # 11. VALIDATE WALLET
    # =====================================

    def validate_wallet(self, wallet):

        required = [

            "initial_capital",

            "cash",

            "position",

            "closed_trades",

            "date",

            "trades_today",

            "daily_gross",

            "peak_daily_profit",

            "stop_for_day",

            "pending_trail_exit",

            "exit_request",

            "last_bar"

        ]

        if (

            not isinstance(wallet, dict)

            or not all(

                key in wallet

                for key in required

            )

        ):

            raise RuntimeError(

                "Paper wallet incomplete"

            )

        for key in (

            "initial_capital",

            "cash",

            "daily_gross",

            "peak_daily_profit"

        ):

            if not math.isfinite(

                float(wallet[key])

            ):

                raise RuntimeError(

                    f"Invalid wallet value: {key}"

                )

        if float(wallet["initial_capital"]) <= 0:

            raise RuntimeError(

                "Invalid initial capital"

            )

        if not isinstance(

            wallet["closed_trades"],

            list

        ):

            raise RuntimeError(

                "Invalid trade history"

            )

        if (

            wallet["position"] is not None

            and not isinstance(

                wallet["position"],

                dict

            )

        ):

            raise RuntimeError(

                "Invalid paper position"

            )

        if (

            int(wallet["trades_today"]) < 0

            or int(wallet["trades_today"])

            != wallet["trades_today"]

        ):

            raise RuntimeError(

                "Invalid daily trade count"

            )


    # =====================================
    # 12. LOAD EXISTING WALLET
    # =====================================

    def load_wallet(self):

        with self.transaction() as cursor:

            cursor.execute(
                """
                SELECT revision, wallet_data

                FROM paper_wallet

                WHERE wallet_id = 1
                """
            )

            row = cursor.fetchone()

        if row is None:

            return None

        revision, wallet_data = row

        wallet = json.loads(wallet_data)

        wallet["_revision"] = int(revision)

        self.validate_wallet(wallet)

        return wallet


    # =====================================
    # 13. INITIALIZE PAPER WALLET
    # =====================================

    def initialize_wallet(self, session_date):

        self.require_engine_lock()

        session_date = str(session_date)

        wallet = self.load_wallet()

        if wallet is None:

            # Preserve old local JSON wallet.

            if (

                not self.use_postgres

                and C.STATE_FILE.exists()

            ):

                wallet = json.loads(

                    C.STATE_FILE.read_text(

                        encoding="utf-8"

                    )

                )

                wallet.pop("_revision", None)

                self.validate_wallet(wallet)

            else:

                wallet = {

                    "initial_capital":
                        C.PAPER_CAPITAL,

                    "cash":
                        C.PAPER_CAPITAL,

                    "position":
                        None,

                    "closed_trades":
                        [],

                    **self.daily_settings(
                        session_date
                    )

                }


        # =================================
        # NEW TRADING DAY
        # =================================

        if wallet["date"] != session_date:

            if wallet["position"] is not None:

                raise RuntimeError(

                    "Previous paper position unresolved. "

                    "Review position before new session."

                )

            # Reset only daily counters.
            # Never reset the accumulated wallet capital.

            wallet.update(

                self.daily_settings(
                    session_date
                )

            )

        self.save_wallet(wallet)

        return wallet


    # =====================================
    # 14. ATOMIC WALLET AND TRADE SAVE
    # =====================================

    def save_wallet(self, wallet):

        self.require_engine_lock()

        self.validate_wallet(wallet)

        revision = wallet.get("_revision")

        payload = {

            key: value

            for key, value in wallet.items()

            if key != "_revision"

        }

        wallet_json = encode_json(payload)

        with self.transaction() as cursor:


            # =============================
            # CREATE NEW WALLET
            # =============================

            if revision is None:

                new_revision = 1

                cursor.execute(

                    self.sql(
                        """
                        INSERT INTO paper_wallet (

                            wallet_id,

                            revision,

                            wallet_data

                        )

                        VALUES (1, ?, ?)

                        ON CONFLICT(wallet_id)

                        DO NOTHING
                        """
                    ),

                    (

                        new_revision,

                        wallet_json

                    )

                )


            # =============================
            # UPDATE EXISTING WALLET
            # =============================

            else:

                new_revision = int(revision) + 1

                cursor.execute(

                    self.sql(
                        """
                        UPDATE paper_wallet

                        SET revision = ?,

                            wallet_data = ?

                        WHERE wallet_id = 1

                        AND revision = ?
                        """
                    ),

                    (

                        new_revision,

                        wallet_json,

                        revision

                    )

                )


            # =============================
            # PREVENT DUPLICATE WALLET WRITES
            # =============================

            if cursor.rowcount != 1:

                raise WalletConflict(

                    "Wallet changed by another process. "

                    "Stop engine and reload wallet."

                )


            # =============================
            # SAVE CLOSED TRADES
            # =============================

            for trade in wallet["closed_trades"]:

                identity = "|".join([

                    str(trade["date"]),

                    str(trade["symbol"]),

                    str(trade["entry_time"]),

                    str(trade["exit_time"])

                ])

                trade_id = hashlib.sha256(

                    identity.encode()

                ).hexdigest()

                cursor.execute(

                    self.sql(
                        """
                        INSERT INTO paper_trades (

                            trade_id,

                            trade_date,

                            entry_time,

                            exit_time,

                            trade_data

                        )

                        VALUES (?, ?, ?, ?, ?)

                        ON CONFLICT(trade_id)

                        DO NOTHING
                        """
                    ),

                    (

                        trade_id,

                        str(trade["date"]),

                        str(trade["entry_time"]),

                        str(trade["exit_time"]),

                        encode_json(trade)

                    )

                )

        wallet["_revision"] = new_revision


    # =====================================
    # 15. GET TRADE HISTORY
    # =====================================

    def load_trades(self, session_date=None):

        with self.transaction() as cursor:

            if session_date is None:

                cursor.execute(
                    """
                    SELECT trade_data

                    FROM paper_trades

                    ORDER BY exit_time ASC
                    """
                )

            else:

                cursor.execute(

                    self.sql(
                        """
                        SELECT trade_data

                        FROM paper_trades

                        WHERE trade_date = ?

                        ORDER BY exit_time ASC
                        """
                    ),

                    (str(session_date),)

                )

            rows = cursor.fetchall()

        trades = [

            json.loads(row[0])

            for row in rows

        ]

        return pd.DataFrame(trades)


    # =====================================
    # 16. SAVE VERIFIED NIFTY CANDLES
    # =====================================

    def save_candles(

        self,

        session_date,

        frame

    ):

        if frame.empty:

            return

        session_date = str(session_date)

        frame = frame.copy()

        if frame.index.tz is None:

            raise ValueError(

                "Timezone-aware candles required"

            )

        frame.index = frame.index.tz_convert(
            C.IST
        )

        if frame.index.has_duplicates:

            raise ValueError(

                "Duplicate candle timestamps"

            )

        now = pd.Timestamp.now(tz=C.IST)

        cutoff = now.floor("5min")

        frame = frame[

            (

                frame.index.date

                == pd.Timestamp(session_date).date()

            )

            & (frame.index < cutoff)

            & (

                frame.index

                == frame.index.floor("5min")

            )

        ].between_time(

            "09:15",

            "15:25"

        )

        frame = valid_candles(frame)

        rows = []

        for timestamp, candle in frame.iterrows():

            volume = float(candle["volume"])

            if not math.isfinite(volume):

                volume = 0.0

            rows.append(

                (

                    session_date,

                    timestamp.isoformat(),

                    float(candle["open"]),

                    float(candle["high"]),

                    float(candle["low"]),

                    float(candle["close"]),

                    volume

                )

            )

        if not rows:

            return

        with self.transaction() as cursor:

            cursor.executemany(

                self.sql(
                    """
                    INSERT INTO nifty_candles (

                        session_date,

                        candle_time,

                        open_price,

                        high_price,

                        low_price,

                        close_price,

                        volume

                    )

                    VALUES (?, ?, ?, ?, ?, ?, ?)

                    ON CONFLICT (

                        session_date,

                        candle_time

                    )

                    DO UPDATE SET

                        open_price = excluded.open_price,

                        high_price = excluded.high_price,

                        low_price = excluded.low_price,

                        close_price = excluded.close_price,

                        volume = excluded.volume
                    """
                ),

                rows

            )


    # =====================================
    # 17. RECOVER PREVIOUSLY SAVED CANDLES
    # =====================================

    def load_candles(self, session_date):

        with self.transaction() as cursor:

            cursor.execute(

                self.sql(
                    """
                    SELECT

                        candle_time,

                        open_price,

                        high_price,

                        low_price,

                        close_price,

                        volume

                    FROM nifty_candles

                    WHERE session_date = ?

                    ORDER BY candle_time ASC
                    """
                ),

                (str(session_date),)

            )

            rows = cursor.fetchall()

        if not rows:

            return empty_candles()

        frame = pd.DataFrame(

            rows,

            columns=[

                "datetime",

                "open",

                "high",

                "low",

                "close",

                "volume"

            ]

        )

        frame["datetime"] = pd.to_datetime(

            frame["datetime"],

            utc=True

        ).dt.tz_convert(C.IST)

        frame = frame.set_index(

            "datetime"

        ).sort_index()

        return valid_candles(frame)


    # =====================================
    # 18. GET API CACHE
    # =====================================

    def get_cache(self, key):

        with self.transaction() as cursor:

            cursor.execute(

                self.sql(
                    """
                    SELECT cache_data

                    FROM api_cache

                    WHERE cache_key = ?
                    """
                ),

                (key,)

            )

            row = cursor.fetchone()

        if row is None:

            return None

        data = json.loads(row[0])

        if not isinstance(data, list):

            return None

        return data


    # =====================================
    # 19. SAVE API CACHE
    # =====================================

    def put_cache(self, key, rows):

        if not rows:

            return

        with self.transaction() as cursor:

            cursor.execute(

                self.sql(
                    """
                    INSERT INTO api_cache (

                        cache_key,

                        cache_data

                    )

                    VALUES (?, ?)

                    ON CONFLICT(cache_key)

                    DO UPDATE SET

                        cache_data = excluded.cache_data
                    """
                ),

                (

                    key,

                    encode_json(rows)

                )

            )


# =========================================
# 20. DATABASE INITIALIZATION TEST
# =========================================

if __name__ == "__main__":

    logging.basicConfig(

        level=logging.INFO,

        format=(

            "%(asctime)s | "

            "%(levelname)s | "

            "%(message)s"

        )

    )

    storage = Storage()

    print("=" * 50)

    print("Storage Initialization Successful")

    print(

        "Database:",

        "PostgreSQL"

        if storage.use_postgres

        else "SQLite"

    )

    print("=" * 50)