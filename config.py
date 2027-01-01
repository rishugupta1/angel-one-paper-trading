# =========================================
# ANGEL ONE PAPER TRADING - CONFIGURATION
# NO LOCAL WARMUP COLLECTION
# =========================================

import os

from datetime import time as clock
from pathlib import Path
from dotenv import load_dotenv


# =========================================
# 01. ENVIRONMENT VARIABLES
# =========================================

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(
    dotenv_path=BASE_DIR / ".env",
    override=False,
    interpolate=False
)


# =========================================
# 02. PAPER TRADING MODE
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
# 05. TRADING STRATEGY
# =========================================

EMA_FAST = 9

EMA_MEDIUM = 13

EMA_SLOW = 50

ST_PERIOD = 7

ST_MULTIPLIER = 3

# All four entry conditions must match.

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
MAX_LOSS_PER_TRADE = 400

PROFIT_ACTIVATION = 600

PROFIT_LOCK = 400

PROFIT_STEP = 200

LOCK_STEP = 150

# Fixed SL/TP is not implemented
# in the current paper trading engine.

STOP_LOSS = None

TAKE_PROFIT = None


# =========================================
# 08. TRANSACTION COSTS
# =========================================

BROKERAGE_PER_ORDER = 20.0

SLIPPAGE_POINTS = 0.5

OTHER_COST_PCT = 0.10


# =========================================
# 09. DIRECT ANGEL ONE INDICATOR DATA
# =========================================

# Disable local candle collection.

LOCAL_WARMUP_ENABLED = False

MIN_WARMUP_CANDLES = 0

# Real historical indicator inputs remain required.

HISTORY_LOOKBACK_DAYS = 7

HISTORY_MINIMUM = max(
    EMA_SLOW,
    ST_PERIOD
)


# =========================================
# 10. API AND WEBSOCKET CONFIGURATION
# =========================================

QUOTE_MAX_AGE = 60

REQUEST_DELAY = 15

MAX_RETRIES = 1

WS_GAP_SECONDS = 30

WS_OPTION_WAIT = 5

MAX_SOCKET_STARTS = 4


# Disable old local candle recovery.
# Direct Angel One historical data remains enabled.

MAX_RECOVERY_REQUESTS = 0

ALLOW_REST_RECOVERY = False


# =========================================
# 11. DATABASE CONFIGURATION
# =========================================

DATABASE_URL = os.getenv("DATABASE_URL")


# =========================================
# 12. STORAGE CONFIGURATION
# =========================================

CACHE_DIR = BASE_DIR / "angel_one_cache"

PAPER_DIR = BASE_DIR / "angel_one_paper"

LIVE_ARCHIVE = PAPER_DIR / "nifty_stream_candles"

WALLET_DIR = PAPER_DIR / "wallet"

STATE_FILE = WALLET_DIR / "wallet.json"

TRADES_FILE = WALLET_DIR / "paper_trades.csv"

OHLC = [
    "open",
    "high",
    "low",
    "close"
]


# =========================================
# 13. CONFIGURATION VALIDATION
# =========================================

def validate_config():

    if MODE != "PAPER":

        raise ValueError(
            "Only PAPER trading mode is supported"
        )

    if PAPER_CAPITAL <= 0:

        raise ValueError(
            "PAPER_CAPITAL must be positive"
        )

    if QUANTITY <= 0 or STRIKE_GAP <= 0:

        raise ValueError(
            "Invalid instrument quantity or strike gap"
        )

    if INTERVAL != "FIVE_MINUTE":

        raise ValueError(
            "The current engine requires FIVE_MINUTE candles"
        )

    if not (
        0 < EMA_FAST < EMA_MEDIUM < EMA_SLOW
    ):

        raise ValueError(
            "Invalid EMA configuration"
        )

    if ST_PERIOD <= 0 or ST_MULTIPLIER <= 0:

        raise ValueError(
            "Invalid Supertrend configuration"
        )

    if ST_PERIOD > EMA_SLOW:

        raise ValueError(
            "ST_PERIOD cannot exceed the API's EMA_SLOW history minimum"
        )

    if ENTRY_OPERATOR != "AND":

        raise ValueError(
            "The current entry monitor requires all 4 conditions"
        )

    if EXIT_OPERATOR not in ("AND", "OR"):

        raise ValueError(
            "Invalid EXIT_OPERATOR"
        )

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

    if STOP_LOSS is not None or TAKE_PROFIT is not None:

        raise ValueError(
            "Fixed SL/TP requires implementation "
            "in the paper trading engine"
        )

    if any(cost < 0 for cost in (

        BROKERAGE_PER_ORDER,

        SLIPPAGE_POINTS,

        OTHER_COST_PCT

    )):

        raise ValueError(
            "Transaction costs must not be negative"
        )

    if LOCAL_WARMUP_ENABLED or MIN_WARMUP_CANDLES != 0:

        raise ValueError(
            "Local warmup must remain disabled"
        )

    if HISTORY_LOOKBACK_DAYS != 7:

        raise ValueError(
            "Keep history lookback aligned "
            "with AngelOnlyAPI.HISTORY_DAYS (7)"
        )

    if HISTORY_MINIMUM != max(
        EMA_SLOW,
        ST_PERIOD
    ):

        raise ValueError(
            "Invalid historical indicator minimum"
        )

    if REQUEST_DELAY <= 0 or MAX_RETRIES < 1:

        raise ValueError(
            "Invalid API request configuration"
        )

    if min(

        QUOTE_MAX_AGE,

        WS_GAP_SECONDS,

        WS_OPTION_WAIT

    ) <= 0:

        raise ValueError(
            "Invalid WebSocket timing configuration"
        )

    if MAX_SOCKET_STARTS < 1:

        raise ValueError(
            "MAX_SOCKET_STARTS must be at least 1"
        )

    if MAX_RECOVERY_REQUESTS != 0 or ALLOW_REST_RECOVERY:

        raise ValueError(
            "Old local candle recovery must remain disabled"
        )


# =========================================
# 14. EXECUTE VALIDATION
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