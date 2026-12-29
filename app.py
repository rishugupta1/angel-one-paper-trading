# ==========================================
# ANGEL ONE PAPER TRADING DASHBOARD
# NO LOCAL WARMUP COLLECTION
# ==========================================

import os
import hmac
import threading
import logging

from flask import Flask, jsonify, Response, request

from angel_one_paper_vscode import PaperEngine


# ==========================================
# 01. FLASK CONFIGURATION
# ==========================================

app = Flask(__name__)

DASHBOARD_USERNAME = os.getenv(
    "DASHBOARD_USERNAME", "admin"
)

DASHBOARD_PASSWORD = os.getenv(
    "DASHBOARD_PASSWORD"
)

if not DASHBOARD_PASSWORD:

    raise RuntimeError(
        "DASHBOARD_PASSWORD is required"
    )


# ==========================================
# 02. ENGINE CONFIGURATION
# ==========================================

logger = logging.getLogger("paper_engine")

engine = PaperEngine()

engine_thread = None

engine_lock = threading.Lock()


# ==========================================
# 03. START PAPER TRADING ENGINE
# ==========================================

def run_engine():

    try:

        logger.warning(
            "Paper trading engine started"
        )

        engine.run_forever()

    except Exception:

        logger.exception(
            "ENGINE CRASH DETECTED"
        )

    finally:

        logger.warning(
            "ENGINE THREAD EXITED"
        )


def start_engine_once():

    global engine_thread

    with engine_lock:

        if engine_thread is not None:

            return

        engine_thread = threading.Thread(

            target=run_engine,

            daemon=True,

            name="paper-trading-engine"

        )

        engine_thread.start()


def engine_alive():

    return (

        engine_thread is not None

        and engine_thread.is_alive()

    )


# ==========================================
# 04. DASHBOARD AUTHENTICATION
# ==========================================

def authorized():

    auth = request.authorization

    return bool(

        auth

        and hmac.compare_digest(

            (auth.username or "").encode(),

            DASHBOARD_USERNAME.encode()

        )

        and hmac.compare_digest(

            (auth.password or "").encode(),

            DASHBOARD_PASSWORD.encode()

        )

    )


def unauthorized():

    return Response(

        "Authentication Required",

        401,

        {
            "WWW-Authenticate":
            'Basic realm="Paper Trading"'
        }

    )


# ==========================================
# 05. AUTOMATIC ENGINE STARTUP
# ==========================================

@app.before_request
def start_worker_engine():

    start_engine_once()


# ==========================================
# 06. SECURITY HEADERS
# ==========================================

@app.after_request
def security_headers(response):

    response.headers["Cache-Control"] = "no-store"

    response.headers["X-Content-Type-Options"] = "nosniff"

    response.headers["X-Frame-Options"] = "DENY"

    return response


# ==========================================
# 07. HEALTH CHECK
# ==========================================

@app.route("/health", methods=["GET", "HEAD"])
def health():

    return jsonify({

        "status": "ok",

        "service": "angel-one-paper-trading",

        "mode": "paper",

        "engine_thread_alive": engine_alive(),

        "worker_pid": os.getpid()

    })


# ==========================================
# 08. DASHBOARD API
# UPDATED ERROR HANDLING
# ==========================================

@app.route("/api/status", methods=["GET"])
def api_status():

    if not authorized():
        return unauthorized()

    try:

        # Check dashboard method availability
        dashboard_method = getattr(
            engine,
            "get_dashboard",
            None
        )

        if not callable(dashboard_method):

            app.logger.error(
                "PaperEngine.get_dashboard() is missing"
            )

            return jsonify({
                "status": "error",
                "mode": "paper",
                "error": "Dashboard method missing",
                "engine_thread_alive": engine_alive()
            }), 503

        # Fetch actual dashboard data
        data = dashboard_method()

        if not isinstance(data, dict):

            raise TypeError(
                "Dashboard must return a dictionary"
            )

        data = dict(data)

        data["engine_thread_alive"] = engine_alive()
        data["mode"] = "paper"

        return jsonify(data), 200

    except Exception:

        app.logger.exception(
            "DASHBOARD API ERROR"
        )

        return jsonify({
            "status": "error",
            "mode": "paper",
            "error": "Dashboard data unavailable",
            "engine_thread_alive": engine_alive()
        }), 503
# ==========================================
# 09. LIVE DASHBOARD HTML
# ==========================================

HTML = r"""
<!DOCTYPE html>

<html lang="en">

<head>

<meta charset="UTF-8">

<meta name="viewport"
      content="width=device-width, initial-scale=1">

<title>Angel One Paper Trading</title>

<style>

* {
    box-sizing: border-box;
}

body {
    margin: 0;
    padding: 24px;
    background: #0b1220;
    color: #e2e8f0;
    font-family: Arial, sans-serif;
}

.container {
    max-width: 1400px;
    margin: auto;
}

h1 {
    margin: 0 0 8px;
    font-size: 28px;
}

h2 {
    font-size: 19px;
    margin: 0 0 16px;
}

.muted {
    color: #94a3b8;
    font-size: 13px;
}

.section, .card {
    background: #151e30;
    border: 1px solid #263449;
    border-radius: 12px;
    padding: 18px;
}

.section {
    margin-top: 18px;
}

.grid {
    display: grid;
    grid-template-columns:
        repeat(auto-fit, minmax(170px, 1fr));
    gap: 12px;
    margin-top: 18px;
}

.monitor-grid {
    display: grid;
    grid-template-columns:
        repeat(2, minmax(0, 1fr));
    gap: 12px;
    margin-top: 16px;
}

.status {
    display: grid;
    grid-template-columns:
        repeat(auto-fit, minmax(220px, 1fr));
    gap: 12px;
    line-height: 1.6;
}

.value {
    font-size: 23px;
    font-weight: bold;
    margin-top: 8px;
}

.green {
    color: #22c55e;
}

.red {
    color: #ef4444;
}

.yellow {
    color: #facc15;
}

.blue {
    color: #60a5fa;
}

.table-wrapper {
    overflow-x: auto;
}

table {
    width: 100%;
    border-collapse: collapse;
    white-space: nowrap;
}

th, td {
    text-align: left;
    padding: 11px 8px;
    border-bottom: 1px solid #263449;
    font-size: 13px;
}

th {
    color: #94a3b8;
}

progress {
    width: 100%;
    height: 10px;
    accent-color: #22c55e;
    margin: 10px 0;
}

p {
    line-height: 1.5;
}

@media(max-width: 700px) {

    body {
        padding: 12px;
    }

    .section, .card {
        padding: 14px;
    }

    .monitor-grid {
        grid-template-columns: 1fr;
    }

    .grid {
        grid-template-columns:
            repeat(2, minmax(0, 1fr));
    }

    .value {
        font-size: 18px;
        overflow-wrap: anywhere;
    }

}

</style>

</head>

<body>

<div class="container">

<h1>Angel One Paper Trading</h1>

<div class="muted">
    NIFTY Option Buying | 5 Minute | PAPER MODE
</div>


<!-- ======================================
     MARKET AND ENGINE STATUS
======================================= -->

<div class="section status">

    <div>
        Market Status:
        <strong id="market">--</strong>
    </div>

    <div>
        WebSocket:
        <strong id="websocket">--</strong>
    </div>

    <div>
        Trading Engine:
        <strong id="engine">--</strong>
    </div>

    <div>
        Data Source:
        <strong id="source">--</strong>
    </div>

    <div>
        Current Time:
        <span id="current_time">--</span>
    </div>

    <div>
        Last NIFTY Tick:
        <span id="last_tick">--</span>
    </div>

    <div>
        Historical Indicator Data:
        <strong id="history">--</strong>
    </div>

    <div>
        Status:
        <span id="message">Connecting...</span>
    </div>

</div>


<!-- ======================================
     LIVE STRATEGY MONITOR
======================================= -->

<div class="section">

    <h2>Live Strategy Monitor</h2>

    <div class="muted">
        Latest evaluated completed 5-minute candle.
        Signal is not a confirmed paper entry.
    </div>

    <p>
        Entry Signal:
        <strong id="entry_signal">--</strong>
    </p>

    <div class="status">

        <div>
            Candle Close:
            <span id="signal_candle">--</span>
        </div>

        <div>
            Data Feed:
            <strong id="signal_feed">--</strong>
        </div>

        <div>
            Entry Window:
            <strong id="signal_window">--</strong>
        </div>

    </div>

    <p id="signal_reason" class="muted">
        Waiting for Angel One data...
    </p>

    <p class="muted">
        Last Engine Evaluation:
        <span id="last_evaluated">--</span>
    </p>

    <div class="monitor-grid" id="monitors"></div>


    <!-- INDICATOR VALUES -->

    <h2 style="margin-top:20px">
        Indicator Values
    </h2>

    <div class="table-wrapper">

        <table>

            <thead>

                <tr>
                    <th>NIFTY Close</th>
                    <th>EMA 9</th>
                    <th>EMA 13</th>
                    <th>EMA 50</th>
                    <th>Supertrend</th>
                    <th>R1</th>
                    <th>S1</th>
                </tr>

            </thead>

            <tbody>

                <tr>
                    <td id="ind_close">--</td>
                    <td id="ind_ema9">--</td>
                    <td id="ind_ema13">--</td>
                    <td id="ind_ema50">--</td>
                    <td id="ind_supertrend">--</td>
                    <td id="ind_r1">--</td>
                    <td id="ind_s1">--</td>
                </tr>

            </tbody>

        </table>

    </div>

</div>


<!-- ======================================
     CAPITAL AND P&L
======================================= -->

<div class="grid" id="metrics"></div>


<!-- ======================================
     OPEN PAPER POSITION
======================================= -->

<div class="section">

    <h2>Open Paper Position</h2>

    <p id="position_status">
        No Open Position
    </p>

    <div class="table-wrapper">

        <table>

            <thead>

                <tr>
                    <th>Symbol</th>
                    <th>Side</th>
                    <th>Strike</th>
                    <th>Quantity</th>
                    <th>Entry Time</th>
                    <th>Entry Price</th>
                    <th>Live Premium</th>
                    <th>Running P&amp;L</th>
                </tr>

            </thead>

            <tbody id="position_body"></tbody>

        </table>

    </div>

</div>


<!-- ======================================
     RECENT TRADE HISTORY
======================================= -->

<div class="section">

    <h2>Recent Trade History</h2>

    <div class="table-wrapper">

        <table>

            <thead>

                <tr>
                    <th>Date</th>
                    <th>Side</th>
                    <th>Strike</th>
                    <th>Entry Time</th>
                    <th>Exit Time</th>
                    <th>Entry Price</th>
                    <th>Exit Price</th>
                    <th>Net P&amp;L</th>
                    <th>Exit Reason</th>
                </tr>

            </thead>

            <tbody id="trades_body"></tbody>

        </table>

    </div>

</div>

<p id="last_updated" class="muted">
    Waiting for dashboard data...
</p>

</div>


<!-- ======================================
     DASHBOARD JAVASCRIPT
======================================= -->

<script>

const $ = id => document.getElementById(id);

const finite = v =>

    v != null

    && v !== ""

    && Number.isFinite(Number(v));


const number = v => finite(v)

    ? Number(v).toLocaleString("en-IN", {

        minimumFractionDigits: 2,

        maximumFractionDigits: 2

    })

    : "--";


const money = v => finite(v)

    ? "₹" + number(v)

    : "--";


function set(id, value, color="") {

    $(id).textContent = value ?? "--";

    $(id).className = color;

}


// ======================================
// CREATE CAPITAL AND P&L CARDS
// ======================================

const cards = [

    ["capital", "Initial Capital"],

    ["cash", "Available Cash"],

    ["equity", "Virtual Equity"],

    ["total_pnl", "Total Net P&L"],

    ["daily_pnl", "Today's Closed P&L"],

    ["running_pnl", "Live Running P&L"],

    ["total_trades", "Total Closed Trades"],

    ["wins", "Winning Trades"],

    ["losses", "Losing Trades"],

    ["win_rate", "Win Rate"],

    ["today_trades", "Today's Trades"],

    ["locked_profit", "Profit Locked"]

];


for (const [id, label] of cards) {

    const card = document.createElement("div");

    card.className = "card";

    const name = document.createElement("div");

    name.className = "muted";

    name.textContent = label;

    const value = document.createElement("div");

    value.id = id;

    value.className = "value";

    value.textContent = "--";

    card.append(name, value);

    $("metrics").append(card);

}


function metric(id, value, color="") {

    set(id, value, "value " + color);

}


function pnl(id, value) {

    metric(

        id,

        money(value),

        !finite(value)

            ? ""

            : Number(value) > 0

                ? "green"

                : Number(value) < 0

                    ? "red"

                    : ""

    );

}


// ======================================
// CREATE CE AND PE MONITOR
// ======================================

for (const side of ["ce", "pe"]) {

    const card = document.createElement("div");

    card.className = "card";

    card.innerHTML = `

        <h2>
            BUY ${side.toUpperCase()}

            <span id="${side}_count">
                -- / 4
            </span>
        </h2>

        <progress
            id="${side}_bar"
            max="100"
            value="0">
        </progress>

        <p class="muted" id="${side}_summary">
            Waiting for data
        </p>

        <div class="table-wrapper">

            <table>

                <thead>

                    <tr>
                        <th>Condition</th>
                        <th>Actual</th>
                        <th>Reference</th>
                        <th>Status</th>
                    </tr>

                </thead>

                <tbody id="${side}_checks"></tbody>

            </table>

        </div>

    `;

    $("monitors").append(card);

}


// ======================================
// TABLE HELPER
// ======================================

function row(
    table,
    values,
    colorIndex=-1,
    color=""
) {

    const tr = document.createElement("tr");

    values.forEach((value, index) => {

        const td = document.createElement("td");

        td.textContent = value ?? "--";

        if (index === colorIndex) {

            td.className = color;

        }

        tr.append(td);

    });

    table.append(tr);

}


function emptyRow(table, message, columns) {

    const tr = document.createElement("tr");

    const td = document.createElement("td");

    td.colSpan = columns;

    td.textContent = message;

    tr.append(td);

    table.append(tr);

}


// ======================================
// UPDATE ENTRY CONDITIONS
// ======================================

function updateSide(side, data, live) {

    const table = $(side + "_checks");

    table.replaceChildren();

    if (

        !data

        || !Array.isArray(data.checks)

        || !data.total

    ) {

        set(
            side + "_count",
            "-- / 4"
        );

        set(
            side + "_summary",
            "No verified signal data",
            "muted"
        );

        $(side + "_bar").value = 0;

        emptyRow(
            table,
            "Waiting for indicator data",
            4
        );

        return;

    }


    const pct = Math.max(

        0,

        Math.min(

            100,

            Math.round(
                100 * data.matched / data.total
            )

        )

    );


    set(

        side + "_count",

        data.matched + " / " + data.total

    );


    set(

        side + "_summary",

        data.matched + " matched | "

        + data.not_matched + " not matched | "

        + pct + "%"

        + (live ? "" : " | Not live"),

        "muted"

    );


    $(side + "_bar").value = pct;

    $(side + "_bar").style.accentColor =

        live ? "#22c55e" : "#94a3b8";


    data.checks.forEach(c => row(

        table,

        [

            c.label,

            number(c.actual),

            number(c.reference),

            c.matched

                ? "MATCHED"

                : "NOT MATCHED"

        ],

        3,

        c.matched ? "green" : "red"

    ));

}


// ======================================
// LIVE STRATEGY MONITOR
// ======================================

function updateMonitor(m, d) {

    m = m || {};

    const ready = m.ready === true;

    const live = (

        ready

        && m.feed_fresh === true

        && d.market_status === "MARKET OPEN"

        && d.websocket_connected === true

        && d.engine_running === true

        && d.engine_thread_alive === true

    );


    const windowOpen = (

        m.entry_window === true

        && d.market_status === "MARKET OPEN"

    );


    updateSide(
        "ce",
        ready ? m.ce : null,
        live
    );

    updateSide(
        "pe",
        ready ? m.pe : null,
        live
    );


    set("signal_candle", m.candle_end);


    set(

        "signal_feed",

        m.feed_fresh === true

            ? "FRESH"

            : m.feed_fresh === false

                ? "STALE / DISCONNECTED"

                : "UNKNOWN",

        m.feed_fresh === true

            ? "green"

            : "yellow"

    );


    set(

        "signal_window",

        windowOpen

            ? "OPEN"

            : m.entry_window === undefined

                ? "UNKNOWN"

                : "CLOSED",

        windowOpen

            ? "green"

            : "yellow"

    );


    const last = m.last_evaluated;


    set(

        "last_evaluated",

        last

            ? last.candle_end + " | " +

                (

                    last.buy_ce

                        ? "BUY CE"

                        : last.buy_pe

                            ? "BUY PE"

                            : "NO ENTRY SIGNAL"

                )

            : "Not evaluated yet"

    );


    for (const key of [

        "close",

        "ema9",

        "ema13",

        "ema50",

        "supertrend",

        "r1",

        "s1"

    ]) {

        set(

            "ind_" + key,

            number(
                ready ? m.indicators?.[key] : null
            )

        );

    }


    const signal = m.signal || "NO ENTRY SIGNAL";


    if (!ready) {

        set(

            "entry_signal",

            "WAITING FOR DATA",

            "yellow"

        );

        set(

            "signal_reason",

            m.message || "Waiting for verified Angel One data",

            "muted"

        );

        return;

    }


    if (!live) {

        set(

            "entry_signal",

            "LAST CANDLE: " + signal,

            "yellow"

        );

        set(

            "signal_reason",

            "Market feed or engine is not active.",

            "muted"

        );

        return;

    }


    set(

        "entry_signal",

        signal,

        signal === "BUY CE"

            ? "green"

            : signal === "BUY PE"

                ? "red"

                : "yellow"

    );


    const reason =

        !windowOpen

            ? "Entry window closed"

        : d.position

            ? "Paper position already open"

        : finite(d.trades_today)

            && finite(d.max_trades)

            && Number(d.trades_today) >= Number(d.max_trades)

            ? "Maximum daily trades reached"

        : signal === "NO ENTRY SIGNAL"

            ? "Waiting for all 4 conditions to match"

            : "All conditions matched. Existing execution checks still apply.";


    set(
        "signal_reason",
        reason,
        "muted"
    );

}


// ======================================
// UPDATE POSITION AND TRADES
// ======================================

function updatePositions(d) {

    const body = $("position_body");

    body.replaceChildren();

    const p = d.position;


    set(

        "position_status",

        p ? "OPEN PAPER POSITION" : "No Open Position",

        p ? "green" : "muted"

    );


    if (p) {

        row(

            body,

            [

                p.symbol,

                p.side,

                p.strike,

                p.quantity,

                p.entry_time,

                money(p.entry_price),

                money(d.live_premium),

                money(d.running_pnl)

            ],

            7,

            !finite(d.running_pnl)

                ? ""

                : Number(d.running_pnl) >= 0

                    ? "green"

                    : "red"

        );

    }


    const history = $("trades_body");

    history.replaceChildren();


    const trades = Array.isArray(d.closed_trades)

        ? d.closed_trades

        : [];


    if (!trades.length) {

        emptyRow(
            history,
            "No closed trades yet",
            9
        );

    }


    [...trades].reverse().forEach(t => row(

        history,

        [

            t.date,

            t.side,

            t.strike,

            t.entry_time,

            t.exit_time,

            money(t.entry_price),

            money(t.exit_price),

            money(t.net_pnl),

            t.exit_reason

        ],

        7,

        !finite(t.net_pnl)

            ? ""

            : Number(t.net_pnl) >= 0

                ? "green"

                : "red"

    ));

}


// ======================================
// AUTO REFRESH DASHBOARD
// ======================================

async function refreshDashboard() {

    try {

        const response = await fetch(

            "/api/status",

            {

                cache: "no-store",

                credentials: "same-origin",

                signal: AbortSignal.timeout(10000)

            }

        );


        if (!response.ok) {

            throw new Error(
                "Dashboard unavailable"
            );

        }


        const d = await response.json();


        const running = (

            d.engine_running === true

            && d.engine_thread_alive === true

        );


        set(

            "market",

            d.market_status,

            d.market_status === "MARKET OPEN"

                ? "green"

                : "yellow"

        );


        set(

            "websocket",

            d.websocket_connected

                ? "CONNECTED"

                : "DISCONNECTED",

            d.websocket_connected

                ? "green"

                : "red"

        );


        set(

            "engine",

            running ? "RUNNING" : "STOPPED",

            running ? "green" : "red"

        );


        set(

            "source",

            d.signal_source === "ANGEL_ONE"

                ? "ANGEL ONE API + WEBSOCKET"

                : d.signal_source || "INITIALIZING",

            "blue"

        );


        set("current_time", d.current_time);

        set("last_tick", d.last_tick);


        // ==================================
        // HISTORICAL DATA - NO LOCAL WARMUP
        // ==================================

        const count = Number(
            d.completed_candles || 0
        );

        const required = Number(
            d.required_candles || 0
        );


        const sourceReady = (

            d.signal_source === "ANGEL_ONE"

            && required > 0

            && count >= required

        );


        set(

            "history",

            sourceReady

                ? "READY (" + count + " historical candles)"

                : required > 0

                    ? "LOADING (" + count + " / " + required + ")"

                    : "INITIALIZING",

            sourceReady

                ? "green"

                : "yellow"

        );


        set(
            "message",
            d.engine_message
        );


        // SIGNAL MONITOR

        updateMonitor(
            d.entry_monitor,
            d
        );


        // CAPITAL AND P&L

        metric(
            "capital",
            money(d.initial_capital)
        );

        metric(
            "cash",
            money(d.available_cash)
        );

        metric(
            "equity",
            money(d.equity)
        );

        pnl(
            "total_pnl",
            d.total_pnl
        );

        pnl(
            "daily_pnl",
            d.daily_pnl
        );

        pnl(
            "running_pnl",
            d.running_pnl
        );

        metric(
            "total_trades",
            d.total_trades
        );

        metric(
            "wins",
            d.winning_trades,
            "green"
        );

        metric(
            "losses",
            d.losing_trades,
            "red"
        );

        metric(

            "win_rate",

            finite(d.win_rate)

                ? Number(d.win_rate).toFixed(2) + "%"

                : "--"

        );

        metric(

            "today_trades",

            (d.trades_today ?? "--")

            + "/"

            + (d.max_trades ?? "--")

        );

        metric(

            "locked_profit",

            d.locked_profit == null

                ? "Not Active"

                : money(d.locked_profit),

            "blue"

        );


        updatePositions(d);


        set(

            "last_updated",

            "Dashboard update: " +

            (d.last_update ?? "--"),

            "muted"

        );

    }

    catch (error) {

        for (const id of [

            "market",

            "websocket",

            "engine",

            "source",

            "history"

        ]) {

            set(
                id,
                "UNKNOWN",
                "yellow"
            );

        }


        set(

            "message",

            "Dashboard connection unavailable",

            "red"

        );


        updateMonitor({

            ready: false,

            message: "No live signal data available"

        }, {});


        set(

            "last_updated",

            "Connection lost — account and trade figures may be stale",

            "yellow"

        );

    }

    finally {

        setTimeout(
            refreshDashboard,
            3000
        );

    }

}


// ======================================
// START DASHBOARD
// ======================================

refreshDashboard();

</script>

</body>

</html>

"""


# ==========================================
# 10. DASHBOARD ROUTE
# ==========================================

@app.route("/")
def dashboard():

    if not authorized():

        return unauthorized()

    return HTML


# ==========================================
# 11. SERVER CONFIGURATION
# ==========================================

if __name__ == "__main__":

    start_engine_once()

    app.run(

        host="0.0.0.0",

        port=int(
            os.getenv("PORT", "8000")
        ),

        debug=False,

        use_reloader=False

    )