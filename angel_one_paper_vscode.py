# ==========================================
# ANGEL ONE PAPER TRADING ENGINE
# FIXED STOP LOSS + PER TRADE PROFIT TRAILING
# ==========================================

import copy
import json
import logging
import re
import threading
import time

from datetime import time as clock

import numpy as np
import pandas as pd

import config as C

from angel_api import (
    AngelOnlyAPI,
    now_ist,
    safe_error,
    build_entry_monitor
)

from storage import Storage

from strategy import (
    estimated_fee,
    get_atm_strike,
    get_locked_profit
)


# ==========================================
# 01. CONFIGURATION
# ==========================================

logger = logging.getLogger("paper_engine")

SESSION_RETRY_DELAY = 60
SCHEDULER_CHECK_INTERVAL = 15
SIGNAL_RETRY_SECONDS = 15
LOOP_SECONDS = 2
BAR_DELAY_SECONDS = 12


class EngineHalt(RuntimeError):
    pass


# ==========================================
# 02. ERROR HANDLING
# ==========================================

def diagnostic_error(exc):

    message = str(exc)

    allowed = {
        "Fresh option premium unavailable",
        "WebSocket disconnected",
        "Option subscription failed",
        "Current exchange lot size differs from configured quantity",
        "Option contract expired",
        "NIFTY WebSocket disconnected or stale",
        "Feed became stale during calculation",
        "Invalid candle data",
        "Previous session pivot data missing",
        "Signal unavailable",
        "Indicators not ready",
        "Insufficient historical indicator data",
        "Latest completed candle unavailable",
        "Historical session candles missing",
        "Database save failed. Engine stopped to protect wallet state.",
        "WebSocket cleanup failed. Manual review required.",
        "Entry monitor differs from strategy",
        "Indicator value unavailable"
    }

    if message in allowed:
        return message

    if re.fullmatch(
        r"Contract missing: [0-9]+ (CE|PE)",
        message
    ):
        return message

    if message.startswith((
        "Historical API unavailable:",
        "Historical request rejected:"
    )):
        return (
            message.split(":")[0]
            + ": "
            + safe_error(exc)
        )

    return safe_error(exc)


# ==========================================
# 03. MARKET CALENDAR
# ==========================================

class MarketCalendar:

    def __init__(self):

        self.calendar = {
            2026: {
                "2026-01-26",
                "2026-03-03",
                "2026-03-26",
                "2026-03-31",
                "2026-04-03",
                "2026-04-14",
                "2026-05-01",
                "2026-05-28",
                "2026-06-26",
                "2026-09-14",
                "2026-10-02",
                "2026-10-20",
                "2026-11-10",
                "2026-11-24",
                "2026-12-25"
            }
        }

        path = C.BASE_DIR / "market_holidays.json"

        if path.exists():

            raw = json.loads(
                path.read_text(encoding="utf-8")
            )

            for year, dates in raw.items():

                year = int(year)

                if not isinstance(dates, list) or not dates:

                    raise ValueError(
                        f"Missing verified holidays for {year}"
                    )

                for day in dates:

                    ts = pd.Timestamp(day)

                    if (
                        ts.year != year
                        or ts.strftime("%Y-%m-%d") != day
                    ):

                        raise ValueError(
                            f"Invalid holiday date: {day}"
                        )

                self.calendar[year] = set(dates)

    def is_trading_day(self, value):

        day = pd.Timestamp(value)

        if day.year not in self.calendar:

            raise RuntimeError(
                f"Update NSE holiday calendar for {day.year}"
            )

        return (
            day.dayofweek < 5
            and str(day.date()) not in self.calendar[day.year]
        )

    def previous_session(self, value):

        previous = (
            pd.Timestamp(value)
            - pd.Timedelta(days=1)
        )

        while not self.is_trading_day(previous):

            previous -= pd.Timedelta(days=1)

        return previous.date()

    def get_status(self):

        now = now_ist()

        if now.year not in self.calendar:

            return "UPDATE MARKET HOLIDAYS"

        if not self.is_trading_day(now):

            return "MARKET CLOSED"

        if now.time() < clock(9, 15):

            return "WAITING FOR MARKET OPEN"

        if now.time() >= clock(15, 30):

            return "MARKET CLOSED"

        return "MARKET OPEN"


# ==========================================
# 04. PAPER TRADING ENGINE
# ==========================================

class PaperEngine:

    def __init__(self):

        if C.MODE != "PAPER":

            raise RuntimeError(
                "Only paper trading is supported"
            )

        # FIXED STOP LOSS CONFIGURATION

        try:

            self.max_loss_per_trade = float(
                C.MAX_LOSS_PER_TRADE
            )

        except (
            AttributeError,
            TypeError,
            ValueError,
            OverflowError
        ) as exc:

            raise ValueError(
                "Set a positive MAX_LOSS_PER_TRADE in config.py"
            ) from exc

        if (
            not np.isfinite(self.max_loss_per_trade)
            or self.max_loss_per_trade <= 0
        ):

            raise ValueError(
                "MAX_LOSS_PER_TRADE must be positive and finite"
            )

        self.storage = Storage()

        self.calendar = MarketCalendar()

        self.api = None
        self.paper = None

        self.running = False
        self.scheduler_running = False

        self.status = "Engine Ready"

        self.live_premium = None

        self.last_update = str(now_ist())

        self.last_heartbeat = self.last_update

        self.last_session = None

        self.halted_session = None

        self.session_attempts = 0

        self.last_entry_attempt = None

        self.last_entry_failure = None

        self.failed_entry_attempts = 0

        self.skipped_entry_attempts = 0

        self.lock = threading.RLock()

        self.stop_event = threading.Event()


    # ======================================
    # 05. ENGINE HEARTBEAT
    # ======================================

    def heartbeat(self):

        with self.lock:

            self.last_heartbeat = str(now_ist())


    # ======================================
    # 06. ENGINE STATUS
    # ======================================

    def publish(self, status, premium=None):

        with self.lock:

            previous_status = self.status

            self.status = str(status)

            self.live_premium = premium

            self.last_update = str(now_ist())

            self.last_heartbeat = self.last_update

        if previous_status != status:

            logger.warning(
                "ENGINE STATUS: %s",
                status
            )


    # ======================================
    # 07. DATABASE WALLET
    # ======================================

    def snapshot(self):

        with self.lock:

            return copy.deepcopy(self.paper)

    def commit(self, candidate):

        try:

            self.storage.save_wallet(candidate)

        except Exception as exc:

            logger.error("DATABASE SAVE FAILED")

            raise EngineHalt(
                "Database save failed. "
                "Engine stopped to protect wallet state."
            ) from exc

        with self.lock:

            self.paper = candidate


    # ======================================
    # 08. ENTRY DIAGNOSTICS
    # ======================================

    def begin_entry(self, signal, bar_end):

        side = (
            "CE"
            if bool(signal["BUY_CE"])
            else "PE"
        )

        spot = float(signal["close"])

        with self.lock:

            self.last_entry_attempt = {

                "date": str(bar_end.date()),

                "candle_end": str(bar_end),

                "attempt_time": str(now_ist()),

                "side": side,

                "strike": get_atm_strike(spot),

                "spot_price": spot,

                "symbol": None,

                "stage": "ENTRY_CHECKS",

                "status": "PENDING",

                "reason": None,

                "premium": None,

                "finished_at": None
            }

    def entry_stage(self, stage, **fields):

        with self.lock:

            if self.last_entry_attempt is not None:

                self.last_entry_attempt.update(fields)

                self.last_entry_attempt["stage"] = stage

    def finish_entry(self, status, reason):

        with self.lock:

            attempt = self.last_entry_attempt

            if attempt is None:

                return

            attempt.update(

                status=status,

                reason=reason,

                finished_at=str(now_ist())
            )

            if status in (
                "FAILED",
                "SKIPPED",
                "HALTED"
            ):

                self.last_entry_failure = copy.deepcopy(
                    attempt
                )

            if status in ("FAILED", "HALTED"):

                self.failed_entry_attempts += 1

            elif status == "SKIPPED":

                self.skipped_entry_attempts += 1

            logger.warning(

                "ENTRY RESULT | %s | %s | %s",

                status,

                attempt["stage"],

                reason
            )


    # ======================================
    # 09. VERIFY ENTRY ELIGIBILITY
    # ======================================

    def entry_allowed(self, paper, bar_end, now):

        return (

            not self.stop_event.is_set()

            and paper["position"] is None

            and not paper["stop_for_day"]

            and paper["trades_today"]
            < C.MAX_TRADES_PER_DAY

            and paper["date"] == str(now.date())

            and paper.get("last_bar") != str(bar_end)

            and C.ENTRY_START
            <= bar_end.time()
            <= C.LAST_ENTRY

            and C.ENTRY_START
            <= now.floor("min").time()
            <= C.LAST_ENTRY

            and now.time() < C.SQUARE_OFF

            and bar_end
            <= now
            < bar_end + pd.Timedelta(minutes=1)

            and self.api.connected

            and self.api.is_fresh(

                self.api.last_tick,

                C.WS_GAP_SECONDS
            )
        )

    def mark_bar(self, bar_end):

        paper = self.snapshot()

        if paper.get("last_bar") != str(bar_end):

            paper["last_bar"] = str(bar_end)

            self.commit(paper)


    # ======================================
    # 10. AUTOMATIC PAPER BUY
    # ======================================

    def paper_buy(self, signal, bar_end):

        paper = self.snapshot()

        if not self.entry_allowed(

            paper,

            bar_end,

            now_ist()
        ):

            return "Entry not allowed", None

        # VERIFY ALL THREE CONDITIONS

        monitor = build_entry_monitor(
            signal,
            bar_end
        )

        ce = (

            monitor["ce"]["matched"] == 3

            and bool(signal["BUY_CE"])
        )

        pe = (

            monitor["pe"]["matched"] == 3

            and bool(signal["BUY_PE"])
        )

        if ce == pe:

            return "No unique valid entry signal", None

        side = "CE" if ce else "PE"

        spot = float(signal["close"])

        # SELECT ATM OPTION

        self.entry_stage("CONTRACT_SELECTION")

        contract = self.api.select_contract(
            side,
            spot
        )

        token = str(contract["token"])

        # GET FRESH OPTION PREMIUM

        self.entry_stage(

            "OPTION_PREMIUM",

            symbol=str(contract["symbol"])
        )

        premium = float(

            self.api.get_live_premium(

                token,

                not_before=bar_end
            )
        )

        self.entry_stage(

            "VALIDATE_PREMIUM",

            premium=premium
        )

        now = now_ist()

        if not np.isfinite(premium) or premium <= 0:

            raise RuntimeError(
                "Fresh option premium unavailable"
            )

        paper = self.snapshot()

        if not self.entry_allowed(
            paper,
            bar_end,
            now
        ):

            return (

                "Entry window or eligibility no longer valid",

                None
            )

        # CAPITAL CHECK

        self.entry_stage("CAPITAL_CHECK")

        entry_price = premium + C.SLIPPAGE_POINTS

        entry_fee = estimated_fee(
            entry_price,
            C.QUANTITY
        )

        investment = entry_price * C.QUANTITY

        required = investment + entry_fee

        if required > paper["cash"]:

            return "Insufficient virtual balance", None

        paper["cash"] -= required

        # CREATE NEW INDEPENDENT PAPER POSITION

        paper["position"] = {

            "date": paper["date"],

            "side": side,

            "symbol": str(contract["symbol"]),

            "token": token,

            "expiry": str(contract["expiry_date"]),

            "strike": get_atm_strike(spot),

            "quantity": C.QUANTITY,

            "entry_time": str(now),

            "entry_spot": spot,

            "entry_price": entry_price,

            "entry_fee": entry_fee,

            "investment": investment,

            "peak_trade_profit": 0.0
        }

        paper["trades_today"] += 1

        paper["pending_trail_exit"] = False

        paper["exit_request"] = None

        paper["last_bar"] = str(bar_end)

        self.entry_stage("SAVE_WALLET")

        self.commit(paper)

        self.entry_stage("COMPLETED")

        return (

            f"PAPER BUY {side} | "

            f"Strike: {get_atm_strike(spot)} | "

            f"Premium: {entry_price:.2f}",

            premium
        )


    # ======================================
    # 11. AUTOMATIC PAPER SELL
    # ======================================

    def paper_sell(self, premium, reason):

        paper = self.snapshot()

        position = paper["position"]

        if position is None:

            return "No open position"

        if not np.isfinite(premium) or premium <= 0:

            raise ValueError(
                "Invalid exit premium"
            )

        quantity = position["quantity"]

        exit_price = max(

            0.0,

            premium - C.SLIPPAGE_POINTS
        )

        exit_fee = estimated_fee(

            exit_price,

            quantity
        )

        gross_pnl = (

            exit_price - position["entry_price"]

        ) * quantity

        charges = (

            position["entry_fee"] + exit_fee
        )

        net_pnl = gross_pnl - charges

        paper["cash"] += (

            exit_price * quantity - exit_fee
        )

        paper["daily_gross"] += gross_pnl

        paper["peak_daily_profit"] = max(

            paper["peak_daily_profit"],

            paper["daily_gross"]
        )

        exit_time = now_ist()

        paper["closed_trades"].append({

            **position,

            "exit_time": str(exit_time),

            "exit_price": round(exit_price, 2),

            "gross_pnl": round(gross_pnl, 2),

            "charges": round(charges, 2),

            "net_pnl": round(net_pnl, 2),

            "exit_reason": reason
        })

        # CLOSE EXISTING POSITION

        paper["position"] = None

        paper["pending_trail_exit"] = False

        paper["exit_request"] = None

        # PROFIT TRAILING DOES NOT STOP DAILY TRADING
        # PRESERVE ANY EXISTING INDEPENDENT HALT
        # PREVENT SAME CANDLE RE-ENTRY

        paper["last_bar"] = str(

            exit_time.floor("5min")
        )

        self.commit(paper)

        return (

            f"PAPER SELL | {reason} | "

            f"P&L: ₹{net_pnl:,.2f}"
        )


    # ======================================
    # 12. INDIVIDUAL TRADE PROFIT TRAILING
    # ======================================

    def update_profit_trailing(self, premium):

        paper = self.snapshot()

        position = paper["position"]

        if (

            position is None

            or not np.isfinite(premium)

            or premium <= 0
        ):

            return

        # CALCULATE CURRENT EXIT PRICE

        exit_price = max(

            0.0,

            premium - C.SLIPPAGE_POINTS
        )

        # CURRENT TRADE RUNNING GROSS PROFIT

        running_pnl = (

            exit_price - position["entry_price"]

        ) * position["quantity"]

        old_trade_peak = float(

            position.get(

                "peak_trade_profit",

                0.0
            )
        )

        old_daily_peak = paper["peak_daily_profit"]

        old_pending = paper["pending_trail_exit"]

        # UPDATE CURRENT TRADE PEAK

        position["peak_trade_profit"] = max(

            old_trade_peak,

            running_pnl
        )

        # DAILY PEAK FOR REPORTING ONLY

        paper["peak_daily_profit"] = max(

            old_daily_peak,

            paper["daily_gross"] + running_pnl
        )

        # CURRENT TRADE PROFIT LOCK

        locked = get_locked_profit(

            position["peak_trade_profit"]
        )

        if (

            locked is not None

            and running_pnl <= locked
        ):

            paper["pending_trail_exit"] = True

        # SAVE UPDATED TRAILING STATE

        if (

            old_trade_peak != position["peak_trade_profit"]

            or old_daily_peak != paper["peak_daily_profit"]

            or old_pending != paper["pending_trail_exit"]
        ):

            self.commit(paper)


    # ======================================
    # 13. START ANGEL ONE SESSION
    # ======================================

    def start_session(self):

        self.publish(
            "Acquiring database engine lock"
        )

        with self.storage.engine_lock():

            wallet = self.storage.initialize_wallet(

                str(now_ist().date())
            )

            with self.lock:

                self.paper = wallet

            self.api = AngelOnlyAPI(self.storage)

            try:

                self.publish(
                    "Connecting Angel One"
                )

                self.api.login()

                self.publish(
                    "Angel One Login Successful"
                )

                self.api.load_previous_pivots(

                    self.calendar.previous_session(
                        now_ist()
                    )
                )

                self.api.load_option_contracts()

                self.publish(
                    "Starting WebSocket"
                )

                self.api.start_websocket()

                self.run_trading_loop()

            finally:

                with self.lock:

                    self.running = False

                try:

                    result = self.api.stop_websocket()

                    if result is False:

                        raise RuntimeError(
                            "WebSocket cleanup failed"
                        )

                except Exception as exc:

                    raise EngineHalt(

                        "WebSocket cleanup failed. "

                        "Manual review required."

                    ) from exc


    # ======================================
    # 14. MANAGE OPEN POSITION
    # ======================================

    def manage_position(self, signal, bar_end):

        paper = self.snapshot()

        position = paper["position"]

        reason = paper["exit_request"]

        # TIME BASED SQUARE OFF

        if now_ist().time() >= C.SQUARE_OFF:

            reason = "SQUARE_OFF"

        elif (

            reason is None

            and paper["pending_trail_exit"]
        ):

            reason = "PROFIT_TRAILING"

        # INDICATOR BASED EXIT

        new_bar = (

            signal is not None

            and paper.get("last_bar") != str(bar_end)
        )

        if new_bar:

            if (

                reason is None

                and bar_end >
                pd.Timestamp(position["entry_time"])
            ):

                if (

                    position["side"] == "CE"

                    and bool(signal["EXIT_CE"])
                ):

                    reason = "INDICATOR_EXIT"

                elif (

                    position["side"] == "PE"

                    and bool(signal["EXIT_PE"])
                ):

                    reason = "INDICATOR_EXIT"

            paper["last_bar"] = str(bar_end)

        if (

            new_bar

            or reason != paper["exit_request"]
        ):

            paper["exit_request"] = reason

            self.commit(paper)

        # GET LIVE OPTION PREMIUM

        premium = float(

            self.api.get_live_premium(

                position["token"]
            )
        )

        # EXECUTE EXISTING EXIT REQUEST

        if reason is not None:

            return (

                self.paper_sell(premium, reason),

                None
            )

        if (

            not np.isfinite(premium)

            or premium <= 0
        ):

            raise RuntimeError(
                "Fresh option premium unavailable"
            )

        # ==================================
        # FIXED NET STOP LOSS
        # ==================================

        quantity = position["quantity"]

        exit_price = max(

            0.0,

            premium - C.SLIPPAGE_POINTS
        )

        exit_fee = estimated_fee(

            exit_price,

            quantity
        )

        running_net = (

            (
                exit_price
                - position["entry_price"]
            ) * quantity

            - position["entry_fee"]

            - exit_fee
        )

        # STOP LOSS FROM CONFIG.PY

        if (

            round(running_net, 2)

            <= -self.max_loss_per_trade
        ):

            logger.warning(

                "PAPER STOP LOSS | %s | "
                "net=%.2f | limit=%.2f",

                position["symbol"],

                running_net,

                self.max_loss_per_trade
            )

            return (

                self.paper_sell(

                    premium,

                    "STOP_LOSS"
                ),

                None
            )

        # ==================================
        # INDIVIDUAL TRADE PROFIT TRAILING
        # ==================================

        self.update_profit_trailing(premium)

        if self.snapshot()["pending_trail_exit"]:

            return (

                self.paper_sell(

                    premium,

                    "PROFIT_TRAILING"
                ),

                None
            )

        return (

            "Monitoring Open Paper Position",

            premium
        )


    # ======================================
    # 15. MAIN AUTOMATIC TRADING LOOP
    # ======================================

    def run_trading_loop(self):

        with self.lock:

            self.running = True

        run_date = now_ist().date()

        checked_bar = None

        signal = None

        retry_at = 0.0

        next_entry_attempt_at = 0.0

        signal_message = (
            "Waiting for first completed candle"
        )

        self.publish(
            "Paper Trading Engine Running"
        )

        while not self.stop_event.is_set():

            self.heartbeat()

            now = now_ist()

            # MARKET CLOSE CHECK

            if (

                now.date() != run_date

                or now.time() >= clock(15, 30)
            ):

                if self.snapshot()["position"] is not None:

                    self.publish(

                        "WARNING: Market closed with "

                        "unresolved paper position"
                    )

                else:

                    self.publish("Market Closed")

                break

            if (

                now.time() >= C.SQUARE_OFF

                and self.snapshot()["position"] is None
            ):

                self.publish(
                    "Daily Paper Trading Completed"
                )

                break

            # AUTOMATIC WEBSOCKET RECOVERY

            self.api.service_connection()

            now = now_ist()

            if now.time() >= clock(15, 30):

                continue

            # LATEST COMPLETED CANDLE

            bar_end = now.floor("5min")

            if bar_end != checked_bar:

                checked_bar = bar_end

                signal = None

                next_entry_attempt_at = 0.0

                signal_message = (
                    "Waiting for completed candle"
                )

            # ==================================
            # AUTOMATIC SIGNAL CHECK
            # ==================================

            if (

                bar_end.time() > clock(9, 15)

                and now >= bar_end + pd.Timedelta(
                    seconds=BAR_DELAY_SECONDS
                )

                and signal is None

                and time.monotonic() >= retry_at

                and self.api.connected

                and self.api.is_fresh(

                    self.api.last_tick,

                    C.WS_GAP_SECONDS
                )
            ):

                # CHECK EXISTING POSITION BEFORE
                # HISTORICAL DATA REQUEST

                if self.snapshot()["position"] is not None:

                    try:

                        risk_status, risk_premium = (
                            self.manage_position(

                                None,

                                bar_end
                            )
                        )

                        self.publish(

                            risk_status,

                            risk_premium
                        )

                        if self.snapshot()["position"] is None:

                            self.mark_bar(bar_end)

                            self.stop_event.wait(
                                LOOP_SECONDS
                            )

                            continue

                    except EngineHalt:

                        raise

                    except Exception as exc:

                        self.publish(

                            "Live quote/exit unavailable: "

                            + diagnostic_error(exc)
                        )

                # FETCH VERIFIED STRATEGY SIGNAL

                try:

                    candidate = self.api.get_signal(
                        bar_end
                    )

                    build_entry_monitor(

                        candidate,

                        bar_end
                    )

                    signal = candidate

                    signal_message = (
                        "5-minute Signal Checked"
                    )

                except Exception as exc:

                    signal = None

                    detail = diagnostic_error(exc)

                    signal_message = (

                        "Signal unavailable: "

                        + detail
                    )

                    logger.warning(

                        "%s",

                        signal_message
                    )

                    retry_seconds = (

                        60

                        if (

                            "AB1021" in detail

                            or "RATE_LIMIT" in detail
                        )

                        else SIGNAL_RETRY_SECONDS
                    )

                    retry_at = (

                        time.monotonic()

                        + retry_seconds
                    )

            # RECHECK CURRENT MARKET TIME

            now = now_ist()

            if (

                now.date() != run_date

                or now.time() >= clock(15, 30)
            ):

                continue

            current_signal = (

                signal

                if now.floor("5min") == bar_end

                else None
            )

            paper = self.snapshot()

            status = signal_message

            premium = None

            # ==================================
            # MANAGE EXISTING POSITION
            # ==================================

            if paper["position"] is not None:

                try:

                    status, premium = (
                        self.manage_position(

                            current_signal,

                            bar_end
                        )
                    )

                except EngineHalt:

                    raise

                except Exception as exc:

                    status = (

                        "Live quote/exit unavailable: "

                        + diagnostic_error(exc)
                    )

            # ==================================
            # DAILY RISK CHECK
            # ==================================

            elif paper["stop_for_day"]:

                status = "Daily Profit Lock Activated"

            elif (

                paper["trades_today"]

                >= C.MAX_TRADES_PER_DAY
            ):

                status = (
                    "Maximum Daily Trades Completed"
                )

            elif (

                now.floor("min").time() > C.LAST_ENTRY

                or now.time() >= C.SQUARE_OFF
            ):

                status = (

                    "New Entries Closed | "

                    + signal_message
                )

            elif now.time() < C.ENTRY_START:

                status = (

                    "Waiting for entry time | "

                    + signal_message
                )

            # ==================================
            # AUTOMATIC CE / PE ENTRY
            # ==================================

            elif (

                current_signal is not None

                and self.entry_allowed(

                    paper,

                    bar_end,

                    now
                )

                and time.monotonic()
                >= next_entry_attempt_at
            ):

                if not (

                    bool(current_signal["BUY_CE"])

                    or bool(current_signal["BUY_PE"])
                ):

                    self.mark_bar(bar_end)

                    status = (

                        "No entry signal | "

                        "Monitoring Market"
                    )

                else:

                    self.begin_entry(

                        current_signal,

                        bar_end
                    )

                    try:

                        status, premium = (
                            self.paper_buy(

                                current_signal,

                                bar_end
                            )
                        )

                        if status.startswith("PAPER BUY "):

                            self.finish_entry(

                                "EXECUTED",

                                status
                            )

                        else:

                            self.finish_entry(

                                "SKIPPED",

                                status
                            )

                            self.mark_bar(bar_end)

                    except EngineHalt as exc:

                        self.finish_entry(

                            "HALTED",

                            diagnostic_error(exc)
                        )

                        raise

                    except Exception as exc:

                        detail = diagnostic_error(exc)

                        self.finish_entry(

                            "FAILED",

                            detail
                        )

                        status = (

                            "Paper entry unavailable: "

                            + detail
                        )

                        next_entry_attempt_at = (

                            time.monotonic()

                            + SIGNAL_RETRY_SECONDS
                        )

            # UPDATE DASHBOARD

            self.publish(

                status,

                premium
            )

            self.stop_event.wait(LOOP_SECONDS)

        if self.stop_event.is_set():

            self.publish(
                "Paper Trading Engine Stopped"
            )


    # ======================================
    # 16. AUTOMATIC DAILY SCHEDULER
    # ======================================

    def run_forever(self):

        with self.lock:

            if self.scheduler_running:

                return

            self.scheduler_running = True

        attempt_date = None

        try:

            while not self.stop_event.is_set():

                self.heartbeat()

                now = now_ist()

                session_date = str(now.date())

                # RESET DAILY DIAGNOSTICS

                if attempt_date != session_date:

                    attempt_date = session_date

                    with self.lock:

                        self.session_attempts = 0

                        self.last_entry_attempt = None

                        self.last_entry_failure = None

                        self.failed_entry_attempts = 0

                        self.skipped_entry_attempts = 0

                # SAFETY HALT CHECK

                if self.halted_session == session_date:

                    self.publish(
                        "Safety Halt Active - Manual Review Required"
                    )

                    self.stop_event.wait(60)

                    continue

                # VERIFY MARKET CALENDAR

                try:

                    trading_day = (
                        self.calendar.is_trading_day(now)
                    )

                except RuntimeError as exc:

                    self.publish(str(exc))

                    self.stop_event.wait(60)

                    continue

                # MARKET CLOSED

                if (

                    not trading_day

                    or now.time() >= clock(15, 30)
                ):

                    self.publish("Market Closed")

                    self.stop_event.wait(30)

                    continue

                # DAILY STARTUP AT 09:00

                if now.time() < clock(9, 0):

                    self.publish(
                        "Waiting for daily startup at 09:00"
                    )

                    self.stop_event.wait(30)

                    continue

                if self.last_session == session_date:

                    self.publish(
                        "Daily Trading Completed"
                    )

                    self.stop_event.wait(
                        SCHEDULER_CHECK_INTERVAL
                    )

                    continue

                # LOAD EXISTING WALLET

                try:

                    wallet = self.storage.load_wallet()

                except Exception:

                    self.publish(
                        "Database unavailable"
                    )

                    self.stop_event.wait(30)

                    continue

                unresolved = (

                    wallet is not None

                    and wallet["position"] is not None
                )

                if (

                    unresolved

                    and wallet["date"] != session_date
                ):

                    self.publish(

                        "Previous Session Position Unresolved "

                        "- Manual Review Required"
                    )

                    self.stop_event.wait(60)

                    continue

                if (

                    now.time() >= C.SQUARE_OFF

                    and not unresolved
                ):

                    self.last_session = session_date

                    self.publish(
                        "Daily Trading Completed"
                    )

                    self.stop_event.wait(30)

                    continue

                # START ANGEL ONE SESSION

                self.session_attempts += 1

                try:

                    self.start_session()

                    if not self.stop_event.is_set():

                        self.last_session = session_date

                except EngineHalt as exc:

                    self.halted_session = session_date

                    self.publish(
                        diagnostic_error(exc)
                    )

                    self.stop_event.wait(60)

                except Exception as exc:

                    self.publish(

                        "Session failed: "

                        + diagnostic_error(exc)
                    )

                    self.stop_event.wait(
                        SESSION_RETRY_DELAY
                    )

                finally:

                    with self.lock:

                        self.running = False

                self.stop_event.wait(
                    SCHEDULER_CHECK_INTERVAL
                )

        finally:

            with self.lock:

                self.running = False

                self.scheduler_running = False

            self.publish(
                "Engine Scheduler Stopped"
            )


    # ======================================
    # 17. STOP ENGINE
    # ======================================

    def stop(self):

        self.stop_event.set()


    # ======================================
    # 18. LIVE DASHBOARD
    # ======================================

    def get_dashboard(self):

        with self.lock:

            paper = copy.deepcopy(self.paper)

            status = self.status

            running = self.running

            premium = self.live_premium

            last_update = self.last_update

            heartbeat = self.last_heartbeat

            scheduler_running = self.scheduler_running

            attempts = self.session_attempts

            api = self.api

            execution = {

                "last_attempt": copy.deepcopy(
                    self.last_entry_attempt
                ),

                "last_failure": copy.deepcopy(
                    self.last_entry_failure
                ),

                "failed_attempts":
                    self.failed_entry_attempts,

                "skipped_attempts":
                    self.skipped_entry_attempts
            }

        if paper is None:

            paper = self.storage.load_wallet()

        today = str(now_ist().date())

        if paper is None:

            paper = {

                "initial_capital": C.PAPER_CAPITAL,

                "cash": C.PAPER_CAPITAL,

                "closed_trades": [],

                "position": None,

                "date": today,

                "trades_today": 0,

                "peak_daily_profit": 0.0
            }

        trades = paper["closed_trades"]

        position = paper["position"]

        # TOTAL CLOSED P&L

        total_pnl = sum(

            float(t["net_pnl"])

            for t in trades
        )

        # TODAY CLOSED P&L

        daily_pnl = sum(

            float(t["net_pnl"])

            for t in trades

            if t["date"] == today
        )

        # WINNING TRADES

        wins = sum(

            float(t["net_pnl"]) > 0

            for t in trades
        )

        # LOSING TRADES

        losses = sum(

            float(t["net_pnl"]) < 0

            for t in trades
        )

        equity = (

            paper["cash"]

            if position is None

            else None
        )

        running_pnl = None

        # LIVE RUNNING POSITION P&L

        if (

            position is not None

            and premium is not None

            and np.isfinite(premium)

            and premium > 0

            and (

                now_ist() - pd.Timestamp(last_update)

            ).total_seconds() <= C.QUOTE_MAX_AGE

            and api is not None

            and api.connected
        ):

            quantity = position["quantity"]

            exit_price = max(

                0.0,

                premium - C.SLIPPAGE_POINTS
            )

            fee = estimated_fee(

                exit_price,

                quantity
            )

            running_pnl = (

                (
                    exit_price - position["entry_price"]
                ) * quantity

                - position["entry_fee"]

                - fee
            )

            equity = (

                paper["cash"]

                + exit_price * quantity

                - fee
            )

        else:

            premium = None

        # ANGEL ONE API STATUS

        api_status = {

            "signal_source": "ANGEL_ONE",

            "websocket_connected": False,

            "last_tick": None,

            "completed_candles": 0,

            "required_candles":
                AngelOnlyAPI.HISTORY_MINIMUM,

            "connection_attempts": 0,

            "recovery_requests": 0,

            "entry_monitor": {

                "ready": False,

                "message":
                    "Waiting for Angel One data",

                "feed_fresh": False,

                "entry_window": False,

                "last_evaluated": None
            }
        }

        if api is not None:

            try:

                api_status.update(
                    api.get_status()
                )

            except Exception:

                logger.warning(
                    "API STATUS UNAVAILABLE"
                )

        # FINAL DASHBOARD RESPONSE

        return {

            "mode": C.MODE,

            "market_status":
                self.calendar.get_status(),

            "engine_running": running,

            "scheduler_running":
                scheduler_running,

            "engine_message": status,

            "last_update": last_update,

            "last_heartbeat": heartbeat,

            "heartbeat_age_seconds": round(

                (

                    now_ist()

                    - pd.Timestamp(heartbeat)

                ).total_seconds(),

                2
            ),

            "session_attempts": attempts,

            "current_time": str(now_ist()),

            "initial_capital":
                paper["initial_capital"],

            "available_cash":
                round(paper["cash"], 2),

            "total_pnl":
                round(total_pnl, 2),

            "daily_pnl":
                round(daily_pnl, 2),

            "running_pnl":

                round(running_pnl, 2)

                if running_pnl is not None

                else None,

            "equity":

                round(equity, 2)

                if equity is not None

                else None,

            "total_trades":
                len(trades),

            "winning_trades":
                int(wins),

            "losing_trades":
                int(losses),

            "win_rate":

                round(
                    wins / len(trades) * 100,
                    2
                )

                if trades else 0.0,

            "trades_today":

                paper["trades_today"]

                if paper["date"] == today

                else 0,

            "max_trades":
                C.MAX_TRADES_PER_DAY,

            # FIXED STOP LOSS

            "max_loss_per_trade":
                self.max_loss_per_trade,

            # CUMULATIVE DAILY PEAK FOR REPORTING

            "peak_daily_profit":

                round(
                    paper["peak_daily_profit"],
                    2
                ),

            # INDIVIDUAL TRADE PEAK

            "peak_trade_profit":

                round(

                    float(

                        position.get(
                            "peak_trade_profit",
                            0.0
                        )
                    ),

                    2
                )

                if position is not None

                else 0.0,

            # INDIVIDUAL TRADE PROFIT LOCK

            "locked_profit":

                get_locked_profit(

                    float(

                        position.get(
                            "peak_trade_profit",
                            0.0
                        )
                    )
                )

                if position is not None

                else None,

            "position": position,

            "live_premium": premium,

            "closed_trades": trades[-20:],

            **api_status,

            "entry_execution": execution
        }


# ==========================================
# 19. LOCAL EXECUTION
# ==========================================

if __name__ == "__main__":

    logging.basicConfig(

        level=logging.INFO,

        format=(

            "%(asctime)s | "

            "%(levelname)s | "

            "%(message)s"
        )
    )

    engine = PaperEngine()

    try:

        print(

            "ANGEL ONE PAPER TRADING | "

            "Virtual Capital:",

            C.PAPER_CAPITAL
        )

        engine.run_forever()

    except KeyboardInterrupt:

        engine.stop()