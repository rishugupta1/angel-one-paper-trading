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

        self.history_status = "Loading Angel One history"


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

                and str(message["token"]) == C.NIFTY_TOKEN

            ):

                timestamp = self.exchange_time(
                    message["exchange_timestamp"]
                )

                price = float(
                    message["last_traded_price"]
                ) / 100

                if not np.isfinite(price) or price <= 0:

                    return

                if not self.is_fresh(
                    timestamp,
                    C.WS_GAP_SECONDS
                ):

                    return

                if not self.market_start <= timestamp < self.market_end:

                    return

                with self.lock:

                    if self.connected and not self.closing:

                        if (

                            self.last_tick is None

                            or timestamp >= self.last_tick

                        ):

                            self.last_tick = timestamp

                return

        except (KeyError, ValueError, TypeError, OverflowError):

            return

        # Existing live option premium logic

        return super().on_data(wsapp, message)


    # =====================================
    # AUTOMATIC HISTORICAL DATA
    # =====================================

    def update_history(self, bar_end):

        last_open = bar_end - BAR_DURATION

        with self.lock:

            history = self.history.copy()

        expected = pd.date_range(
            self.market_start,
            last_open,
            freq="5min"
        )

        missing = expected.difference(history.index)

        if (

            len(history) >= self.HISTORY_MINIMUM

            and last_open in history.index

            and not len(missing)

        ):

            return history.loc[history.index < bar_end]

        if len(history) < self.HISTORY_MINIMUM:

            start = self.today - pd.Timedelta(
                days=self.HISTORY_DAYS
            )

        else:

            start = min(

                history.index[-1] + BAR_DURATION,

                last_open

            )

            if len(missing):

                start = min(start, missing[0])


        fetched = self.fetch_candles(

            C.EXCHANGE,

            C.NIFTY_TOKEN,

            C.INTERVAL,

            start,

            bar_end - pd.Timedelta(minutes=1),

            refresh=True

        )

        frame = pd.concat([history, fetched])

        frame = frame[
            ~frame.index.duplicated(keep="last")
        ].sort_index()

        minutes = (

            frame.index.hour * 60

            + frame.index.minute

        )

        frame = frame[

            (frame.index < bar_end)

            & (frame.index.weekday < 5)

            & (minutes >= 555)

            & (minutes < 930)

            & (frame.index == frame.index.floor("5min"))

        ]

        frame = valid_candles(frame)

        with self.lock:

            self.history = frame

            self.history_status = (
                f"Angel One history loaded: {len(frame)}"
            )

        return frame


    # =====================================
    # INITIALIZE HISTORY AUTOMATICALLY
    # =====================================

    def load_saved_candles(self):

        try:

            self.update_history(

                min(
                    now_ist().floor("5min"),
                    self.market_end
                )

            )

            logger.warning(self.history_status)

        except Exception as exc:

            self.history_status = (
                "Angel One history unavailable: "
                + safe_error(exc)
            )

            logger.warning(self.history_status)


    # =====================================
    # DIRECT STRATEGY SIGNAL
    # =====================================

    def get_signal(self, bar_end):

        if not self.connected or not self.is_fresh(
            self.last_tick,
            C.WS_GAP_SECONDS
        ):

            raise RuntimeError(
                "NIFTY WebSocket disconnected or stale"
            )

        try:

            frame = self.update_history(bar_end)

            if len(frame) < self.HISTORY_MINIMUM:

                raise RuntimeError(
                    "Insufficient historical indicator data"
                )

            last_open = bar_end - BAR_DURATION

            if last_open not in frame.index:

                raise RuntimeError(
                    "Latest completed candle unavailable"
                )

            expected = pd.date_range(

                self.market_start,

                last_open,

                freq="5min"

            )

            if len(expected.difference(frame.index)):

                raise RuntimeError(
                    "Historical session candles missing"
                )

            if None in (

                self.previous_high,

                self.previous_low,

                self.previous_close

            ):

                raise RuntimeError(
                    "Previous session pivot data missing"
                )


            signals = calculate_strategy(

                frame,

                self.previous_high,

                self.previous_low,

                self.previous_close

            )

            signal = signals.loc[bar_end]

            build_entry_monitor(signal, bar_end)


            if not self.connected or not self.is_fresh(

                self.last_tick,

                C.WS_GAP_SECONDS

            ):

                raise RuntimeError(
                    "Feed became stale during calculation"
                )


            with self.lock:

                self.latest_signal = signal.copy()

                self.latest_signal_bar = bar_end

                self.last_evaluated_signal = {

                    "candle_end": str(bar_end),

                    "buy_ce": bool(signal["BUY_CE"]),

                    "buy_pe": bool(signal["BUY_PE"])

                }


            logger.warning(

                "SIGNAL CHECKED | %s | CE=%s | PE=%s",

                bar_end,

                bool(signal["BUY_CE"]),

                bool(signal["BUY_PE"])

            )

            return signal

        except Exception as exc:

            message = safe_error(exc)

            if isinstance(exc, RuntimeError) and str(exc).startswith((

                "Historical API unavailable:",

                "Historical request rejected:",

                "Insufficient historical",

                "Latest completed candle",

                "Historical session candles",

                "Previous session pivot",

                "Feed became stale"

            )):

                message = str(exc)

            logger.warning(
                "Angel One signal unavailable: %s",
                message
            )

            with self.lock:

                self.history_status = (
                    "Signal unavailable: " + message
                )

            raise


    # =====================================
    # LIVE DASHBOARD
    # =====================================

    def get_status(self):

        now = now_ist()

        cutoff = min(
            now.floor("5min"),
            self.market_end
        )

        with self.lock:

            monitor = {

                "ready": False,

                "candle_end": str(cutoff),

                "message": self.history_status

            }

            if (

                self.latest_signal_bar == cutoff

                and self.latest_signal is not None

            ):

                monitor = build_entry_monitor(

                    self.latest_signal,

                    cutoff

                )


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

                "signal_source": "ANGEL_ONE",

                "websocket_connected": self.connected,

                "last_tick": (

                    str(self.last_tick)

                    if self.last_tick is not None

                    else None

                ),

                "completed_candles": len(self.history),

                "required_candles": self.HISTORY_MINIMUM,

                "connection_attempts": self.connection_attempts,

                "connection_streak": self.connection_streak,

                "recovery_requests": 0,

                "last_socket_error": self.last_socket_error,

                "entry_monitor": monitor

            }


# =========================================
# ACTIVATE ANGEL ONE ONLY ENGINE
# =========================================

AngelAPI = AngelOnlyAPI