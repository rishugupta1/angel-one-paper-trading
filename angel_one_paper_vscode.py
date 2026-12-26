# =========================================
# MAIN ANGEL ONE PAPER TRADING ENGINE
# =========================================

import json
import copy
import time
import threading

from datetime import time as clock

import numpy as np
import pandas as pd

import config as C

from angel_api import (
    AngelAPI,
    now_ist
)

from storage import Storage

from strategy import (
    estimated_fee,
    get_atm_strike,
    get_locked_profit
)


class EngineHalt(RuntimeError):

    pass


# =========================================
# MARKET HOLIDAY CALENDAR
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

                path.read_text(
                    encoding="utf-8"
                )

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
# PAPER TRADING ENGINE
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

        self.status = "Engine Ready"

        self.live_premium = None

        self.last_update = str(now_ist())

        self.last_session = None

        self.lock = threading.RLock()

        self.stop_event = threading.Event()


    # =====================================
    # UPDATE DASHBOARD STATUS
    # =====================================

    def publish(
        self,
        status,
        premium=None
    ):

        with self.lock:

            self.status = str(status)

            self.live_premium = premium

            self.last_update = str(
                now_ist()
            )


    # =====================================
    # ATOMIC WALLET UPDATE
    # =====================================

    def commit(self, candidate):

        try:

            self.storage.save_wallet(candidate)

        except Exception as exc:

            raise EngineHalt(

                "Database save failed. "

                "Engine stopped to protect wallet state."

            ) from exc

        with self.lock:

            self.paper = candidate


    def snapshot(self):

        with self.lock:

            return copy.deepcopy(
                self.paper
            )


    # =====================================
    # VIRTUAL OPTION BUY
    # =====================================

    def paper_buy(
        self,
        signal,
        bar_end
    ):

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


        # =================================
        # ORIGINAL ENTRY SIGNAL
        # =================================

        if signal["BUY_CE"]:

            side = "CE"

        elif signal["BUY_PE"]:

            side = "PE"

        else:

            return "No entry signal", None


        spot_price = float(
            signal["close"]
        )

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


        # =================================
        # CAPITAL AND SLIPPAGE
        # =================================

        entry_price = premium + C.SLIPPAGE_POINTS

        entry_fee = estimated_fee(

            entry_price,

            C.QUANTITY

        )

        investment = entry_price * C.QUANTITY

        required_capital = investment + entry_fee


        if required_capital > paper["cash"]:

            return (

                "Insufficient virtual balance",

                None

            )


        paper["cash"] -= required_capital


        # =================================
        # SAVE PAPER POSITION
        # =================================

        paper["position"] = {

            "date": paper["date"],

            "side": side,

            "symbol": str(
                contract["symbol"]
            ),

            "token": token,

            "expiry": str(
                contract["expiry_date"]
            ),

            "strike": get_atm_strike(
                spot_price
            ),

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

        return (

            f"PAPER BUY {side} | "

            f"Strike: {paper['position']['strike']} | "

            f"Premium: {entry_price:.2f}",

            premium

        )


    # =====================================
    # VIRTUAL OPTION SELL
    # =====================================

    def paper_sell(
        self,
        premium,
        reason
    ):

        paper = self.snapshot()

        position = paper["position"]

        if position is None:

            return "No open position"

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

            exit_price

            - position["entry_price"]

        ) * quantity

        charges = (

            position["entry_fee"]

            + exit_fee

        )

        net_pnl = gross_pnl - charges


        # =================================
        # RESTORE VIRTUAL CAPITAL
        # =================================

        paper["cash"] += (

            exit_price * quantity

            - exit_fee

        )

        paper["daily_gross"] += gross_pnl

        paper["peak_daily_profit"] = max(

            paper["peak_daily_profit"],

            paper["daily_gross"]

        )


        # =================================
        # SAVE CLOSED TRADE
        # =================================

        trade = {

            **position,

            "exit_time": str(now_ist()),

            "exit_price": round(
                exit_price,
                2
            ),

            "gross_pnl": round(
                gross_pnl,
                2
            ),

            "charges": round(
                charges,
                2
            ),

            "net_pnl": round(
                net_pnl,
                2
            ),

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

        return (

            f"PAPER SELL | {reason} | "

            f"P&L: ₹{net_pnl:,.2f}"

        )


    # =====================================
    # ORIGINAL PROFIT TRAILING
    # =====================================

    def update_profit_trailing(
        self,
        premium
    ):

        paper = self.snapshot()

        position = paper["position"]

        if position is None:

            return

        market_exit_price = max(

            0.0,

            premium - C.SLIPPAGE_POINTS

        )

        running_pnl = (

            market_exit_price

            - position["entry_price"]

        ) * position["quantity"]


        total_daily_pnl = (

            paper["daily_gross"]

            + running_pnl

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
    # START DAILY SESSION
    # =====================================

    def start_session(self):

        session_date = str(
            now_ist().date()
        )

        with self.storage.engine_lock():

            wallet = self.storage.initialize_wallet(

                session_date

            )

            with self.lock:

                self.paper = wallet

            self.api = AngelAPI(
                self.storage
            )

            self.publish(
                "Connecting Angel One"
            )


            try:

                self.api.login()

                previous = self.calendar.previous_session(

                    now_ist()

                )

                self.api.load_previous_pivots(
                    previous
                )

                self.api.load_option_contracts()

                self.api.load_saved_candles()

                self.api.start_websocket()

                self.run_trading_loop()


            finally:

                try:

                    self.api.archive_candles()

                except Exception:

                    print(
                        "Final candle archive unavailable"
                    )

                finally:

                    self.api.stop_websocket()

                with self.lock:

                    self.running = False


    # =====================================
    # CONTINUOUS PAPER TRADING
    # =====================================

    def run_trading_loop(self):

        with self.lock:

            self.running = True

        run_date = now_ist().date()

        last_checked_minute = None

        self.publish(
            "Paper Trading Engine Running"
        )


        while not self.stop_event.is_set():

            now = now_ist()

            current_time = now.time()

            minute = now.floor("min")


            if now.date() != run_date:

                self.publish(
                    "Trading session changed"
                )

                break


            # =================================
            # MARKET CLOSED
            # =================================

            if current_time >= clock(15, 30):

                if self.paper["position"] is not None:

                    self.publish(

                        "WARNING: Market closed with "

                        "unresolved paper position"

                    )

                else:

                    self.publish("Market Closed")

                break


            # =================================
            # DAILY TRADING COMPLETED
            # =================================

            if (

                current_time >= C.SQUARE_OFF

                and self.paper["position"] is None

            ):

                self.publish(
                    "Daily Paper Trading Completed"
                )

                break


            # =================================
            # WEBSOCKET AUTO RECOVERY
            # =================================

            self.api.service_connection()


            # =================================
            # WAIT FOR ENTRY TIME
            # =================================

            if current_time < C.ENTRY_START:

                self.publish(
                    "Waiting for 09:20 AM"
                )

                self.stop_event.wait(2)

                continue


            # =================================
            # CANDLE COMPLETION DELAY
            # =================================

            if now.second < 12:

                self.stop_event.wait(2)

                continue


            # Process once per minute.

            if minute == last_checked_minute:

                self.stop_event.wait(2)

                continue

            last_checked_minute = minute


            signal = None

            premium = None

            status = "Monitoring Market"


            # =================================
            # ENTRY ELIGIBILITY
            # =================================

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


            # =================================
            # CHECK ORIGINAL 5-MINUTE SIGNAL
            # =================================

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

                    signal = self.api.get_signal(
                        minute
                    )

                    status = "5-minute Signal Checked"

                except Exception as exc:

                    status = (

                        f"Signal unavailable: {exc}"

                    )


            # =================================
            # MANAGE OPEN POSITION
            # =================================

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

                        self.update_profit_trailing(
                            premium
                        )

                        if self.paper["pending_trail_exit"]:

                            status = (

                                "Profit Trailing Exit Scheduled"

                            )

                except EngineHalt:

                    raise

                except Exception as exc:

                    status = (

                        f"Live quote/exit unavailable: {exc}"

                    )

                    premium = None


            # =================================
            # NEW PAPER BUY
            # =================================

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

                    status = (

                        f"Paper entry skipped: {exc}"

                    )


            # =================================
            # DAILY TRADE LIMIT
            # =================================

            elif paper["stop_for_day"]:

                status = "Daily Profit Lock Activated"

            elif (

                paper["trades_today"]

                >= C.MAX_TRADES_PER_DAY

            ):

                status = "Maximum Daily Trades Completed"

            elif minute.time() > C.LAST_ENTRY:

                status = "New Entries Closed"


            # =================================
            # PERSIST VERIFIED CANDLES
            # =================================

            try:

                self.api.archive_candles()

            except Exception:

                status += " | Candle Archive Warning"


            self.publish(

                status,

                premium

            )

            self.stop_event.wait(2)


        if self.stop_event.is_set():

            self.publish(
                "Paper Trading Engine Stopped"
            )


    # =====================================
    # AUTOMATIC DAILY SCHEDULER
    # =====================================

    def run_forever(self):

        while not self.stop_event.is_set():

            now = now_ist()

            session_date = str(
                now.date()
            )

            try:

                trading_day = (
                    self.calendar.is_trading_day(now)
                )

            except RuntimeError as exc:

                self.publish(str(exc))

                self.stop_event.wait(60)

                continue


            if not trading_day:

                self.publish(

                    "Market Closed - Holiday or Weekend"

                )

                self.stop_event.wait(30)

                continue


            if now.time() < clock(9, 0):

                self.publish(

                    "Waiting for daily startup at 09:00"

                )

                self.stop_event.wait(30)

                continue


            if now.time() >= clock(15, 30):

                self.stop_event.wait(30)

                continue


            if self.last_session == session_date:

                self.stop_event.wait(15)

                continue


            try:

                wallet = self.storage.load_wallet()

                unresolved_today = (

                    wallet is not None

                    and wallet["date"] == session_date

                    and wallet["position"] is not None

                )

            except Exception:

                self.publish(
                    "Database unavailable"
                )

                self.stop_event.wait(30)

                continue


            if (

                now.time() >= C.SQUARE_OFF

                and not unresolved_today

            ):

                self.publish(
                    "Daily Trading Completed"
                )

                self.stop_event.wait(30)

                continue


            self.last_session = session_date


            try:

                self.start_session()

            except EngineHalt as exc:

                self.publish(str(exc))

            except Exception as exc:

                self.publish(

                    f"Session failed: {type(exc).__name__}"

                )


            with self.lock:

                self.running = False

            self.stop_event.wait(15)


    # =====================================
    # STOP ENGINE
    # =====================================

    def stop(self):

        self.stop_event.set()


    # =====================================
    # DASHBOARD DATA
    # =====================================

    def get_dashboard(self):

        with self.lock:

            paper = copy.deepcopy(self.paper)

            status = self.status

            running = self.running

            premium = self.live_premium

            last_update = self.last_update


        if paper is None:

            paper = self.storage.load_wallet()


        if paper is None:

            paper = {

                "initial_capital":
                    C.PAPER_CAPITAL,

                "cash":
                    C.PAPER_CAPITAL,

                "closed_trades": [],

                "position": None,

                "date": str(now_ist().date()),

                "trades_today": 0,

                "peak_daily_profit": 0.0

            }


        trades = paper["closed_trades"]

        position = paper["position"]

        today = str(
            now_ist().date()
        )

        daily_trades = [

            row

            for row in trades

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


        # =================================
        # RUNNING NET P&L
        # =================================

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

                now_ist()

                - pd.Timestamp(last_update)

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

                exit_price

                - position["entry_price"]

            ) * quantity

            running_pnl -= (

                position["entry_fee"]

                + exit_fee

            )

            equity = (

                paper["cash"]

                + exit_price * quantity

                - exit_fee

            )

        else:

            premium = None


        # =================================
        # WEBSOCKET STATUS
        # =================================

        api_status = {

            "websocket_connected": False,

            "last_tick": None,

            "completed_candles": 0,

            "required_candles":
                C.MIN_WARMUP_CANDLES,

            "connection_attempts": 0,

            "recovery_requests": 0

        }

        if self.api is not None:

            api_status = self.api.get_status()


        # =================================
        # FINAL DASHBOARD RESPONSE
        # =================================

        return {

            "mode": C.MODE,

            "market_status":
                self.calendar.get_status(),

            "engine_running": running,

            "engine_message": status,

            "last_update": last_update,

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

            "win_rate":
                round(win_rate, 2),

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

            "closed_trades":
                trades[-20:],

            **api_status

        }


# =========================================
# LOCAL VS CODE EXECUTION
# =========================================

if __name__ == "__main__":

    engine = PaperEngine()

    try:

        print("ANGEL ONE PAPER TRADING")

        print("Virtual Capital:", C.PAPER_CAPITAL)

        print("Mode:", C.MODE)

        print("Starting engine...")

        engine.run_forever()

    except KeyboardInterrupt:

        engine.stop()

        print("Paper Trading Stopped")