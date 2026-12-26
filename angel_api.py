# =========================================
# ANGEL ONE API & WEBSOCKET ENGINE
# =========================================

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
# GENERAL SETTINGS
# =========================================

logzero.loglevel(logging.CRITICAL)

INSTRUMENT_URL = (
    "https://margincalculator.angelone.in/"
    "OpenAPI_File/files/OpenAPIScripMaster.json"
)

BAR_DURATION = pd.Timedelta(minutes=5)


def now_ist():

    return pd.Timestamp.now(tz=C.IST)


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
        self.recovery_requests = 0

        self.last_connection_attempt = float("-inf")
        self.last_recovery_attempt = float("-inf")

        self.recovery_pending = True

        self.today = now_ist().normalize()

        self.market_start = self.today + pd.Timedelta(
            hours=9,
            minutes=15
        )

        self.market_end = self.today + pd.Timedelta(
            hours=15,
            minutes=30
        )

        self.last_archive_signature = None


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

            self.smart_api = SmartConnect(
                api_key=C.API_KEY
            )

            totp = pyotp.TOTP(
                C.TOTP_SECRET
            ).now()

            session = self.smart_api.generateSession(
                C.CLIENT_CODE,
                C.PIN,
                totp
            )

        except Exception:

            raise RuntimeError(
                "Angel One login request failed"
            ) from None

        if (
            not isinstance(session, dict)
            or not session.get("status")
        ):

            raise RuntimeError(
                "Angel One login unsuccessful"
            )

        self.auth_token = session["data"]["jwtToken"]

        self.feed_token = self.smart_api.getfeedToken()

        if not self.auth_token or not self.feed_token:

            raise RuntimeError(
                "Authentication tokens unavailable"
            )

        print("Angel One Login Successful")


    # =====================================
    # HISTORICAL CANDLE REQUEST
    # =====================================

    def fetch_candles(
        self,
        exchange,
        token,
        interval,
        start,
        end,
        refresh=False
    ):

        if self.smart_api is None:

            raise RuntimeError(
                "Angel One login required"
            )

        params = {

            "exchange": exchange,

            "symboltoken": str(token),

            "interval": interval,

            "fromdate": pd.Timestamp(
                start
            ).strftime("%Y-%m-%d %H:%M"),

            "todate": pd.Timestamp(
                end
            ).strftime("%Y-%m-%d %H:%M")

        }

        key = hashlib.sha256(

            json.dumps(
                params,
                sort_keys=True
            ).encode()

        ).hexdigest()

        rows = None

        if not refresh:

            rows = self.storage.get_cache(key)

        if not rows:

            time.sleep(C.REQUEST_DELAY)

            try:

                response = self.smart_api.getCandleData(
                    params
                )

            except Exception:

                raise RuntimeError(
                    "Historical API unavailable or rate limited"
                ) from None

            if (
                not isinstance(response, dict)

                or not response.get("status")
            ):

                raise RuntimeError(
                    "Historical candle request rejected"
                )

            rows = response.get("data") or []

            if rows:

                self.storage.put_cache(
                    key,
                    rows
                )

        if not rows:

            return empty_candles()

        df = pd.DataFrame(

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

        df["datetime"] = pd.to_datetime(

            df["datetime"],

            utc=True

        ).dt.tz_convert(C.IST)

        for col in C.OHLC + ["volume"]:

            df[col] = pd.to_numeric(
                df[col],
                errors="coerce"
            )

        df = df.set_index(
            "datetime"
        ).sort_index()

        if df.index.has_duplicates:

            raise RuntimeError(
                "Duplicate historical candles"
            )

        return valid_candles(df)


    # =====================================
    # PREVIOUS SESSION PIVOT DATA
    # =====================================

    def load_previous_pivots(self, previous_date):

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

        print("Previous Session:", previous_date)

        print("Pivot Data Ready")


    # =====================================
    # DOWNLOAD OPTION CONTRACTS
    # =====================================

    def load_option_contracts(self):

        records = []

        # Streaming parser reduces memory use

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

                    and row.get("instrumenttype") == "OPTIDX"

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

        options["strike_price"] = (

            pd.to_numeric(

                options["strike"],

                errors="coerce"

            ) / 100

        )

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

        nearest_expiry = options[
            "expiry_date"
        ].min()

        if (
            nearest_expiry - self.today.date()
        ).days > 7:

            raise RuntimeError(
                "Nearest weekly expiry not verified"
            )

        self.option_contracts = options[

            options["expiry_date"] == nearest_expiry

        ].copy()

        print("Option Contracts Ready")

        print("Nearest Expiry:", nearest_expiry)


    # =====================================
    # SELECT ATM CONTRACT
    # =====================================

    def select_contract(self, side, spot_price):

        strike = get_atm_strike(spot_price)

        match = self.option_contracts[

            (
                self.option_contracts["strike_price"]
                == strike
            )

            & (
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
    # VERIFY EXCHANGE TIME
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
    # COMPLETED 5-MINUTE CANDLES
    # =====================================

    def get_completed_bars(self, bar_end):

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
    # VALIDATE RECOVERED DATA
    # =====================================

    def clean_recovery(self, frame, cutoff):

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


    def combined_candles(self, cutoff):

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
    # PRESERVE CANDLES BEFORE DISCONNECT
    # =====================================

    def clear_feed(self):

        with self.lock:

            cutoff = now_ist().floor("5min")

            self.recovered = self.combined_candles(
                cutoff
            )

            self.connected = False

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

        self.clear_feed()

        try:

            self.socket.subscribe(

                "niftylive1",

                1,

                [
                    {
                        "exchangeType": 1,

                        "tokens": [
                            C.NIFTY_TOKEN
                        ]
                    }
                ]

            )

            with self.lock:

                self.first_bar = max(

                    self.market_start,

                    now_ist().ceil("5min")

                )

                self.connected = True

                self.recovery_pending = True

            print("WebSocket Connected")

        except Exception:

            self.clear_feed()

            print("WebSocket Subscription Failed")


    # =====================================
    # RECEIVE LIVE MARKET DATA
    # =====================================

    def on_data(self, wsapp, message):

        try:

            token = str(message["token"])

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

                if not self.connected:

                    return


                # =========================
                # NIFTY CANDLE FORMATION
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

                        self.recovered = (
                            self.combined_candles(
                                timestamp.floor("5min")
                            )
                        )

                        self.bars.clear()

                        self.first_bar = timestamp.ceil(
                            "5min"
                        )

                        self.recovery_pending = True


                    self.last_tick = timestamp

                    bucket = timestamp.floor(
                        "5min"
                    )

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
                # OPTION PREMIUM
                # =========================

                elif (

                    exchange == 2

                    and token in self.subscribed_options

                ):

                    trade_time = self.exchange_time(

                        message[
                            "last_traded_timestamp"
                        ]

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
    # WEBSOCKET ERROR / CLOSE
    # =====================================

    def on_error(self, *args):

        self.clear_feed()

        print("WebSocket Error")


    def on_close(self, *args):

        self.clear_feed()

        print("WebSocket Disconnected")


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

        if (
            self.connection_attempts
            >= C.MAX_SOCKET_STARTS
        ):

            return False

        self.connection_attempts += 1

        self.last_connection_attempt = (
            time.monotonic()
        )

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

            target=self.socket.connect,

            daemon=True

        )

        self.ws_thread.start()

        print(

            "WebSocket Attempt:",

            self.connection_attempts,

            "/",

            C.MAX_SOCKET_STARTS

        )

        return True


    # =====================================
    # STOP WEBSOCKET
    # =====================================

    def stop_websocket(self):

        self.clear_feed()

        if self.socket is not None:

            try:

                self.socket.close_connection()

            except Exception:

                pass

        if (

            self.ws_thread is not None

            and self.ws_thread.is_alive()

        ):

            self.ws_thread.join(timeout=5)

        return (

            self.ws_thread is None

            or not self.ws_thread.is_alive()

        )


    # =====================================
    # AUTOMATIC RECONNECTION
    # =====================================

    def service_connection(self):

        now = now_ist()

        if (

            now.date() != self.today.date()

            or now >= self.market_end

        ):

            return

        with self.lock:

            connected = self.connected

            last = self.last_tick

        stale = (

            now > self.market_start
            + pd.Timedelta(seconds=60)

            and not self.is_fresh(last, 60)

        )

        if connected and not stale:

            return

        delay = 30 * (

            2 ** max(
                0,
                self.connection_attempts - 1
            )

        )

        if (

            self.connection_attempts > 0

            and time.monotonic()
            - self.last_connection_attempt < delay

        ):

            return

        if (

            self.connection_attempts
            >= C.MAX_SOCKET_STARTS

        ):

            return

        if not self.stop_websocket():

            print(
                "Old socket still running; reconnect blocked"
            )

            return

        self.start_websocket()


    # =====================================
    # LOAD SAVED CANDLES
    # =====================================

    def load_saved_candles(self):

        saved = self.storage.load_candles(

            str(self.today.date())

        )

        with self.lock:

            self.recovered = self.clean_recovery(

                pd.concat([
                    self.recovered,
                    saved
                ]),

                now_ist().floor("5min")

            )

        print(

            "Saved Candles Recovered:",

            len(self.recovered)

        )


    # =====================================
    # SAVE VERIFIED CANDLES
    # =====================================

    def archive_candles(self):

        cutoff = now_ist().floor("5min")

        frame = self.combined_candles(cutoff)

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

    def recover_missing(self, frame, bar_end):

        if not self.recovery_pending:

            return frame

        expected = pd.date_range(

            self.market_start,

            bar_end - BAR_DURATION,

            freq="5min",

            tz=C.IST

        )

        missing = expected.difference(
            frame.index
        )

        if len(missing) == 0:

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

        if not self.connected:

            return frame

        if (

            self.first_bar is None

            or bar_end < self.first_bar

        ):

            return frame

        if (

            time.monotonic() - self.last_recovery_attempt

            < 120

        ):

            return frame

        self.recovery_pending = False

        self.recovery_requests += 1

        self.last_recovery_attempt = time.monotonic()

        try:

            recovered = self.fetch_candles(

                C.EXCHANGE,

                C.NIFTY_TOKEN,

                C.INTERVAL,

                missing[0],

                missing[-1]
                + pd.Timedelta(minutes=4)

            )

            frame = self.clean_recovery(

                pd.concat([
                    frame,
                    recovered
                ]),

                bar_end

            )

            print(

                "Historical Candles Recovered:",

                len(recovered)

            )

        except Exception:

            print(
                "Candle recovery unavailable; "
                "using verified candles only"
            )

        return frame


    # =====================================
    # CONTINUOUS COMPLETED CANDLES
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

    def get_signal(self, bar_end):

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

                pd.concat([

                    self.recovered,

                    frame

                ]),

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


        # Original strategy imported from strategy.py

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

            signal[

                [

                    "close",

                    "EMA9",

                    "EMA13",

                    "EMA50",

                    "Supertrend",

                    "R1",

                    "S1"

                ]

            ].astype(float)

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

                quote = self.option_quotes.get(
                    token
                )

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
    # LIVE CONNECTION STATUS
    # =====================================

    def get_status(self):

        cutoff = now_ist().floor("5min")

        frame = self.combined_candles(cutoff)

        continuous = self.continuous_candles(

            frame,

            cutoff

        )

        return {

            "websocket_connected": self.connected,

            "last_tick": (

                str(self.last_tick)

                if self.last_tick is not None

                else None

            ),

            "completed_candles": len(continuous),

            "required_candles": C.MIN_WARMUP_CANDLES,

            "connection_attempts":
                self.connection_attempts,

            "recovery_requests":
                self.recovery_requests

        }