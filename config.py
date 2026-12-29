# =========================================
# CONFIGURATION - ANGEL ONE PAPER TRADING
# =========================================

import os

from datetime import time as clock
from pathlib import Path
from dotenv import load_dotenv


# =========================================
# 01. LOAD ENVIRONMENT VARIABLES
# =========================================

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(
    dotenv_path=BASE_DIR / ".env",
    override=False,
    interpolate=False
)


# =========================================
# 02. TRADING MODE
# =========================================

MODE = "PAPER"

PAPER_CAPITAL = 25000.0

IST = "Asia/Kolkata"


# =========================================
# 03. ANGEL ONE CREDENTIALS
# =========================================

API_KEY = os.getenv("ANGEL_API_KEY")

CLIENT_CODE = os.getenv("ANGEL_CLIENT_CODE")

PIN = os.getenv("ANGEL_PIN")

TOTP_SECRET = os.getenv("ANGEL_TOTP_SECRET")


# =========================================
# 04. INSTRUMENT SETTINGS
# =========================================

NIFTY_TOKEN = "99926000"

EXCHANGE = "NSE"

OPTION_EXCHANGE = "NFO"

INTERVAL = "FIVE_MINUTE"

QUANTITY = 65

STRIKE_GAP = 50


# =========================================
# 05. ORIGINAL STRATEGY
# =========================================

EMA_FAST = 9

EMA_MEDIUM = 13

EMA_SLOW = 50

ST_PERIOD = 7

ST_MULTIPLIER = 3

ENTRY_OPERATOR = "AND"

EXIT_OPERATOR = "AND"


# =========================================
# 06. TRADING TIMINGS - IST
# =========================================

ENTRY_START = clock(9, 20)

LAST_ENTRY = clock(14, 30)

SQUARE_OFF = clock(15, 10)

MAX_TRADES_PER_DAY = 2


# =========================================
# 07. PROFIT LOCK AND TRAILING
# =========================================

PROFIT_ACTIVATION = 1000

PROFIT_LOCK = 500

PROFIT_STEP = 250

LOCK_STEP = 200

STOP_LOSS = None

TAKE_PROFIT = None


# =========================================
# 08. TRANSACTION COSTS
# =========================================

BROKERAGE_PER_ORDER = 20.0

SLIPPAGE_POINTS = 0.5

OTHER_COST_PCT = 0.10


# =========================================
# 09. HISTORICAL DATA CONFIGURATION
# =========================================

# Disable local warmup collection.

LOCAL_WARMUP_ENABLED = False

MIN_WARMUP_CANDLES = 0


# Load existing historical data from Angel One.

HISTORY_LOOKBACK_DAYS = 7

HISTORY_MINIMUM = max(
    EMA_SLOW,
    ST_PERIOD
)


# =========================================
# 10. WEBSOCKET CONFIGURATION
# =========================================

QUOTE_MAX_AGE = 60

REQUEST_DELAY = 15

MAX_RETRIES = 1

WS_GAP_SECONDS = 30

WS_OPTION_WAIT = 5

MAX_SOCKET_STARTS = 4


# Disable old local candle recovery process.

MAX_RECOVERY_REQUESTS = 0

ALLOW_REST_RECOVERY = False


# =========================================
# 11. DATABASE CONFIGURATION
# =========================================

DATABASE_URL = os.getenv("DATABASE_URL")


# =========================================
# 12. LOCAL STORAGE CONFIGURATION
# =========================================

CACHE_DIR = BASE_DIR / "angel_one_cache"

PAPER_DIR = BASE_DIR / "angel_one_paper"

LIVE_ARCHIVE = PAPER_DIR / "nifty_stream_candles"

WALLET_DIR = PAPER_DIR / "wallet"

STATE_FILE = WALLET_DIR / "wallet.json"

TRADES_FILE = WALLET_DIR / "paper_trades.csv"

OHLC = ["open", "high", "low", "close"]


# =========================================
# 13. CONFIGURATION VALIDATION
# =========================================

def validate_config():

    # Paper trading safety

    if MODE != "PAPER":

        raise ValueError(
            "Only PAPER trading mode is supported"
        )

    if PAPER_CAPITAL <= 0:

        raise ValueError(
            "PAPER_CAPITAL must be positive"
        )


    # Instrument validation

    if QUANTITY <= 0:

        raise ValueError(
            "QUANTITY must be positive"
        )

    if STRIKE_GAP <= 0:

        raise ValueError(
            "STRIKE_GAP must be positive"
        )


    # EMA validation

    if not (

        0 < EMA_FAST < EMA_MEDIUM < EMA_SLOW

    ):

        raise ValueError(
            "Invalid EMA configuration"
        )


    # Supertrend validation

    if ST_PERIOD <= 0 or ST_MULTIPLIER <= 0:

        raise ValueError(
            "Invalid Supertrend configuration"
        )


    # Strategy operator validation

    if ENTRY_OPERATOR not in ("AND", "OR"):

        raise ValueError(
            "Invalid ENTRY_OPERATOR"
        )

    if EXIT_OPERATOR not in ("AND", "OR"):

        raise ValueError(
            "Invalid EXIT_OPERATOR"
        )


    # Trading timings validation

    if not (

        clock(9, 15)

        <= ENTRY_START

        < LAST_ENTRY

        < SQUARE_OFF

        < clock(15, 30)

    ):

        raise ValueError(
            "Invalid trading timings"
        )


    if MAX_TRADES_PER_DAY <= 0:

        raise ValueError(
            "MAX_TRADES_PER_DAY must be positive"
        )


    # Profit trailing validation

    if PROFIT_STEP <= 0 or LOCK_STEP <= 0:

        raise ValueError(
            "Invalid profit trailing steps"
        )

    if not (

        0 <= PROFIT_LOCK < PROFIT_ACTIVATION

    ):

        raise ValueError(
            "Invalid profit lock configuration"
        )


    # Historical indicator data validation

    if HISTORY_LOOKBACK_DAYS <= 0:

        raise ValueError(
            "Invalid historical lookback"
        )

    if HISTORY_MINIMUM < max(
        EMA_SLOW,
        ST_PERIOD
    ):

        raise ValueError(
            "Insufficient historical indicator data"
        )


    # Local warmup disabled

    if LOCAL_WARMUP_ENABLED:

        if MIN_WARMUP_CANDLES < ST_PERIOD:

            raise ValueError(
                "Invalid local warmup configuration"
            )

    elif MIN_WARMUP_CANDLES != 0:

        raise ValueError(
            "Local warmup must be zero when disabled"
        )


    # API and WebSocket validation

    if REQUEST_DELAY <= 0:

        raise ValueError(
            "REQUEST_DELAY must be positive"
        )

    if QUOTE_MAX_AGE <= 0:

        raise ValueError(
            "QUOTE_MAX_AGE must be positive"
        )

    if WS_GAP_SECONDS <= 0:

        raise ValueError(
            "WS_GAP_SECONDS must be positive"
        )

    if WS_OPTION_WAIT <= 0:

        raise ValueError(
            "WS_OPTION_WAIT must be positive"
        )

    if MAX_SOCKET_STARTS < 1:

        raise ValueError(
            "MAX_SOCKET_STARTS must be at least 1"
        )

    if MAX_RECOVERY_REQUESTS < 0:

        raise ValueError(
            "Invalid MAX_RECOVERY_REQUESTS"
        )


# =========================================
# 14. EXECUTE CONFIGURATION VALIDATION
# =========================================

validate_config()


# =========================================
# 15. CREATE REQUIRED DIRECTORIES
# =========================================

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