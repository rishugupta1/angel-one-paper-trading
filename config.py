# =========================================
# CONFIGURATION - ANGEL ONE PAPER TRADING
# =========================================

import os

from datetime import time as clock

from pathlib import Path

from dotenv import load_dotenv


# =========================================
# LOAD ENVIRONMENT VARIABLES
# =========================================

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(
    dotenv_path=BASE_DIR / ".env",
    override=False,
    interpolate=False
)


# =========================================
# TRADING MODE
# =========================================

MODE = "PAPER"

PAPER_CAPITAL = 25000.0

IST = "Asia/Kolkata"


# =========================================
# ANGEL ONE CREDENTIALS
# =========================================

API_KEY = os.getenv("ANGEL_API_KEY")

CLIENT_CODE = os.getenv("ANGEL_CLIENT_CODE")

PIN = os.getenv("ANGEL_PIN")

TOTP_SECRET = os.getenv("ANGEL_TOTP_SECRET")


# =========================================
# INSTRUMENT SETTINGS
# =========================================

NIFTY_TOKEN = "99926000"

EXCHANGE = "NSE"

OPTION_EXCHANGE = "NFO"

INTERVAL = "FIVE_MINUTE"

QUANTITY = 65

STRIKE_GAP = 50


# =========================================
# ORIGINAL STRATEGY
# =========================================

EMA_FAST = 9

EMA_MEDIUM = 13

EMA_SLOW = 50

ST_PERIOD = 7

ST_MULTIPLIER = 3

ENTRY_OPERATOR = "AND"

EXIT_OPERATOR = "AND"


# =========================================
# TRADING TIMINGS
# =========================================

ENTRY_START = clock(9, 20)

LAST_ENTRY = clock(14, 30)

SQUARE_OFF = clock(15, 10)

MAX_TRADES_PER_DAY = 2


# =========================================
# PROFIT LOCK AND TRAILING
# =========================================

PROFIT_ACTIVATION = 1000

PROFIT_LOCK = 500

PROFIT_STEP = 250

LOCK_STEP = 200

STOP_LOSS = None

TAKE_PROFIT = None


# =========================================
# TRANSACTION COSTS
# =========================================

BROKERAGE_PER_ORDER = 20.0

SLIPPAGE_POINTS = 0.5

OTHER_COST_PCT = 0.10


# =========================================
# WEBSOCKET CONFIGURATION
# =========================================

MIN_WARMUP_CANDLES = 20

QUOTE_MAX_AGE = 60

REQUEST_DELAY = 15

MAX_RETRIES = 1

WS_GAP_SECONDS = 30

WS_OPTION_WAIT = 5

MAX_SOCKET_STARTS = 4

MAX_RECOVERY_REQUESTS = 3

ALLOW_REST_RECOVERY = True


# =========================================
# DATABASE CONFIGURATION
# =========================================

DATABASE_URL = os.getenv("DATABASE_URL")


# =========================================
# LOCAL STORAGE
# =========================================

CACHE_DIR = BASE_DIR / "angel_one_cache"

PAPER_DIR = BASE_DIR / "angel_one_paper"

LIVE_ARCHIVE = PAPER_DIR / "nifty_stream_candles"

WALLET_DIR = PAPER_DIR / "wallet"

STATE_FILE = WALLET_DIR / "wallet.json"

TRADES_FILE = WALLET_DIR / "paper_trades.csv"

OHLC = ["open", "high", "low", "close"]


for folder in [
    CACHE_DIR,
    PAPER_DIR,
    LIVE_ARCHIVE,
    WALLET_DIR
]:

    folder.mkdir(
        parents=True,
        exist_ok=True
    )