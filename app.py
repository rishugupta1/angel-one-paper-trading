import os
import hmac
import threading
import atexit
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
        "DASHBOARD_PASSWORD environment variable is required"
    )


# ==========================================
# 02. LOGGING CONFIGURATION
# ==========================================

logger = logging.getLogger("paper_engine")


# ==========================================
# 03. PAPER TRADING ENGINE
# ==========================================

engine = PaperEngine()

engine_thread = None

engine_lock = threading.Lock()


# ==========================================
# 04. ENGINE EXECUTION AND ERROR LOGGING
# ==========================================

def run_engine():

    logger.warning(
        "ENGINE THREAD ENTERED"
    )

    try:

        engine.run_forever()

        logger.warning(
            "ENGINE run_forever() RETURNED"
        )

    except Exception:

        logger.exception(
            "ENGINE CRASH DETECTED"
        )

    finally:

        logger.warning(
            "ENGINE THREAD EXITED"
        )


# ==========================================
# 05. ENGINE STARTUP
# ==========================================

# def start_engine_once():

#     global engine_thread

#     with engine_lock:

#         if (
#             engine_thread is not None
#             and engine_thread.is_alive()
#         ):

#             return

#         engine_thread = threading.Thread(
#             target=run_engine,
#             daemon=True,
#             name="paper-trading-engine"
#         )

#         engine_thread.start()

#         logger.warning(
#             "Paper Trading Engine Started"
#         )


# atexit.register(engine.stop)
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

        logger.warning(

            "Paper Trading Engine Started | PID: %s",

            os.getpid()

        )

# ==========================================
# 06. DASHBOARD SECURITY
# ==========================================

def authorized():

    auth = request.authorization

    if not auth:
        return False

    username_ok = hmac.compare_digest(
        (auth.username or "").encode(),
        DASHBOARD_USERNAME.encode()
    )

    password_ok = hmac.compare_digest(
        (auth.password or "").encode(),
        DASHBOARD_PASSWORD.encode()
    )

    return username_ok and password_ok


def unauthorized():

    return Response(
        "Authentication Required",
        401,
        {
            "WWW-Authenticate":
                'Basic realm="Paper Trading"'
        }
    )


@app.after_request
def security_headers(response):

    response.headers["Cache-Control"] = "no-store"

    response.headers["X-Content-Type-Options"] = "nosniff"

    response.headers["X-Frame-Options"] = "DENY"

    return response


# ==========================================
# 07. HEALTH CHECK - RENDER KEEP ALIVE
# ==========================================

# @app.route("/health", methods=["GET", "HEAD"])
# def health():

#     thread_alive = (
#         engine_thread is not None
#         and engine_thread.is_alive()
#     )

#     return jsonify({

#         "status": "ok",

#         "service": "angel-one-paper-trading",

#         "mode": "paper",

#         "engine_thread_alive": thread_alive

#     }), 200
@app.route("/health", methods=["GET", "HEAD"])
def health():

    thread_alive = (

        engine_thread is not None

        and engine_thread.is_alive()

    )

    return jsonify({

        "status": "ok",

        "service": "angel-one-paper-trading",

        "mode": "paper",

        "engine_thread_alive": thread_alive,

        "worker_pid": os.getpid()

    }), 200

# ==========================================
# 08. LIVE DATA API
# ==========================================

@app.route("/api/status")
def api_status():

    if not authorized():

        return unauthorized()

    try:

        return jsonify(
            engine.get_dashboard()
        )

    except Exception:

        logger.exception(
            "DASHBOARD API ERROR"
        )

        return jsonify({

            "error": "Dashboard data unavailable"

        }), 503


# ==========================================
# 09. LIVE DASHBOARD HTML
# ==========================================

HTML = """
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
            background: #0b1120;
            color: #e2e8f0;
            font-family: Arial, sans-serif;
            margin: 0;
            padding: 24px;
        }

        .container {
            max-width: 1400px;
            margin: auto;
        }

        h1 {
            color: white;
            margin-bottom: 8px;
        }

        h2 {
            font-size: 19px;
        }

        .muted {
            color: #94a3b8;
            font-size: 14px;
        }

        .grid {
            display: grid;
            grid-template-columns:
                repeat(auto-fit, minmax(190px, 1fr));
            gap: 15px;
            margin: 20px 0;
        }

        .card {
            background: #151e30;
            border: 1px solid #263449;
            border-radius: 12px;
            padding: 20px;
        }

        .label {
            color: #94a3b8;
            font-size: 13px;
            margin-bottom: 10px;
        }

        .value {
            font-size: 24px;
            font-weight: bold;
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

        .section {
            background: #151e30;
            border: 1px solid #263449;
            padding: 20px;
            margin-top: 20px;
            border-radius: 12px;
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
            padding: 13px;
            text-align: left;
            border-bottom: 1px solid #263449;
            font-size: 13px;
        }

        th {
            color: #94a3b8;
        }

        .status {
            line-height: 1.9;
        }

    </style>

</head>

<body>

<div class="container">

    <h1>Angel One Paper Trading</h1>

    <div class="muted">
        NIFTY Option Buying | 5 Minute | PAPER MODE
    </div>

    <div class="section status">

        <div>
            Market Status:
            <strong id="market">Waiting...</strong>
        </div>

        <div>
            WebSocket:
            <strong id="websocket">Waiting...</strong>
        </div>

        <div>
            Trading Engine:
            <strong id="engine">Waiting...</strong>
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
            Warmup Candles:
            <span id="candles">0</span>
        </div>

        <div>
            Status:
            <span id="message" class="yellow">
                Initializing...
            </span>
        </div>

    </div>


    <!-- ======================================
         CAPITAL AND PERFORMANCE CARDS
    ======================================= -->

    <div class="grid">

        <div class="card">
            <div class="label">Initial Capital</div>
            <div class="value" id="capital">--</div>
        </div>

        <div class="card">
            <div class="label">Available Cash</div>
            <div class="value" id="cash">--</div>
        </div>

        <div class="card">
            <div class="label">Virtual Equity</div>
            <div class="value" id="equity">--</div>
        </div>

        <div class="card">
            <div class="label">Total Net P&L</div>
            <div class="value" id="total_pnl">--</div>
        </div>

        <div class="card">
            <div class="label">Today's Closed P&L</div>
            <div class="value" id="daily_pnl">--</div>
        </div>

        <div class="card">
            <div class="label">Live Running P&L</div>
            <div class="value" id="running_pnl">--</div>
        </div>

        <div class="card">
            <div class="label">Total Closed Trades</div>
            <div class="value" id="total_trades">0</div>
        </div>

        <div class="card">
            <div class="label">Winning Trades</div>
            <div class="value green" id="wins">0</div>
        </div>

        <div class="card">
            <div class="label">Losing Trades</div>
            <div class="value red" id="losses">0</div>
        </div>

        <div class="card">
            <div class="label">Win Rate</div>
            <div class="value" id="win_rate">0%</div>
        </div>

        <div class="card">
            <div class="label">Today's Trades</div>
            <div class="value" id="today_trades">--</div>
        </div>

        <div class="card">
            <div class="label">Profit Locked</div>
            <div class="value blue" id="locked_profit">--</div>
        </div>

    </div>


    <!-- ======================================
         OPEN PAPER POSITION
    ======================================= -->

    <div class="section">

        <h2>Open Paper Position</h2>

        <p id="position_status" class="blue">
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
                        <th>Running P&L</th>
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
                        <th>Net P&L</th>
                        <th>Exit Reason</th>
                    </tr>

                </thead>

                <tbody id="trades_body"></tbody>

            </table>

        </div>

    </div>

    <p class="muted" id="last_updated">
        Waiting for dashboard data...
    </p>

</div>


<script>

    // ======================================
    // CURRENCY FORMATTER
    // ======================================

    function money(value) {

        if (
            value === null ||
            value === undefined ||
            !Number.isFinite(Number(value))
        ) {
            return "--";
        }

        return Number(value).toLocaleString(
            "en-IN",
            {
                style: "currency",
                currency: "INR"
            }
        );
    }


    // ======================================
    // UPDATE TEXT
    // ======================================

    function setText(id, value) {

        document.getElementById(id).textContent =
            value ?? "--";

    }


    // ======================================
    // UPDATE PROFIT AND LOSS
    // ======================================

    function setPnl(id, value) {

        const element = document.getElementById(id);

        element.textContent = money(value);

        element.classList.remove("green", "red");

        if (value > 0) {
            element.classList.add("green");
        }

        if (value < 0) {
            element.classList.add("red");
        }

    }


    // ======================================
    // TABLE ROW CREATOR
    // ======================================

    function addRow(table, values, pnlIndex = -1) {

        const row = document.createElement("tr");

        values.forEach((value, index) => {

            const cell = document.createElement("td");

            cell.textContent = value ?? "--";

            if (index === pnlIndex) {

                const number = Number(
                    String(value).replace(/[^0-9.-]/g, "")
                );

                if (number > 0) {
                    cell.className = "green";
                }

                if (number < 0) {
                    cell.className = "red";
                }

            }

            row.appendChild(cell);

        });

        table.appendChild(row);

    }


    // ======================================
    // UPDATE OPEN POSITION
    // ======================================

    function updatePosition(data) {

        const table = document.getElementById(
            "position_body"
        );

        table.replaceChildren();

        const p = data.position;

        if (!p) {

            setText(
                "position_status",
                "No Open Position"
            );

            return;

        }

        setText(
            "position_status",
            "OPEN PAPER POSITION"
        );

        addRow(table, [

            p.symbol,
            p.side,
            p.strike,
            p.quantity,
            p.entry_time,
            money(p.entry_price),
            money(data.live_premium),
            money(data.running_pnl)

        ], 7);

    }


    // ======================================
    // UPDATE TRADE HISTORY
    // ======================================

    function updateTrades(trades) {

        const table = document.getElementById(
            "trades_body"
        );

        table.replaceChildren();

        if (!trades || trades.length === 0) {

            const row = document.createElement("tr");

            const cell = document.createElement("td");

            cell.colSpan = 9;

            cell.textContent = "No closed trades yet";

            row.appendChild(cell);

            table.appendChild(row);

            return;

        }

        [...trades].reverse().forEach(t => {

            addRow(table, [

                t.date,
                t.side,
                t.strike,
                t.entry_time,
                t.exit_time,
                money(t.entry_price),
                money(t.exit_price),
                money(t.net_pnl),
                t.exit_reason

            ], 7);

        });

    }


    // ======================================
    // LIVE DASHBOARD REFRESH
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

                throw new Error("Dashboard unavailable");

            }

            const d = await response.json();


            // ==============================
            // MARKET STATUS
            // ==============================

            setText("market", d.market_status);

            setText("current_time", d.current_time);

            setText("last_tick", d.last_tick);


            // ==============================
            // WEBSOCKET STATUS
            // ==============================

            const socket = document.getElementById(
                "websocket"
            );

            socket.textContent = d.websocket_connected
                ? "CONNECTED"
                : "DISCONNECTED";

            socket.className = d.websocket_connected
                ? "green"
                : "red";


            // ==============================
            // ENGINE STATUS
            // ==============================

            const engine = document.getElementById(
                "engine"
            );

            engine.textContent = d.engine_running
                ? "RUNNING"
                : "STOPPED";

            engine.className = d.engine_running
                ? "green"
                : "yellow";


            // ==============================
            // WARMUP CANDLES
            // ==============================

            setText(
                "candles",
                `${d.completed_candles ?? 0} / ` +
                `${d.required_candles ?? "--"}`
            );

            setText("message", d.engine_message);


            // ==============================
            // CAPITAL MANAGEMENT
            // ==============================

            setText("capital", money(d.initial_capital));

            setText("cash", money(d.available_cash));

            setText("equity", money(d.equity));


            // ==============================
            // PROFIT AND LOSS
            // ==============================

            setPnl("total_pnl", d.total_pnl);

            setPnl("daily_pnl", d.daily_pnl);

            setPnl("running_pnl", d.running_pnl);


            // ==============================
            // TRADE PERFORMANCE
            // ==============================

            setText("total_trades", d.total_trades);

            setText("wins", d.winning_trades);

            setText("losses", d.losing_trades);

            setText(
                "win_rate",
                Number(d.win_rate ?? 0).toFixed(2) + "%"
            );

            setText(
                "today_trades",
                `${d.trades_today}/${d.max_trades}`
            );


            // ==============================
            // PROFIT LOCKING
            // ==============================

            setText(
                "locked_profit",
                d.locked_profit == null
                    ? "Not Active"
                    : money(d.locked_profit)
            );


            // ==============================
            // POSITION AND HISTORY
            // ==============================

            updatePosition(d);

            updateTrades(d.closed_trades);


            // ==============================
            // LAST UPDATE TIME
            // ==============================

            setText(
                "last_updated",
                "Dashboard update: " +
                (d.last_update ?? "--")
            );

        } catch (error) {

            setText(
                "message",
                "Dashboard unavailable. Previous values may be stale."
            );

        } finally {

            setTimeout(refreshDashboard, 5000);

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
# 11. START PAPER ENGINE
# ==========================================
# ==========================================
# START ENGINE INSIDE ACTIVE WEB WORKER
# ==========================================

@app.before_request
def start_worker_engine():
    start_engine_once()


# ==========================================
# SERVER CONFIGURATION
# ==========================================

if __name__ == "__main__":

    start_engine_once()

    port = int(
        os.getenv("PORT", "8000")
    )

    app.run(

        host="0.0.0.0",

        port=port,

        debug=False,

        use_reloader=False

    )