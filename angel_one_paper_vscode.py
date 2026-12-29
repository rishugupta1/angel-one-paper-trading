
# ==========================================
# MAIN ANGEL ONE PAPER TRADING ENGINE
# WITHOUT LIVE WARMUP WAITING
# ==========================================

import json
import copy
import time
import threading
import logging
import re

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


# ==========================================
# 01. LOGGING CONFIGURATION
# ==========================================

logger = logging.getLogger("paper_engine")

SESSION_RETRY_DELAY = 60

SCHEDULER_CHECK_INTERVAL = 15


class EngineHalt(RuntimeError):
    pass


# ==========================================
# 02. SAFE ERROR DIAGNOSTICS
# ==========================================

def diagnostic_error(exc):

    message = str(exc)

    known_errors = {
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
        "Indicator history unavailable",
        "Database save failed. Engine stopped to protect wallet state."
    }

    if isinstance(exc, RuntimeError):

        if message in known_errors:
            return message

        if re.fullmatch(
            r"Contract missing: [0-9]+ (CE|PE)",
            message
        ):
            return message

    return type(exc).__name__


# ==========================================
# 03. MARKET HOLIDAY CALENDAR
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

        self.storage = Storage()
        self.calendar = MarketCalendar()

        self.api = None
        self.paper = None

        self.running = False
        self.scheduler_running = False

       