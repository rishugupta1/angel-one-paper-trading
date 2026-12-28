# =========================================
# STRATEGY ENGINE - NIFTY OPTION BUYING
# =========================================

import math

import numpy as np
import pandas as pd

from config import (
    IST,
    OHLC,
    EMA_FAST,
    EMA_MEDIUM,
    EMA_SLOW,
    ST_PERIOD,
    ST_MULTIPLIER,
    EXIT_OPERATOR,
    STRIKE_GAP,
    PROFIT_ACTIVATION,
    PROFIT_LOCK,
    PROFIT_STEP,
    LOCK_STEP,
    BROKERAGE_PER_ORDER,
    OTHER_COST_PCT
)


# =========================================
# EMPTY CANDLE DATA
# =========================================

def empty_candles():

    return pd.DataFrame(

        columns=OHLC + ["volume"],

        index=pd.DatetimeIndex(
            [],
            tz=IST,
            name="datetime"
        ),

        dtype=float
    )


# =========================================
# VERIFY CANDLES
# =========================================

def valid_candles(df):

    values = df[OHLC].to_numpy(
        dtype=float
    )

    valid = (

        np.isfinite(values).all(axis=1)

        & (values > 0).all(axis=1)

        & (
            df["low"]
            <= df[["open", "close"]].min(axis=1)
        )

        & (
            df["high"]
            >= df[["open", "close"]].max(axis=1)
        )

    )

    return df.loc[valid].copy()


# =========================================
# EMA 9, 13, 50
# =========================================

def calculate_ema(df):

    df = df.copy()

    df["EMA9"] = df["close"].ewm(
        span=EMA_FAST,
        adjust=False
    ).mean()

    df["EMA13"] = df["close"].ewm(
        span=EMA_MEDIUM,
        adjust=False
    ).mean()

    df["EMA50"] = df["close"].ewm(
        span=EMA_SLOW,
        adjust=False
    ).mean()

    return df


# =========================================
# SUPERTREND 7, 3
# =========================================

def calculate_supertrend(df):

    df = df.copy()

    high = df["high"]

    low = df["low"]

    close = df["close"]

    prev_close = close.shift(1)

    true_range = pd.concat(

        [
            high - low,

            abs(high - prev_close),

            abs(low - prev_close)
        ],

        axis=1

    ).max(axis=1)


    tr = true_range.to_numpy()

    atr = np.full(
        len(df),
        np.nan
    )


    if len(df) >= ST_PERIOD:

        atr[ST_PERIOD - 1] = (
            tr[:ST_PERIOD].mean()
        )

        for i in range(
            ST_PERIOD,
            len(df)
        ):

            atr[i] = (

                atr[i - 1] * (ST_PERIOD - 1)

                + tr[i]

            ) / ST_PERIOD


    hl2 = (
        (high + low) / 2
    ).to_numpy()


    basic_upper = (
        hl2 + ST_MULTIPLIER * atr
    )

    basic_lower = (
        hl2 - ST_MULTIPLIER * atr
    )


    close_array = close.to_numpy()

    final_upper = np.full(
        len(df),
        np.nan
    )

    final_lower = np.full(
        len(df),
        np.nan
    )

    st = np.full(
        len(df),
        np.nan
    )


    for i in range(
        ST_PERIOD - 1,
        len(df)
    ):

        if i == ST_PERIOD - 1:

            final_upper[i] = basic_upper[i]

            final_lower[i] = basic_lower[i]

            st[i] = final_upper[i]

            continue


        final_upper[i] = (

            basic_upper[i]

            if (

                basic_upper[i]
                < final_upper[i - 1]

                or close_array[i - 1]
                > final_upper[i - 1]

            )

            else final_upper[i - 1]

        )


        final_lower[i] = (

            basic_lower[i]

            if (

                basic_lower[i]
                > final_lower[i - 1]

                or close_array[i - 1]
                < final_lower[i - 1]

            )

            else final_lower[i - 1]

        )


        if st[i - 1] == final_upper[i - 1]:

            st[i] = (

                final_upper[i]

                if close_array[i] <= final_upper[i]

                else final_lower[i]

            )

        else:

            st[i] = (

                final_lower[i]

                if close_array[i] >= final_lower[i]

                else final_upper[i]

            )


    df["ATR"] = atr

    df["Supertrend"] = st

    return df


# =========================================
# PREVIOUS SESSION PIVOT POINTS
# =========================================

def calculate_pivots(
    df,
    previous_high,
    previous_low,
    previous_close
):

    df = df.copy()

    pivot = (

        previous_high

        + previous_low

        + previous_close

    ) / 3


    df["Pivot"] = pivot

    df["R1"] = 2 * pivot - previous_low

    df["S1"] = 2 * pivot - previous_high

    return df


# =========================================
# CROSSOVER FUNCTIONS
# =========================================

def crosses_above(a, b):

    return (

        (a > b)

        & (a.shift(1) <= b.shift(1))

    )


def crosses_below(a, b):

    return (

        (a < b)

        & (a.shift(1) >= b.shift(1))

    )


# =========================================
# ORIGINAL BUY AND EXIT SIGNALS
# =========================================

def generate_signals(df):

    df = df.copy()


    # =====================================
    # BUY CE
    # =====================================

    df["BUY_CE"] = (

        (df["close"] > df["R1"])

        & (df["close"] > df["Supertrend"])

        & (df["EMA9"] > df["EMA13"])

        & (df["EMA13"] > df["EMA50"])

    )


    # =====================================
    # BUY PE
    # =====================================

    df["BUY_PE"] = (

        (df["close"] < df["S1"])

        & (df["close"] < df["Supertrend"])

        & (df["EMA9"] < df["EMA13"])

        & (df["EMA13"] < df["EMA50"])

    )


    # =====================================
    # CE EXIT
    # =====================================

    ce_exit_st = crosses_below(

        df["close"],

        df["Supertrend"]

    )


    ce_exit_ema = crosses_below(

        df["EMA13"],

        df["EMA9"]

    )


    # =====================================
    # PE EXIT
    # =====================================

    pe_exit_st = crosses_above(

        df["close"],

        df["Supertrend"]

    )


    pe_exit_ema = crosses_above(

        df["EMA13"],

        df["EMA9"]

    )


    # =====================================
    # EXIT OPERATOR
    # =====================================

    if EXIT_OPERATOR == "AND":

        df["EXIT_CE"] = (

            ce_exit_st & ce_exit_ema

        )

        df["EXIT_PE"] = (

            pe_exit_st & pe_exit_ema

        )

    elif EXIT_OPERATOR == "OR":

        df["EXIT_CE"] = (

            ce_exit_st | ce_exit_ema

        )

        df["EXIT_PE"] = (

            pe_exit_st | pe_exit_ema

        )

    else:

        raise ValueError(
            "EXIT_OPERATOR must be AND or OR"
        )


    # Signal becomes available at candle close

    df.index = (

        df.index

        + pd.Timedelta(minutes=5)

    )

    return df


# =========================================
# COMPLETE STRATEGY CALCULATION
# =========================================

def calculate_strategy(
    df,
    previous_high,
    previous_low,
    previous_close
):

    df = calculate_ema(df)

    df = calculate_supertrend(df)

    df = calculate_pivots(

        df,

        previous_high,

        previous_low,

        previous_close

    )

    df = generate_signals(df)

    return df


# =========================================
# ATM STRIKE SELECTION
# =========================================

def get_atm_strike(spot_price):

    return int(

        math.floor(

            spot_price / STRIKE_GAP + 0.5

        ) * STRIKE_GAP

    )


# =========================================
# ESTIMATED TRANSACTION CHARGES
# =========================================

def estimated_fee(premium, quantity):

    return (

        BROKERAGE_PER_ORDER

        + premium * quantity
        * OTHER_COST_PCT / 100

    )


# =========================================
# ORIGINAL PROFIT TRAILING
# =========================================

def get_locked_profit(peak_profit):

    if peak_profit < PROFIT_ACTIVATION:

        return None


    steps = math.floor(

        (
            peak_profit - PROFIT_ACTIVATION
        )

        / PROFIT_STEP

    )


    return (

        PROFIT_LOCK

        + steps * LOCK_STEP

    )
# =========================================
# LIVE ENTRY CONDITION MONITOR
# =========================================

def build_entry_monitor(signal, bar_end):

    def check(label, actual, reference, operator):

        actual = float(actual)

        reference = float(reference)

        if not np.isfinite([actual, reference]).all():

            raise ValueError(
                "Indicator value unavailable"
            )

        if operator == ">":

            matched = actual > reference

        else:

            matched = actual < reference

        return {

            "label": label,

            "actual": round(actual, 2),

            "reference": round(reference, 2),

            "matched": bool(matched)

        }


    # =====================================
    # BUY CE CONDITIONS
    # =====================================

    ce_checks = [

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

    pe_checks = [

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

    ce_matched = sum(

        item["matched"]

        for item in ce_checks

    )

    pe_matched = sum(

        item["matched"]

        for item in pe_checks

    )


    # =====================================
    # FINAL SIGNAL STATUS
    # =====================================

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

        "ce": {

            "matched": ce_matched,

            "not_matched": 4 - ce_matched,

            "total": 4,

            "checks": ce_checks

        },

        "pe": {

            "matched": pe_matched,

            "not_matched": 4 - pe_matched,

            "total": 4,

            "checks": pe_checks

        },

        "indicators": {

            "close": round(float(signal["close"]), 2),

            "ema9": round(float(signal["EMA9"]), 2),

            "ema13": round(float(signal["EMA13"]), 2),

            "ema50": round(float(signal["EMA50"]), 2),

            "supertrend": round(
                float(signal["Supertrend"]), 2
            ),

            "r1": round(float(signal["R1"]), 2),

            "s1": round(float(signal["S1"]), 2)

        }

    }