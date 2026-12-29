# =========================================
# ANGEL ONE API & WEBSOCKET ENGINE
# WITH LIVE STRATEGY MONITOR - DIRECT INDICATOR RECOVERY
# =========================================

import re
import time
import json
import uuid
import hashlib
import logging
import threading

import ijson
import pyotp
import logzero
import requests
import numpy as np
import pandas as pd

from SmartApi import SmartConnect
from SmartApi.smartWebSocketV2 import SmartWebSocketV2

import config as C

from strategy import (
    empty_candles,
    valid_candles,
    calculate_strategy,
    get_atm_strike
)


# =========================================
# CONFIGURATION
# =========================================

logzero.loglevel(logging.CRITICAL)

logger = logging.getLogger("angel_api")

INSTRUMENT_URL = (
    "https://margincalculator.angelone.in/"
    "OpenAPI_File/files/OpenAPIScripMaster.json"
)

BAR_DURATION = pd.Timedelta(minutes=5)

RECONNECT_COOLDOWN = 300

STABLE_FEED_SECONDS = 120

RECOVERY_DELAY = 120


# =========================================
# CURRENT IST TIME
# =========================================

def now_ist():

    return pd.Timestamp.now(tz=C.IST)


# =========================================
# SAFE ERROR MESSAGES
# =========================================

def safe_error(value):
    # Never expose credentials, headers or token-bearing SDK error bodies.
    text = str(value)
    match = re.search(r"\b(?:AB|AG)[0-9]{4,5}\b", text, re.IGNORECASE)
    if match:
        return match.group(0).upper()
    lower = text.lower()
    labels = (
        ("rate_limit", "RATE_LIMIT"),
        ("429", "RATE_LIMIT"),
        ("exceeding access rate", "RATE_LIMIT"),
        ("too many requests", "RATE_LIMIT"),
        ("rate limit", "RATE_LIMIT"),
        ("unauthorized", "UNAUTHORIZED"),
        ("401", "UNAUTHORIZED"),
        ("forbidden", "FORBIDDEN"),
        ("403", "FORBIDDEN"),
        ("token expired", "TOKEN_EXPIRED"),
        ("token_expired", "TOKEN_EXPIRED"),
        ("timeout", "TIMEOUT"),
        ("timed out", "TIMEOUT"),
        ("connection reset", "CONNECTION_RESET"),
        ("connection_reset", "CONNECTION_RESET"),
        ("closed", "CONNECTION_CLOSED"),
        ("reconnect", "RECONNECT_ERROR"),
    )
    for word, label in labels:
        if word in lower:
            return label
    known_labels = {
        "INVALID_RESPONSE", "INVALID_CANDLE_DATA", "NO_DATA",
        "DUPLICATE_CANDLES", "REJECTED", "CACHE_UNAVAILABLE",
        "INVALID_CANDLE_RANGE", "INVALID_HISTORY_INTERVAL"
    }
    if isinstance(value, dict):
        if not value.get("status"):
            return "REJECTED"
    for label in known_labels:
        if lower == label.lower() or lower.endswith(": " + label.lower()):
            return label
    return type(value).__name__


def history_error(exc):
    message = str(exc)
    allowed = {
        "NIFTY WebSocket disconnected or stale",
        "Feed became stale during calculation",
        "Insufficient historical indicator data",
        "Latest completed candle unavailable",
        "Historical session candles missing",
        "Previous session pivot data missing",
        "Previous session candle unavailable",
        "Invalid candle data",
        "Signal unavailable",
        "Indicators not ready",
        "Indicator value unavailable",
        "Entry monitor differs from strategy",
        "Invalid signal flags",
        "Invalid completed candle time",
    }
    if message in allowed:
        return message
    if message.startswith(("Historical request rejected:", "Historical API unavailable:")):
        return message.split(":", 1)[0] + ": " + safe_error(exc)
    return safe_error(exc)


def as_ist(value):
    # Angel One timestamps may be offset-aware or naive exchange-local times.
    stamp = pd.Timestamp(value)
    if pd.isna(stamp):
        raise ValueError("Invalid candle timestamp")
    if stamp.tzinfo is None:
        return stamp.tz_localize(C.IST)
    return stamp.tz_convert(C.IST)


def validate_signal_flags(signal):
    for key in ("BUY_CE", "BUY_PE", "EXIT_CE", "EXIT_PE"):
        value = signal[key]
        if not isinstance(value, (bool, np.bool_, int, np.integer, float, np.floating)):
            raise ValueError("Invalid signal flags")
        if not np.isfinite(value) or value not in (0, 1):
            raise ValueError("Invalid signal flags")


# =========================================
# LIVE STRATEGY SIGNAL MONITOR - NEW
# =========================================

def build_entry_monitor(signal, bar_end):

    def check(label, actual, reference, operator):

        actual = float(actual)

        reference = float(reference)

        if not np.isfinite(
            [actual, reference]
        ).all():

            raise ValueError(
                "Indicator value unavailable"
            )

        matched = (
            actual > reference
            if operator == ">"
            else actual < reference
        )

        return {

            "label": label,

            "actual": round(actual, 2),

            "reference": round(reference, 2),

            "matched": bool(matched)

        }


    # =====================================
    # BUY CE CONDITIONS
    # =====================================

    ce = [

        check(
            "Close > R1",
            signal["close"],
            signal["R1"],
            ">"
        ),

        check(
            "Close > Supertrend",
            signal["close"],
            signal["Supertrend"],
            ">"
        ),

        check(
            "EMA9 > EMA13",
            signal["EMA9"],
            signal["EMA13"],
            ">"
        ),

        check(
            "EMA13 > EMA50",
            signal["EMA13"],
            signal["EMA50"],
            ">"
        )

    ]


    # =====================================
    # BUY PE CONDITIONS
    # =====================================

    pe = [

        check(
            "Close < S1",
            signal["close"],
            signal["S1"],
            "<"
        ),

        check(
            "Close < Supertrend",
            signal["close"],
            signal["Supertrend"],
            "<"
        ),

        check(
            "EMA9 < EMA13",
            signal["EMA9"],
            signal["EMA13"],
            "<"
        ),

        check(
            "EMA13 < EMA50",
            signal["EMA13"],
            signal["EMA50"],
            "<"
        )

    ]


    # =====================================
    # COUNT MATCHED CONDITIONS
    # =====================================

    def summarize(checks):

        matched = sum(
            item["matched"]
            for item in checks
        )

        return {

            "matched": matched,

            "not_matched": len(checks) - matched,

            "total": len(checks),

            "checks": checks

        }


    ce_result = summarize(ce)

    pe_result = summarize(pe)


    # Verify monitor matches original strategy

    if (

        (ce_result["matched"] == 4)
        != bool(signal["BUY_CE"])

        or

        (pe_result["matched"] == 4)
        != bool(signal["BUY_PE"])

    ):

        raise ValueError(
            "Entry monitor differs from strategy"
        )


    if bool(signal["BUY_CE"]):

        entry_signal = "BUY CE"

    elif bool(signal["BUY_PE"]):

        entry_signal = "BUY PE"

    else:

        entry_signal = "NO ENTRY SIGNAL"


    return {

        "ready": True,

        "candle_end": str(bar_end),

        "signal": entry_signal,

        "ce": ce_result,

        "pe": pe_result,

        "indicators": {

            name.lower(): round(
                float(signal[name]), 2
            )

            for name in (

                "close",

                "EMA9",

                "EMA13",

                "EMA50",

                "Supertrend",

                "R1",

                "S1"

            )

        }

    }


# =========================================
# ANGEL ONE API CLASS
# =========================================

class AngelAPI:

    def __init__(self, storage):

        self.storage = storage

        self.smart_api = None
        self.auth_token = None
        self.feed_token = None

        self.socket = None
        self.ws_thread = None

        self.connected = False
        self.closing = False

        self.last_tick = None
        self.first_bar = None

        self.lock = threading.RLock()

        self.bars = {}
        self.option_quotes = {}
        self.subscribed_options = set()

        self.recovered = empty_candles()

        self.previous_high = None
        self.previous_low = None
        self.previous_close = None

        self.option_contracts = pd.DataFrame()

        self.connection_attempts = 0
        self.connection_streak = 0
        self.recovery_requests = 0

        self.healthy_since = None
        self.last_socket_error = None

        self.last_connection_attempt = float("-inf")
        self.last_recovery_attempt = float("-inf")

        self.recovery_pending = True

        self.today = now_ist().normalize()

        self.market_start = (

            self.today

            + pd.Timedelta(
                hours=9,
                minutes=15
            )

        )

        self.market_end = (

            self.today

            + pd.Timedelta(
                hours=15,
                minutes=30
            )

        )

        self.last_archive_signature = None

        self.last_evaluated_signal = None


    # =====================================
    # ANGEL ONE LOGIN
    # =====================================

    def login(self):

        credentials = [

            C.API_KEY,
            C.CLIENT_CODE,
            C.PIN,
            C.TOTP_SECRET

        ]

        if not all(credentials):

            raise RuntimeError(
                "Angel One environment variables missing"
            )

        try:

            client = SmartConnect(
                api_key=C.API_KEY
            )

            totp = pyotp.TOTP(
                C.TOTP_SECRET
            ).now()

            session = client.generateSession(

                C.CLIENT_CODE,

                C.PIN,

                totp

            )

            if (

                not isinstance(session, dict)

                or not session.get("status")

            ):

                code = safe_error(session)

                raise RuntimeError(
                    "Angel One login rejected: " + code
                )

            auth = session.get(
                "data", {}
            ).get("jwtToken")

            feed = client.getfeedToken()

            if not auth or not feed:

                raise RuntimeError(
                    "Authentication tokens unavailable"
                )

        except Exception as exc:

            code = safe_error(exc)

            logger.warning(
                "Angel One login failed: %s",
                code
            )

            raise RuntimeError(
                "Angel One login failed: " + code
            ) from None

        self.smart_api = client

        self.auth_token = auth

        self.feed_token = feed

        logger.warning(
            "Angel One Login Successful"
        )


    # =====================================
    # HISTORICAL CANDLES
    # =====================================

    def fetch_candles(self, exchange, token, interval, start, end, refresh=False):
        """Fetch verified exchange candles; cache is optional, never a source of invented data."""
        if self.smart_api is None:
            raise RuntimeError("Angel One login required")

        start = as_ist(start)
        end = as_ist(end)
        if start > end:
            raise RuntimeError("Historical API unavailable: INVALID_CANDLE_RANGE")

        params = {
            "exchange": exchange,
            "symboltoken": str(token),
            "interval": interval,
            "fromdate": start.strftime("%Y-%m-%d %H:%M"),
            "todate": end.strftime("%Y-%m-%d %H:%M"),
        }
        key = hashlib.sha256(
            json.dumps(params, sort_keys=True).encode()
        ).hexdigest()

        def parse_rows(rows):
            if not isinstance(rows, (list, tuple)):
                raise RuntimeError("Historical API unavailable: INVALID_RESPONSE")
            if not rows:
                return empty_candles()
            try:
                df = pd.DataFrame(
                    rows, columns=["datetime", "open", "high", "low", "close", "volume"]
                )
                df["datetime"] = pd.DatetimeIndex(
                    [as_ist(value) for value in df["datetime"]]
                )
                for name in list(C.OHLC) + ["volume"]:
                    df[name] = pd.to_numeric(df[name], errors="coerce")
                df = df.set_index("datetime").sort_index()
                df = df.loc[(df.index >= start) & (df.index <= end)]
                if df.index.has_duplicates:
                    raise RuntimeError("Historical API unavailable: DUPLICATE_CANDLES")
                checked = valid_candles(df)
                if len(checked) != len(df):
                    raise RuntimeError("Historical API unavailable: INVALID_CANDLE_DATA")
                return checked
            except RuntimeError:
                raise
            except Exception:
                raise RuntimeError("Historical API unavailable: INVALID_CANDLE_DATA") from None

        # Read only when the caller explicitly permits a cache hit (closed sessions).
        # A corrupt/unavailable cache must not prevent a fresh broker request.
        if not refresh:
            try:
                cached_rows = self.storage.get_cache(key)
                if cached_rows:
                    cached = parse_rows(cached_rows)
                    if not cached.empty:
                        return cached
            except Exception:
                logger.warning("Historical cache unavailable; fetching Angel One data")

        time.sleep(max(0.0, float(C.REQUEST_DELAY)))

        try:
            response = self.smart_api.getCandleData(params)
        except Exception as exc:
            code = safe_error(exc)
            logger.warning("Historical API failed: %s", code)
            raise RuntimeError("Historical API unavailable: " + code) from None

        if not isinstance(response, dict):
            raise RuntimeError("Historical API unavailable: INVALID_RESPONSE")
        if not response.get("status"):
            code = safe_error(response)
            logger.warning("Historical request rejected: %s", code)
            raise RuntimeError("Historical request rejected: " + code)

        rows = response.get("data")
        if rows is None:
            rows = []
        frame = parse_rows(rows)

        # Do not persist incomplete/live-range responses as reusable closed data.
        # Current-session callers always use refresh=True.
        if not refresh and not frame.empty:
            try:
                self.storage.put_cache(key, rows)
            except Exception:
                logger.warning("Historical cache write unavailable; using verified API data")

        return frame


    # =====================================
    # PREVIOUS SESSION PIVOTS
    # =====================================

    def load_previous_pivots(
        self,
        previous_date
    ):

        previous_date = pd.Timestamp(
            previous_date
        ).date()

        df = self.fetch_candles(

            C.EXCHANGE,

            C.NIFTY_TOKEN,

            "ONE_DAY",

            f"{previous_date} 00:00",

            f"{previous_date} 23:59"

        )

        df = df[
            df.index.date == previous_date
        ]

        if len(df) != 1:

            raise RuntimeError(
                "Previous session candle unavailable"
            )

        candle = df.iloc[-1]

        self.previous_high = float(
            candle["high"]
        )

        self.previous_low = float(
            candle["low"]
        )

        self.previous_close = float(
            candle["close"]
        )

        print(
            "Previous Session:",
            previous_date
        )

        print("Pivot Data Ready")


    # =====================================
    # LOAD OPTION CONTRACTS
    # =====================================

    def load_option_contracts(self):

        records = []

        with requests.get(

            INSTRUMENT_URL,

            stream=True,

            timeout=90

        ) as response:

            response.raise_for_status()

            response.raw.decode_content = True

            for row in ijson.items(
                response.raw,
                "item"
            ):

                if (

                    row.get("name") == "NIFTY"

                    and row.get("exch_seg") == "NFO"

                    and row.get("instrumenttype")
                    == "OPTIDX"

                ):

                    records.append(row)

        options = pd.DataFrame(records)

        if options.empty:

            raise RuntimeError(
                "NIFTY contracts unavailable"
            )

        options["expiry_date"] = pd.to_datetime(

            options["expiry"],

            format="%d%b%Y",

            errors="coerce"

        ).dt.date

        options["strike_price"] = pd.to_numeric(

            options["strike"],

            errors="coerce"

        ) / 100

        options["option_type"] = (
            options["symbol"].str[-2:]
        )

        options = options[

            options["expiry_date"]
            >= self.today.date()

        ]

        if options.empty:

            raise RuntimeError(
                "No active NIFTY option contracts"
            )

        nearest_expiry = (
            options["expiry_date"].min()
        )

        if (

            nearest_expiry - self.today.date()

        ).days > 7:

            raise RuntimeError(
                "Nearest weekly expiry not verified"
            )

        self.option_contracts = options[

            options["expiry_date"]
            == nearest_expiry

        ].copy()

        print("Option Contracts Ready")

        print(
            "Nearest Expiry:",
            nearest_expiry
        )


    # =====================================
    # SELECT ATM OPTION CONTRACT
    # =====================================

    def select_contract(
        self,
        side,
        spot_price
    ):

        strike = get_atm_strike(
            spot_price
        )

        match = self.option_contracts[

            (
                self.option_contracts["strike_price"]
                == strike
            )

            &

            (
                self.option_contracts["option_type"]
                == side
            )

        ]

        if len(match) != 1:

            raise RuntimeError(
                f"Contract missing: {strike} {side}"
            )

        contract = match.iloc[0]

        if int(contract["lotsize"]) != C.QUANTITY:

            raise RuntimeError(
                "Current exchange lot size differs "
                "from configured quantity"
            )

        if contract["expiry_date"] < now_ist().date():

            raise RuntimeError(
                "Option contract expired"
            )

        return contract


    # =====================================
    # EXCHANGE TIMESTAMP
    # =====================================

    def exchange_time(self, value):

        if not isinstance(

            value,

            (
                int,
                float,
                np.integer,
                np.floating
            )

        ):

            raise ValueError(
                "Invalid exchange timestamp"
            )

        ts = pd.to_datetime(

            value,

            unit="ms",

            utc=True

        ).tz_convert(C.IST)

        if pd.isna(ts):

            raise ValueError(
                "Missing exchange timestamp"
            )

        return ts


    # =====================================
    # VERIFY FRESH MARKET DATA
    # =====================================

    def is_fresh(
        self,
        timestamp,
        max_age
    ):

        if timestamp is None:

            return False

        now = now_ist()

        age = (
            now - timestamp
        ).total_seconds()

        return (

            timestamp.date() == now.date()

            and -5 <= age <= max_age

        )


    # =====================================
    # VERIFIED COMPLETED CANDLES
    # =====================================

    def get_completed_bars(
        self,
        bar_end
    ):

        with self.lock:

            rows = {

                ts: {

                    k: bar[k]

                    for k in C.OHLC + ["volume"]

                }

                for ts, bar in self.bars.items()

                if ts + BAR_DURATION <= bar_end

                and (

                    bar["first"] - ts

                ).total_seconds() <= C.WS_GAP_SECONDS

                and (

                    ts + BAR_DURATION - bar["last"]

                ).total_seconds() <= C.WS_GAP_SECONDS

            }

        if not rows:

            return empty_candles()

        frame = pd.DataFrame.from_dict(

            rows,

            orient="index"

        ).sort_index()

        frame.index = pd.DatetimeIndex(

            frame.index,

            name="datetime"

        )

        return valid_candles(frame)


    # =====================================
    # CLEAN RECOVERED CANDLES
    # =====================================

    def clean_recovery(
        self,
        frame,
        cutoff
    ):

        if frame.empty:

            return empty_candles()

        frame = frame.copy()

        frame = frame[

            (frame.index >= self.market_start)

            & (frame.index < cutoff)

            & (frame.index < self.market_end)

            & (
                frame.index
                == frame.index.floor("5min")
            )

        ]

        frame = frame[

            ~frame.index.duplicated(
                keep="last"
            )

        ].sort_index()

        return valid_candles(frame)


    # =====================================
    # COMBINE RECOVERED & LIVE CANDLES
    # =====================================

    def combined_candles(
        self,
        cutoff
    ):

        with self.lock:

            frame = pd.concat([

                self.recovered,

                self.get_completed_bars(cutoff)

            ])

            return self.clean_recovery(
                frame,
                cutoff
            )


    # =====================================
    # CLEAR WEBSOCKET FEED
    # =====================================

    def clear_feed(self):

        with self.lock:

            cutoff = now_ist().floor("5min")

            self.recovered = (
                self.combined_candles(cutoff)
            )

            self.connected = False

            self.healthy_since = None

            self.last_tick = None

            self.first_bar = None

            self.bars.clear()

            self.option_quotes.clear()

            self.subscribed_options.clear()

            self.recovery_pending = True


    # =====================================
    # WEBSOCKET OPEN
    # =====================================

    def on_open(self, wsapp):

        with self.lock:

            if self.closing:

                return

            self.clear_feed()

        try:

            self.socket.subscribe(

                "niftylive1",

                1,

                [

                    {

                        "exchangeType": 1,

                        "tokens": [C.NIFTY_TOKEN]

                    }

                ]

            )

            with self.lock:

                if self.closing:

                    return

                self.first_bar = max(

                    self.market_start,

                    now_ist().ceil("5min")

                )

                self.connected = True

                self.recovery_pending = True

                self.last_socket_error = None

            logger.warning(
                "WebSocket Connected"
            )

        except Exception as exc:

            self.clear_feed()

            self.last_socket_error = safe_error(exc)

            logger.warning(

                "WebSocket subscription failed: %s",

                self.last_socket_error

            )


    # =====================================
    # LIVE WEBSOCKET DATA
    # =====================================

    def on_data(self, wsapp, message):

        try:

            token = str(
                message["token"]
            )

            exchange = int(
                message["exchange_type"]
            )

            timestamp = self.exchange_time(
                message["exchange_timestamp"]
            )

            price = float(

                message["last_traded_price"]

            ) / 100

            if (

                not np.isfinite(price)

                or price <= 0

                or not self.is_fresh(
                    timestamp,
                    C.WS_GAP_SECONDS
                )

            ):

                return

            if not (

                self.market_start
                <= timestamp
                < self.market_end

            ):

                return

            with self.lock:

                if not self.connected or self.closing:

                    return


                # =========================
                # NIFTY SPOT DATA
                # =========================

                if (

                    exchange == 1

                    and token == C.NIFTY_TOKEN

                ):

                    if (

                        self.last_tick is not None

                        and timestamp < self.last_tick

                    ):

                        return

                    if (

                        self.last_tick is not None

                        and (

                            timestamp - self.last_tick

                        ).total_seconds()
                        > C.WS_GAP_SECONDS

                    ):

                        self.healthy_since = None

                        self.recovered = (
                            self.combined_candles(
                                timestamp.floor("5min")
                            )
                        )

                        self.bars.clear()

                        self.first_bar = (
                            timestamp.ceil("5min")
                        )

                        self.recovery_pending = True

                    self.last_tick = timestamp

                    bucket = timestamp.floor("5min")

                    if (

                        self.first_bar is None

                        or bucket < self.first_bar

                    ):

                        return

                    candle = self.bars.get(bucket)

                    if candle is None:

                        self.bars[bucket] = {

                            "open": price,

                            "high": price,

                            "low": price,

                            "close": price,

                            "volume": 0,

                            "first": timestamp,

                            "last": timestamp

                        }

                    else:

                        candle["high"] = max(
                            candle["high"],
                            price
                        )

                        candle["low"] = min(
                            candle["low"],
                            price
                        )

                        candle["close"] = price

                        candle["last"] = timestamp


                # =========================
                # LIVE OPTION PREMIUM
                # =========================

                elif (

                    exchange == 2

                    and token in self.subscribed_options

                ):

                    trade_time = self.exchange_time(

                        message["last_traded_timestamp"]

                    )

                    if not self.is_fresh(

                        trade_time,

                        C.QUOTE_MAX_AGE

                    ):

                        return

                    if not (

                        self.market_start
                        <= trade_time
                        < self.market_end

                    ):

                        return

                    old = self.option_quotes.get(token)

                    if (

                        old is None

                        or trade_time >= old["trade_time"]

                    ):

                        self.option_quotes[token] = {

                            "price": price,

                            "trade_time": trade_time,

                            "feed_time": timestamp

                        }

        except (

            KeyError,

            ValueError,

            TypeError,

            OverflowError

        ):

            return


    # =====================================
    # WEBSOCKET ERROR
    # =====================================

    def on_error(self, *args):

        self.clear_feed()

        error = args[-1] if args else None

        self.last_socket_error = safe_error(error)

        logger.warning(

            "WebSocket Error: %s",

            self.last_socket_error

        )


    # =====================================
    # WEBSOCKET CLOSE
    # =====================================

    def on_close(self, *args):

        self.clear_feed()

        logger.warning(
            "WebSocket Disconnected"
        )


    # =====================================
    # SOCKET THREAD
    # =====================================

    def run_socket(self):

        try:

            self.socket.connect()

        except Exception as exc:

            self.last_socket_error = safe_error(exc)

            logger.warning(

                "WebSocket connect failed: %s",

                self.last_socket_error

            )

        finally:

            self.clear_feed()

            logger.warning(
                "WebSocket thread exited"
            )


    # =====================================
    # START WEBSOCKET
    # =====================================

    def start_websocket(self):

        if (

            self.ws_thread is not None

            and self.ws_thread.is_alive()

        ):

            raise RuntimeError(
                "Existing socket thread still running"
            )

        limit = int(C.MAX_SOCKET_STARTS)

        if limit < 1:

            raise RuntimeError(
                "MAX_SOCKET_STARTS must be positive"
            )

        if self.connection_streak >= limit:

            return False

        if not self.auth_token or not self.feed_token:

            raise RuntimeError(
                "WebSocket authentication required"
            )

        self.connection_attempts += 1

        self.connection_streak += 1

        self.last_connection_attempt = (
            time.monotonic()
        )

        self.closing = False

        self.socket = SmartWebSocketV2(

            self.auth_token,

            C.API_KEY,

            C.CLIENT_CODE,

            self.feed_token,

            max_retry_attempt=0

        )

        self.socket.on_open = self.on_open

        self.socket.on_data = self.on_data

        self.socket.on_error = self.on_error

        self.socket.on_close = self.on_close

        self.ws_thread = threading.Thread(

            target=self.run_socket,

            daemon=True,

            name="angel-websocket"

        )

        logger.warning(

            "WebSocket Attempt: %s / %s",

            self.connection_streak,

            limit

        )

        self.ws_thread.start()

        return True


    # =====================================
    # STOP WEBSOCKET
    # =====================================

    def stop_websocket(self):

        with self.lock:

            self.closing = True

            self.clear_feed()

        if self.socket is not None:

            try:

                self.socket.close_connection()

            except Exception as exc:

                logger.warning(

                    "WebSocket close warning: %s",

                    safe_error(exc)

                )

        if (

            self.ws_thread is not None

            and self.ws_thread.is_alive()

        ):

            if self.ws_thread is threading.current_thread():

                return False

            self.ws_thread.join(
                timeout=5
            )

        stopped = (

            self.ws_thread is None

            or not self.ws_thread.is_alive()

        )

        if stopped:

            self.socket = None

            self.ws_thread = None

        else:

            logger.warning(
                "Old socket still alive; reconnect blocked"
            )

        return stopped


    # =====================================
    # AUTOMATIC WEBSOCKET RECOVERY
    # =====================================

    def service_connection(self):

        now = now_ist()

        if (

            now.date() != self.today.date()

            or now >= self.market_end

        ):

            return

        monotonic = time.monotonic()

        with self.lock:

            connected = self.connected

            last = self.last_tick

            fresh = self.is_fresh(

                last,

                C.WS_GAP_SECONDS

            )

            stale = (

                now > self.market_start
                + pd.Timedelta(seconds=60)

                and not self.is_fresh(last, 60)

            )

            if connected and not stale:

                if fresh:

                    if self.healthy_since is None:

                        self.healthy_since = monotonic

                    elif (

                        monotonic - self.healthy_since

                        >= STABLE_FEED_SECONDS

                    ):

                        self.connection_streak = 0

                else:

                    self.healthy_since = None

                return

            self.healthy_since = None

        limit = int(C.MAX_SOCKET_STARTS)

        if limit < 1:

            raise RuntimeError(
                "MAX_SOCKET_STARTS must be positive"
            )

        exhausted = (
            self.connection_streak >= limit
        )

        delay = min(

            300,

            30 * 2 ** min(

                4,

                max(0, self.connection_streak - 1)

            )

        )

        if exhausted:

            delay = max(
                delay,
                RECONNECT_COOLDOWN
            )

        if (

            monotonic - self.last_connection_attempt
            < delay

        ):

            return

        if not self.stop_websocket():

            self.last_connection_attempt = monotonic

            return

        if exhausted:

            self.last_connection_attempt = monotonic

            logger.warning(
                "WebSocket cooldown completed; refreshing login"
            )

            try:

                self.login()

            except Exception as exc:

                logger.warning(

                    "WebSocket login refresh failed: %s",

                    safe_error(exc)

                )

                return

            self.connection_streak = 0

        self.start_websocket()


    # =====================================
    # RECOVER SAVED DATABASE CANDLES
    # =====================================

    def load_saved_candles(self):

        saved = self.storage.load_candles(

            str(self.today.date())

        )

        with self.lock:

            self.recovered = self.clean_recovery(

                pd.concat([self.recovered, saved]),

                now_ist().floor("5min")

            )

        print(

            "Saved Candles Recovered:",

            len(self.recovered)

        )


    # =====================================
    # SAVE CANDLES TO DATABASE
    # =====================================

    def archive_candles(self):

        cutoff = now_ist().floor("5min")

        frame = self.combined_candles(
            cutoff
        )

        if frame.empty:

            return

        signature = (

            len(frame),

            frame.index[-1]

        )

        if signature == self.last_archive_signature:

            return

        self.storage.save_candles(

            str(self.today.date()),

            frame

        )

        self.last_archive_signature = signature


    # =====================================
    # RECOVER MISSING CANDLES
    # =====================================

    def recover_missing(
        self,
        frame,
        bar_end
    ):

        expected = pd.date_range(

            self.market_start,

            bar_end - BAR_DURATION,

            freq="5min",

            tz=C.IST

        )

        missing = expected.difference(
            frame.index
        )

        if not len(missing):

            self.recovery_pending = False

            return frame

        if (

            not C.ALLOW_REST_RECOVERY

            or self.recovery_requests
            >= C.MAX_RECOVERY_REQUESTS

            or now_ist().time() > C.LAST_ENTRY

        ):

            self.recovery_pending = False

            return frame

        self.recovery_pending = True

        if (

            not self.connected

            or self.first_bar is None

            or bar_end < self.first_bar

        ):

            return frame

        if (

            time.monotonic()
            - self.last_recovery_attempt
            < RECOVERY_DELAY

        ):

            return frame

        self.recovery_requests += 1

        self.last_recovery_attempt = (
            time.monotonic()
        )

        try:

            recovered = self.fetch_candles(

                C.EXCHANGE,

                C.NIFTY_TOKEN,

                C.INTERVAL,

                missing[0],

                missing[-1]
                + pd.Timedelta(minutes=4),

                refresh=True

            )

            frame = self.clean_recovery(

                pd.concat([frame, recovered]),

                bar_end

            )

            self.recovery_pending = (

                len(
                    expected.difference(frame.index)
                ) > 0

            )

            logger.warning(

                "Historical Candles Recovered: %s",

                len(recovered)

            )

        except Exception as exc:

            self.recovery_pending = True

            logger.warning(

                "Candle recovery unavailable: %s",

                safe_error(exc)

            )

        return frame


    # =====================================
    # CONTINUOUS VERIFIED CANDLES
    # =====================================

    def continuous_candles(
        self,
        frame,
        bar_end
    ):

        last_open = bar_end - BAR_DURATION

        first_open = last_open

        while first_open in frame.index:

            first_open -= BAR_DURATION

        expected = pd.date_range(

            first_open + BAR_DURATION,

            last_open,

            freq="5min",

            tz=C.IST

        )

        return frame.reindex(expected)


    # =====================================
    # ORIGINAL STRATEGY SIGNAL
    # =====================================

    def get_signal(
        self,
        bar_end
    ):

        if (

            not self.connected

            or not self.is_fresh(

                self.last_tick,

                C.WS_GAP_SECONDS

            )

        ):

            raise RuntimeError(
                "NIFTY WebSocket disconnected or stale"
            )

        frame = self.combined_candles(
            bar_end
        )

        frame = self.recover_missing(

            frame,

            bar_end

        )

        with self.lock:

            self.recovered = self.clean_recovery(

                pd.concat([self.recovered, frame]),

                bar_end

            )

            frame = self.recovered.copy()

        current = self.continuous_candles(

            frame,

            bar_end

        )

        if len(current) < C.MIN_WARMUP_CANDLES:

            raise RuntimeError(

                f"Warmup: {len(current)}/"
                f"{C.MIN_WARMUP_CANDLES}"

            )

        if len(valid_candles(current)) != len(current):

            raise RuntimeError(
                "Invalid candle data"
            )

        if None in [

            self.previous_high,

            self.previous_low,

            self.previous_close

        ]:

            raise RuntimeError(
                "Previous session pivot data missing"
            )

        signals = calculate_strategy(

            current,

            self.previous_high,

            self.previous_low,

            self.previous_close

        )

        if bar_end not in signals.index:

            raise RuntimeError(
                "Signal unavailable"
            )

        signal = signals.loc[bar_end]

        if not np.isfinite(

            signal[[

                "close",

                "EMA9",

                "EMA13",

                "EMA50",

                "Supertrend",

                "R1",

                "S1"

            ]].astype(float)

        ).all():

            raise RuntimeError(
                "Indicators not ready"
            )

        if (

            not self.connected

            or not self.is_fresh(

                self.last_tick,

                C.WS_GAP_SECONDS

            )

        ):

            raise RuntimeError(
                "Feed became stale during calculation"
            )


        # Save last actual engine evaluation

        with self.lock:

            self.last_evaluated_signal = {

                "candle_end": str(bar_end),

                "buy_ce": bool(signal["BUY_CE"]),

                "buy_pe": bool(signal["BUY_PE"])

            }

        return signal


    # =====================================
    # LIVE OPTION PREMIUM
    # =====================================

    def get_live_premium(
        self,
        token,
        not_before=None
    ):

        token = str(token)

        with self.lock:

            if not self.connected:

                raise RuntimeError(
                    "WebSocket disconnected"
                )

            subscribe = (
                token not in self.subscribed_options
            )

            if subscribe:

                self.subscribed_options.add(token)

        if subscribe:

            try:

                self.socket.subscribe(

                    uuid.uuid4().hex[:10],

                    3,

                    [

                        {

                            "exchangeType": 2,

                            "tokens": [token]

                        }

                    ]

                )

            except Exception:

                with self.lock:

                    self.subscribed_options.discard(
                        token
                    )

                raise RuntimeError(
                    "Option subscription failed"
                ) from None

        deadline = (

            time.monotonic()

            + C.WS_OPTION_WAIT

        )

        while time.monotonic() < deadline:

            with self.lock:

                if not self.connected:

                    raise RuntimeError(
                        "WebSocket disconnected"
                    )

                quote = self.option_quotes.get(token)

                if (

                    quote

                    and self.is_fresh(

                        quote["feed_time"],

                        C.WS_GAP_SECONDS

                    )

                    and self.is_fresh(

                        quote["trade_time"],

                        C.QUOTE_MAX_AGE

                    )

                    and (

                        not_before is None

                        or quote["trade_time"]
                        >= not_before

                    )

                ):

                    return quote["price"]

            time.sleep(0.2)

        raise RuntimeError(
            "Fresh option premium unavailable"
        )


    # =====================================
    # LIVE DASHBOARD STATUS - UPDATED
    # =====================================

    def get_status(self):

        now = now_ist()

        cutoff = min(

            now.floor("5min"),

            self.market_end

        )

        frame = self.combined_candles(
            cutoff
        )

        continuous = self.continuous_candles(

            frame,

            cutoff

        )


        # =================================
        # LIVE STRATEGY MONITOR
        # =================================

        monitor = {

            "ready": False,

            "candle_end": str(cutoff),

            "message": "Waiting for verified candles"

        }

        try:

            if len(continuous) < C.MIN_WARMUP_CANDLES:

                monitor["message"] = (

                    f"Warmup: {len(continuous)}/"
                    f"{C.MIN_WARMUP_CANDLES}"

                )

            elif (

                len(valid_candles(continuous))
                != len(continuous)

            ):

                monitor["message"] = (
                    "Invalid candle data"
                )

            elif None in [

                self.previous_high,

                self.previous_low,

                self.previous_close

            ]:

                monitor["message"] = (
                    "Waiting for pivot data"
                )

            else:

                signals = calculate_strategy(

                    continuous,

                    self.previous_high,

                    self.previous_low,

                    self.previous_close

                )

                if cutoff in signals.index:

                    monitor = build_entry_monitor(

                        signals.loc[cutoff],

                        cutoff

                    )

                else:

                    monitor["message"] = (
                        "Latest completed candle unavailable"
                    )

        except Exception as exc:

            monitor = {

                "ready": False,

                "candle_end": str(cutoff),

                "message": (

                    "Signal monitor unavailable: "

                    + type(exc).__name__

                )

            }


        # =================================
        # RETURN DASHBOARD DATA
        # =================================

        with self.lock:

            monitor["feed_fresh"] = bool(

                self.connected

                and self.market_start <= now < self.market_end

                and self.is_fresh(

                    self.last_tick,

                    C.WS_GAP_SECONDS

                )

            )

            monitor["entry_window"] = bool(

                now.date() == self.today.date()

                and C.ENTRY_START

                <= now.floor("min").time()

                <= C.LAST_ENTRY

            )

            monitor["last_evaluated"] = (
                self.last_evaluated_signal
            )

            return {

                "websocket_connected":
                    self.connected,

                "last_tick": (

                    str(self.last_tick)

                    if self.last_tick is not None

                    else None

                ),

                "completed_candles":
                    len(continuous),

                "required_candles":
                    C.MIN_WARMUP_CANDLES,

                "connection_attempts":
                    self.connection_attempts,

                "connection_streak":
                    self.connection_streak,

                "recovery_requests":
                    self.recovery_requests,

                "last_socket_error":
                    self.last_socket_error,

                "entry_monitor":
                    monitor

            }

# =========================================
# ANGEL ONE - NO LOCAL WARMUP COLLECTION
# =========================================

class AngelOnlyAPI(AngelAPI):

    HISTORY_DAYS = 7
    HISTORY_MINIMUM = C.EMA_SLOW

    def __init__(self, storage):
        super().__init__(storage)
        self.history = empty_candles()
        self.latest_signal = None
        self.latest_signal_bar = None
        self.history_status = "Waiting for Angel One indicator data"
        self.history_seed_ready = False
        self.history_seed_force_refresh = False
        self.history_lock = threading.RLock()


    # =====================================
    # DISABLE LOCAL CANDLE COLLECTION
    # =====================================

    def combined_candles(self, cutoff):

        return empty_candles()


    def archive_candles(self):

        return


    def recover_missing(self, frame, bar_end):

        return frame


    # =====================================
    # LIVE WEBSOCKET
    # =====================================

    def on_data(self, wsapp, message):
        try:
            if (
                int(message["exchange_type"]) == 1
                and str(message["token"]) == str(C.NIFTY_TOKEN)
            ):
                timestamp = self.exchange_time(message["exchange_timestamp"])
                price = float(message["last_traded_price"]) / 100
                if not np.isfinite(price) or price <= 0:
                    return
                if not self.is_fresh(timestamp, C.WS_GAP_SECONDS):
                    return
                if not self.market_start <= timestamp < self.market_end:
                    return
                with self.lock:
                    if self.connected and not self.closing:
                        if self.last_tick is None or timestamp >= self.last_tick:
                            self.last_tick = timestamp
                return
        except (KeyError, ValueError, TypeError, OverflowError):
            return
        return super().on_data(wsapp, message)


    # =====================================
    # AUTOMATIC HISTORICAL DATA
    # =====================================

    def update_history(self, bar_end):
        """Load verified previous sessions once, then request only missing closed bars."""
        bar_end = as_ist(bar_end)
        if (
            bar_end != bar_end.floor("5min")
            or not self.market_start < bar_end <= self.market_end
            or bar_end > now_ist().floor("5min")
        ):
            raise RuntimeError("Invalid completed candle time")

        if C.INTERVAL != "FIVE_MINUTE":
            raise RuntimeError("Historical API unavailable: INVALID_HISTORY_INTERVAL")

        last_open = bar_end - BAR_DURATION
        expected = pd.date_range(self.market_start, last_open, freq="5min")

        def sanitize(frame):
            if frame.empty:
                empty = empty_candles()
                empty.index = pd.DatetimeIndex([], tz=C.IST, name="datetime")
                return empty
            frame = frame[~frame.index.duplicated(keep="last")].sort_index()
            minutes = frame.index.hour * 60 + frame.index.minute
            frame = frame.loc[
                (frame.index < bar_end)
                & (frame.index.weekday < 5)
                & (minutes >= 555)
                & (minutes < 930)
                & (frame.index == frame.index.floor("5min"))
            ]
            return valid_candles(frame)

        def retain(frame):
            with self.lock:
                self.history = frame
                self.history_status = (
                    f"Angel One indicator candles verified: {len(frame)}"
                )

        with self.history_lock:
            with self.lock:
                history = self.history.copy()

            # Previous completed sessions: reusable broker-verified cache.
            # Keep the seed even if a later today's-candle request fails.
            if not self.history_seed_ready:
                start = self.today - pd.Timedelta(days=self.HISTORY_DAYS) + pd.Timedelta(hours=9, minutes=15)
                end = self.today - pd.Timedelta(days=1) + pd.Timedelta(hours=15, minutes=29)
                previous = self.fetch_candles(
                    C.EXCHANGE, C.NIFTY_TOKEN, C.INTERVAL, start, end,
                    refresh=self.history_seed_force_refresh
                )
                history = sanitize(pd.concat([history, previous]))
                retain(history)
                prior = history.loc[history.index < self.market_start]
                if len(prior) < self.HISTORY_MINIMUM:
                    # Do not repeatedly consume a cached partial seed.
                    self.history_seed_force_refresh = True
                    raise RuntimeError("Insufficient historical indicator data")
                self.history_seed_ready = True

            # Current session: never use the persistent request cache.
            # For restart recovery, request 09:15 through current bar.
            # On subsequent bars, fetch only from the earliest gap.
            missing = expected.difference(history.index)
            if len(missing):
                fetched = self.fetch_candles(
                    C.EXCHANGE, C.NIFTY_TOKEN, C.INTERVAL,
                    missing[0], bar_end - pd.Timedelta(minutes=1),
                    refresh=True
                )
                history = sanitize(pd.concat([history, fetched]))
                retain(history)

            frame = history.loc[history.index < bar_end].copy()
            if len(frame) < self.HISTORY_MINIMUM:
                raise RuntimeError("Insufficient historical indicator data")
            if last_open not in frame.index:
                raise RuntimeError("Latest completed candle unavailable")
            if len(expected.difference(frame.index)):
                raise RuntimeError("Historical session candles missing")

            return frame


    # =====================================
    # INITIALIZE HISTORY AUTOMATICALLY
    # =====================================

    def load_saved_candles(self):
        # Compatibility with previous PaperEngine versions.
        # No waiting for locally generated candles.
        cutoff = min(now_ist().floor("5min"), self.market_end)
        if cutoff <= self.market_start:
            return
        try:
            self.update_history(cutoff)
        except Exception as exc:
            with self.lock:
                self.history_status = "Angel One history unavailable: " + history_error(exc)
            logger.warning("%s", self.history_status)


    # =====================================
    # DIRECT STRATEGY SIGNAL
    # =====================================

    def get_signal(self, bar_end):
        bar_end = as_ist(bar_end)
        try:
            if not self.connected or not self.is_fresh(self.last_tick, C.WS_GAP_SECONDS):
                raise RuntimeError("NIFTY WebSocket disconnected or stale")

            frame = self.update_history(bar_end)

            if None in (self.previous_high, self.previous_low, self.previous_close):
                raise RuntimeError("Previous session pivot data missing")

            signals = calculate_strategy(
                frame, self.previous_high, self.previous_low, self.previous_close
            )
            # calculate_strategy in the supplied project returns candle-close timestamps.
            if bar_end not in signals.index or signals.index.has_duplicates:
                raise RuntimeError("Signal unavailable")

            signal = signals.loc[bar_end]
            validate_signal_flags(signal)
            monitor = build_entry_monitor(signal, bar_end)

            if not self.connected or not self.is_fresh(self.last_tick, C.WS_GAP_SECONDS):
                raise RuntimeError("Feed became stale during calculation")

            with self.lock:
                self.latest_signal = signal.copy()
                self.latest_signal_bar = bar_end
                self.last_evaluated_signal = {
                    "candle_end": str(bar_end),
                    "buy_ce": bool(signal["BUY_CE"]),
                    "buy_pe": bool(signal["BUY_PE"]),
                }
                self.history_status = (
                    f"Indicator data ready | {monitor['signal']}"
                )

            logger.warning(
                "SIGNAL CHECKED | %s | CE=%s/4 | PE=%s/4",
                bar_end, monitor["ce"]["matched"], monitor["pe"]["matched"]
            )
            return signal

        except Exception as exc:
            message = history_error(exc)
            with self.lock:
                self.latest_signal = None
                self.latest_signal_bar = None
                self.history_status = "Signal unavailable: " + message
            logger.warning("Angel One signal unavailable: %s", message)
            raise


    # =====================================
    # LIVE DASHBOARD
    # =====================================

    def get_status(self):
        now = now_ist()
        cutoff = min(now.floor("5min"), self.market_end)
        with self.lock:
            fresh = bool(
                self.connected
                and self.market_start <= now < self.market_end
                and self.is_fresh(self.last_tick, C.WS_GAP_SECONDS)
            )
            monitor = {
                "ready": False,
                "candle_end": str(cutoff),
                "message": self.history_status if fresh else "Waiting for fresh WebSocket data",
            }
            if fresh and self.latest_signal_bar is not None and self.latest_signal_bar != cutoff:
                monitor["message"] = "Waiting for latest completed candle"
            if (
                fresh
                and self.latest_signal_bar == cutoff
                and self.latest_signal is not None
            ):
                monitor = build_entry_monitor(self.latest_signal, cutoff)

            monitor["feed_fresh"] = fresh
            # Entry window is based on configured timing; the engine also checks
            # the one-minute signal deadline, paper wallet and risk state.
            monitor["entry_window"] = bool(
                now.date() == self.today.date()
                and self.market_start <= now < self.market_end
                and C.ENTRY_START <= now.floor("min").time() <= C.LAST_ENTRY
                and now.time() < C.SQUARE_OFF
            )
            monitor["last_evaluated"] = self.last_evaluated_signal

            return {
                "signal_source": "ANGEL_ONE",
                "websocket_connected": self.connected,
                "last_tick": str(self.last_tick) if self.last_tick is not None else None,
                "completed_candles": len(self.history),
                "required_candles": self.HISTORY_MINIMUM,
                "local_warmup_required": False,
                "history_status": self.history_status,
                "connection_attempts": self.connection_attempts,
                "connection_streak": self.connection_streak,
                "recovery_requests": 0,
                "last_socket_error": self.last_socket_error,
                "entry_monitor": monitor,
            }


# =========================================
# ACTIVATE ANGEL ONE ONLY ENGINE
# =========================================

AngelAPI = AngelOnlyAPI
