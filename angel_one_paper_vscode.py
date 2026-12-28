# =========================================
# MAIN ANGEL ONE PAPER TRADING ENGINE
# =========================================

import json
import copy
import time
import threading
import logging

from datetime import time as clock

import numpy as np
import pandas as pd

import config as C

from angel_api import AngelAPI, now_ist
from storage import Storage

from strategy import (
    estimated_fee,
    get_atm_strike,
    get_locked_profit
)


# =========================================
# 01. LOGGING CONFIGURATION
# =========================================

logger = logging.getLogger("paper_engine")

SESSION_RETRY_DELAY = 60
SCHEDULER_CHECK_INTERVAL = 15


class EngineHalt(RuntimeError):
    pass


# =========================================
# 02. MARKET HOLIDAY CALENDAR
# =========================================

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
            and str(day.date())
            not in self.calendar[day.year]
        )

    def previous_session(self, value):

        previous = pd.Timestamp(value) - pd.Timedelta(
            days=1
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


# =========================================
# 03. PAPER TRADING ENGINE
# =========================================

class PaperEngine:

    def __init__(self):

        if C.MODE != "PAPER":

            raise RuntimeError(
                "Only paper trading is supported"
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
        self.last_heartbeat = str(now_ist())

        self.last_session = None
        self.halted_session = None

        self.session_attempts = 0

        self.lock = threading.RLock()
        self.stop_event = threading.Event()

        logger.warning("Paper Engine Initialized")


    # =====================================
    # 04. ENGINE HEARTBEAT
    # =====================================

    def heartbeat(self):

        with self.lock:

            self.last_heartbeat = str(now_ist())


    # =====================================
    # 05. UPDATE DASHBOARD STATUS
    # =====================================

    def publish(self, status, premium=None):

        with self.lock:

            previous_status = self.status

            self.status = str(status)
            self.live_premium = premium

            self.last_update = str(now_ist())
            self.last_heartbeat = self.last_update

        if previous_status != self.status:

            logger.warning(
                "ENGINE STATUS: %s",
                self.status
            )


    # =====================================
    # 06. ATOMIC WALLET UPDATE
    # =====================================

    def commit(self, candidate):

        try:

            self.storage.save_wallet(candidate)

        except Exception as exc:

            logger.exception("DATABASE SAVE FAILED")

            raise EngineHalt(
                "Database save failed. "
                "Engine stopped to protect wallet state."
            ) from exc

        with self.lock:

            self.paper = candidate


    def snapshot(self):

        with self.lock:

            return copy.deepcopy(self.paper)


    # =====================================
    # 07. VIRTUAL OPTION BUY
    # =====================================

    def paper_buy(self, signal, bar_end):

        paper = self.snapshot()

        if paper["position"] is not None:

            return "Position already open", None

        if paper["stop_for_day"]:

            return "Trading stopped for today", None

        if (
            paper["trades_today"]
            >= C.MAX_TRADES_PER_DAY
        ):

            return "Maximum trades completed", None

        # Original entry signal

        if signal["BUY_CE"]:

            side = "CE"

        elif signal["BUY_PE"]:

            side = "PE"

        else:

            return "No entry signal", None

        spot_price = float(signal["close"])

        contract = self.api.select_contract(
            side,
            spot_price
        )

        token = str(contract["token"])

        premium = self.api.get_live_premium(
            token,
            not_before=bar_end
        )

        now = now_ist()

        if now >= bar_end + pd.Timedelta(minutes=1):

            return "Late signal skipped", None

        if not np.isfinite(premium) or premium <= 0:

            return "Invalid option premium", None

        # Capital and slippage

        entry_price = premium + C.SLIPPAGE_POINTS

        entry_fee = estimated_fee(
            entry_price,
            C.QUANTITY
        )

        investment = entry_price * C.QUANTITY

        required_capital = investment + entry_fee

        if required_capital > paper["cash"]:

            return "Insufficient virtual balance", None

        paper["cash"] -= required_capital

        # Save paper position

        paper["position"] = {

            "date": paper["date"],

            "side": side,

            "symbol": str(contract["symbol"]),

            "token": token,

            "expiry": str(contract["expiry_date"]),

            "strike": get_atm_strike(spot_price),

            "quantity": C.QUANTITY,

            "entry_time": str(now),

            "entry_spot": spot_price,

            "entry_price": entry_price,

            "entry_fee": entry_fee,

            "investment": investment

        }

        paper["trades_today"] += 1

        paper["pending_trail_exit"] = False

        paper["exit_request"] = None

        self.commit(paper)

        logger.warning(
            "PAPER BUY %s | Strike: %s | Premium: %.2f",
            side,
            paper["position"]["strike"],
            entry_price
        )

        return (

            f"PAPER BUY {side} | "
            f"Strike: {paper['position']['strike']} | "
            f"Premium: {entry_price:.2f}",

            premium

        )


    # =====================================
    # 08. VIRTUAL OPTION SELL
    # =====================================

    def paper_sell(self, premium, reason):

        paper = self.snapshot()

        position = paper["position"]

        if position is None:

            return "No open position"

        if not np.isfinite(premium) or premium <= 0:

            raise ValueError("Invalid exit premium")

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

        # Restore virtual capital

        paper["cash"] += (
            exit_price * quantity - exit_fee
        )

        paper["daily_gross"] += gross_pnl

        paper["peak_daily_profit"] = max(
            paper["peak_daily_profit"],
            paper["daily_gross"]
        )

        # Save closed trade

        trade = {

            **position,

            "exit_time": str(now_ist()),

            "exit_price": round(exit_price, 2),

            "gross_pnl": round(gross_pnl, 2),

            "charges": round(charges, 2),

            "net_pnl": round(net_pnl, 2),

            "exit_reason": reason

        }

        paper["closed_trades"].append(trade)

        paper["position"] = None

        paper["pending_trail_exit"] = False

        paper["exit_request"] = None

        locked = get_locked_profit(
            paper["peak_daily_profit"]
        )

        if (

            reason == "PROFIT_TRAILING"

            or (

                locked is not None

                and paper["daily_gross"] <= locked

            )

        ):

            paper["stop_for_day"] = True

        self.commit(paper)

        logger.warning(
            "PAPER SELL | %s | P&L: %.2f",
            reason,
            net_pnl
        )

        return (
            f"PAPER SELL | {reason} | "
            f"P&L: ₹{net_pnl:,.2f}"
        )


    # =====================================
    # 09. ORIGINAL PROFIT TRAILING
    # =====================================

    def update_profit_trailing(self, premium):

        paper = self.snapshot()

        position = paper["position"]

        if position is None:

            return

        if not np.isfinite(premium) or premium <= 0:

            return

        market_exit_price = max(
            0.0,
            premium - C.SLIPPAGE_POINTS
        )

        running_pnl = (
            market_exit_price - position["entry_price"]
        ) * position["quantity"]

        total_daily_pnl = (
            paper["daily_gross"] + running_pnl
        )

        paper["peak_daily_profit"] = max(
            paper["peak_daily_profit"],
            total_daily_pnl
        )

        locked_profit = get_locked_profit(
            paper["peak_daily_profit"]
        )

        if (

            locked_profit is not None

            and total_daily_pnl <= locked_profit

        ):

            paper["pending_trail_exit"] = True

        self.commit(paper)


    # =====================================
    # 10. START DAILY SESSION
    # =====================================

    def start_session(self):

        session_date = str(now_ist().date())

        self.publish("Acquiring database engine lock")

        logger.warning(
            "STARTING SESSION: %s | Attempt: %s",
            session_date,
            self.session_attempts
        )

        with self.storage.engine_lock():

            logger.warning("DATABASE ENGINE LOCK ACQUIRED")

            wallet = self.storage.initialize_wallet(
                session_date
            )

            with self.lock:

                self.paper = wallet

            self.api = AngelAPI(self.storage)

            self.publish("Connecting Angel One")

            try:

                # Angel One login

                self.api.login()

                self.publish("Angel One Login Successful")

                # Previous session pivots

                previous = self.calendar.previous_session(
                    now_ist()
                )

                self.api.load_previous_pivots(previous)

                self.publish("Previous Session Pivot Ready")

                # Option contracts

                self.api.load_option_contracts()

                self.publish("Option Contracts Ready")

                # Candle recovery

                self.api.load_saved_candles()

                self.publish("Saved Candle Recovery Completed")

                # WebSocket startup

                self.publish("Starting WebSocket")

                self.api.start_websocket()

                self.heartbeat()

                # Continuous trading

                self.run_trading_loop()

            finally:

                with self.lock:

                    self.running = False

                if self.api is not None:

                    try:

                        self.api.archive_candles()

                    except Exception:

                        logger.exception(
                            "Final candle archive unavailable"
                        )

                    finally:

                        try:

                            self.api.stop_websocket()

                        except Exception as exc:

                            logger.exception(
                                "WebSocket cleanup failed"
                            )

                            raise EngineHalt(
                                "WebSocket cleanup failed. "
                                "Automatic session retry disabled."
                            ) from exc

                logger.warning("SESSION CLEANUP COMPLETED")


    # =====================================
    # 11. CONTINUOUS PAPER TRADING
    # =====================================

    def run_trading_loop(self):

        with self.lock:

            self.running = True

        run_date = now_ist().date()

        last_checked_minute = None

        self.publish("Paper Trading Engine Running")

        logger.warning("TRADING LOOP STARTED")

        while not self.stop_event.is_set():

            self.heartbeat()

            now = now_ist()

            current_time = now.time()

            minute = now.floor("min")

            # Session date changed

            if now.date() != run_date:

                self.publish("Trading session changed")

                break

            # Market closed

            if current_time >= clock(15, 30):

                if self.paper["position"] is not None:

                    self.publish(
                        "WARNING: Market closed with "
                        "unresolved paper position"
                    )

                else:

                    self.publish("Market Closed")

                break

            # Daily trading completed

            if (

                current_time >= C.SQUARE_OFF

                and self.paper["position"] is None

            ):

                self.publish(
                    "Daily Paper Trading Completed"
                )

                break

            # WebSocket automatic recovery

            self.api.service_connection()

            self.heartbeat()

            # Wait for entry time

            if current_time < C.ENTRY_START:

                self.publish(
                    f"Waiting for entry time: {C.ENTRY_START}"
                )

                self.stop_event.wait(2)

                continue

            # Candle completion delay

            if now.second < 12:

                self.stop_event.wait(2)

                continue

            # Process once per minute

            if minute == last_checked_minute:

                self.stop_event.wait(2)

                continue

            last_checked_minute = minute

            signal = None

            premium = None

            status = "Monitoring Market"

            # Entry eligibility

            paper = self.snapshot()

            can_enter = (

                paper["position"] is None

                and not paper["stop_for_day"]

                and paper["trades_today"]
                < C.MAX_TRADES_PER_DAY

                and C.ENTRY_START
                <= minute.time()
                <= C.LAST_ENTRY

            )

            # Original 5-minute signal

            if (

                minute.minute % 5 == 0

                and minute.time() < C.SQUARE_OFF

                and (

                    can_enter

                    or paper["position"] is not None

                )

                and paper["last_bar"] != str(minute)

            ):

                paper["last_bar"] = str(minute)

                self.commit(paper)

                try:

                    signal = self.api.get_signal(minute)

                    status = "5-minute Signal Checked"

                except Exception as exc:

                    logger.warning(
                        "Signal unavailable: %s",
                        type(exc).__name__
                    )

                    status = (
                        f"Signal unavailable: "
                        f"{type(exc).__name__}"
                    )

            # Manage open position

            paper = self.snapshot()

            if paper["position"] is not None:

                position = paper["position"]

                reason = paper["exit_request"]

                current_time = now_ist().time()

                if current_time >= C.SQUARE_OFF:

                    reason = "SQUARE_OFF"

                elif reason is None:

                    if paper["pending_trail_exit"]:

                        reason = "PROFIT_TRAILING"

                    elif signal is not None:

                        if (

                            position["side"] == "CE"

                            and signal["EXIT_CE"]

                        ):

                            reason = "INDICATOR_EXIT"

                        elif (

                            position["side"] == "PE"

                            and signal["EXIT_PE"]

                        ):

                            reason = "INDICATOR_EXIT"

                if reason:

                    paper["exit_request"] = reason

                    self.commit(paper)

                try:

                    premium = self.api.get_live_premium(
                        position["token"]
                    )

                    if reason:

                        status = self.paper_sell(
                            premium,
                            reason
                        )

                        premium = None

                    else:

                        self.update_profit_trailing(premium)

                        if self.paper["pending_trail_exit"]:

                            status = (
                                "Profit Trailing Exit Scheduled"
                            )

                except EngineHalt:

                    raise

                except Exception as exc:

                    logger.warning(
                        "Live quote/exit unavailable: %s",
                        type(exc).__name__
                    )

                    status = (
                        f"Live quote/exit unavailable: "
                        f"{type(exc).__name__}"
                    )

                    premium = None

            # New paper buy

            elif (

                can_enter

                and signal is not None

                and now_ist()
                < minute + pd.Timedelta(minutes=1)

            ):

                try:

                    status, premium = self.paper_buy(
                        signal,
                        minute
                    )

                except EngineHalt:

                    raise

                except Exception as exc:

                    logger.warning(
                        "Paper entry skipped: %s",
                        type(exc).__name__
                    )

                    status = (
                        f"Paper entry skipped: "
                        f"{type(exc).__name__}"
                    )

            # Daily trade limit

            elif paper["stop_for_day"]:

                status = "Daily Profit Lock Activated"

            elif (

                paper["trades_today"]
                >= C.MAX_TRADES_PER_DAY

            ):

                status = "Maximum Daily Trades Completed"

            elif minute.time() > C.LAST_ENTRY:

                status = "New Entries Closed"

            # Persist verified candles

            try:

                self.api.archive_candles()

            except Exception:

                logger.exception("CANDLE ARCHIVE WARNING")

                status += " | Candle Archive Warning"

            self.publish(status, premium)

            self.stop_event.wait(2)

        if self.stop_event.is_set():

            self.publish("Paper Trading Engine Stopped")


    # =====================================
    # 12. AUTOMATIC DAILY SCHEDULER
    # =====================================

    def run_forever(self):

        with self.lock:

            if self.scheduler_running:

                logger.warning(
                    "Duplicate scheduler start prevented"
                )

                return

            self.scheduler_running = True

        logger.warning("AUTOMATIC DAILY SCHEDULER STARTED")

        attempt_date = None

        try:

            while not self.stop_event.is_set():

                self.heartbeat()

                now = now_ist()

                session_date = str(now.date())

                # Reset session attempt counter daily

                if attempt_date != session_date:

                    attempt_date = session_date

                    self.session_attempts = 0

                    logger.warning(
                        "NEW SCHEDULER DATE: %s",
                        session_date
                    )

                # Safety halt

                if self.halted_session == session_date:

                    self.publish(
                        "Safety Halt Active - Manual Review Required"
                    )

                    self.stop_event.wait(60)

                    continue

                # Check holiday calendar

                try:

                    trading_day = (
                        self.calendar.is_trading_day(now)
                    )

                except RuntimeError as exc:

                    self.publish(str(exc))

                    self.stop_event.wait(60)

                    continue

                # Weekend and holiday handling

                if not trading_day:

                    self.publish(
                        "Market Closed - Holiday or Weekend"
                    )

                    self.stop_event.wait(30)

                    continue

                # Daily startup time

                if now.time() < clock(9, 0):

                    self.publish(
                        "Waiting for daily startup at 09:00"
                    )

                    self.stop_event.wait(30)

                    continue

                # After market hours

                if now.time() >= clock(15, 30):

                    self.publish("Market Closed")

                    self.stop_event.wait(30)

                    continue

                # Successfully completed session

                if self.last_session == session_date:

                    self.publish("Daily Trading Completed")

                    self.stop_event.wait(
                        SCHEDULER_CHECK_INTERVAL
                    )

                    continue

                # Check persisted wallet

                try:

                    wallet = self.storage.load_wallet()

                    unresolved_today = (

                        wallet is not None

                        and wallet["date"] == session_date

                        and wallet["position"] is not None

                    )

                    unresolved_previous = (

                        wallet is not None

                        and wallet["date"] != session_date

                        and wallet["position"] is not None

                    )

                except Exception:

                    logger.exception("WALLET LOAD FAILED")

                    self.publish("Database unavailable")

                    self.stop_event.wait(30)

                    continue

                # Never discard an old unresolved position

                if unresolved_previous:

                    self.publish(
                        "Previous Session Position Unresolved - "
                        "Manual Review Required"
                    )

                    self.stop_event.wait(60)

                    continue

                # Square-off completed

                if (

                    now.time() >= C.SQUARE_OFF

                    and not unresolved_today

                ):

                    self.last_session = session_date

                    self.publish("Daily Trading Completed")

                    self.stop_event.wait(30)

                    continue

                # Start or recover current session

                self.session_attempts += 1

                self.publish(
                    f"Starting Session - "
                    f"Attempt {self.session_attempts}"
                )

                try:

                    self.start_session()

                    # Mark session completed only after
                    # the trading loop returns normally.

                    if not self.stop_event.is_set():

                        self.last_session = session_date

                    logger.warning(
                        "SESSION FINISHED: %s",
                        session_date
                    )

                except EngineHalt as exc:

                    # Database or cleanup safety failure:
                    # do not retry blindly.

                    self.halted_session = session_date

                    logger.exception(
                        "ENGINE SAFETY HALT"
                    )

                    self.publish(str(exc))

                    self.stop_event.wait(60)

                except Exception as exc:

                    # Temporary failure:
                    # allow retry during the same day.

                    logger.exception(
                        "SESSION FAILED - RETRY IN %s SECONDS",
                        SESSION_RETRY_DELAY
                    )

                    self.publish(

                        f"Session failed: "
                        f"{type(exc).__name__} | "
                        f"Retry in {SESSION_RETRY_DELAY}s"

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

            self.publish("Engine Scheduler Stopped")

            logger.warning("DAILY SCHEDULER EXITED")


    # =====================================
    # 13. STOP ENGINE
    # =====================================

    def stop(self):

        logger.warning("ENGINE STOP REQUESTED")

        self.stop_event.set()


    # =====================================
    # 14. DASHBOARD DATA
    # =====================================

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

        if paper is None:

            paper = self.storage.load_wallet()

        if paper is None:

            paper = {

                "initial_capital": C.PAPER_CAPITAL,

                "cash": C.PAPER_CAPITAL,

                "closed_trades": [],

                "position": None,

                "date": str(now_ist().date()),

                "trades_today": 0,

                "peak_daily_profit": 0.0

            }

        trades = paper["closed_trades"]

        position = paper["position"]

        today = str(now_ist().date())

        daily_trades = [

            row for row in trades

            if row["date"] == today

        ]

        total_pnl = sum(

            float(row["net_pnl"])

            for row in trades

        )

        daily_pnl = sum(

            float(row["net_pnl"])

            for row in daily_trades

        )

        wins = sum(

            row["net_pnl"] > 0

            for row in trades

        )

        losses = sum(

            row["net_pnl"] < 0

            for row in trades

        )

        total_trades = len(trades)

        win_rate = (

            wins / total_trades * 100

            if total_trades

            else 0.0

        )

        # Running net P&L

        running_pnl = None

        equity = (

            paper["cash"]

            if position is None

            else None

        )

        if (

            position is not None

            and premium is not None

            and np.isfinite(premium)

            and premium > 0

            and (

                now_ist() - pd.Timestamp(last_update)

            ).total_seconds() <= C.QUOTE_MAX_AGE

            and self.api is not None

            and self.api.connected

        ):

            quantity = position["quantity"]

            exit_price = max(

                0.0,

                premium - C.SLIPPAGE_POINTS

            )

            exit_fee = estimated_fee(

                exit_price,

                quantity

            )

            running_pnl = (

                exit_price - position["entry_price"]

            ) * quantity

            running_pnl -= (

                position["entry_fee"] + exit_fee

            )

            equity = (

                paper["cash"]

                + exit_price * quantity

                - exit_fee

            )

        else:

            premium = None

        # WebSocket status

        api_status = {

            "websocket_connected": False,

            "last_tick": None,

            "completed_candles": 0,

            "required_candles": C.MIN_WARMUP_CANDLES,

            "connection_attempts": 0,

            "recovery_requests": 0

        }

        if self.api is not None:

            try:

                api_status.update(
                    self.api.get_status()
                )

            except Exception:

                logger.exception(
                    "API STATUS UNAVAILABLE"
                )

        # Heartbeat age

        heartbeat_age = (

            now_ist() - pd.Timestamp(heartbeat)

        ).total_seconds()

        # Final dashboard response

        return {

            "mode": C.MODE,

            "market_status":
                self.calendar.get_status(),

            "engine_running": running,

            "scheduler_running": scheduler_running,

            "engine_message": status,

            "last_update": last_update,

            "last_heartbeat": heartbeat,

            "heartbeat_age_seconds":
                round(heartbeat_age, 2),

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

            "total_trades": total_trades,

            "winning_trades": int(wins),

            "losing_trades": int(losses),

            "win_rate": round(win_rate, 2),

            "trades_today":

                paper["trades_today"]

                if paper["date"] == today

                else 0,

            "max_trades":
                C.MAX_TRADES_PER_DAY,

            "peak_daily_profit":

                round(
                    paper["peak_daily_profit"],
                    2
                ),

            "locked_profit":

                get_locked_profit(
                    paper["peak_daily_profit"]
                ),

            "position": position,

            "live_premium": premium,

            "closed_trades": trades[-20:],

            **api_status

        }


# =========================================
# 15. LOCAL VS CODE EXECUTION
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

    engine = PaperEngine()

    try:

        print("=" * 50)

        print("ANGEL ONE PAPER TRADING")

        print("Virtual Capital:", C.PAPER_CAPITAL)

        print("Mode:", C.MODE)

        print("Starting engine...")

        print("=" * 50)

        engine.run_forever()

    except KeyboardInterrupt:

        engine.stop()

        print("Paper Trading Stopped")