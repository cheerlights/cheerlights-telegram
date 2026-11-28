#!/usr/bin/env python
"""Offline simulation of cheerlights_telegram_bot.py and the src/ helper modules.

SAFE BY DESIGN: copies the bot into a scratch workspace with its own test
config (SQLite DB, fake token, webhook/ThingSpeak pointed at a local stub
HTTP server). The live config.json, SQL Server, Telegram and the real
CheerLights webhook are never used.

Run:  python3 tests/test_bot_simulation.py [workspace_dir]     (from the project root, without -I)
"""
import asyncio
import base64
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

PROJECT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
WS = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="cltg_sim_")
os.makedirs(WS, exist_ok=True)

WH_USER, WH_PASS = "testuser", "testpass"
BOT_FILE = "cheerlights_telegram_bot.py"

# ---------------------------------------------------------------- stub server
STUB = {}

def reset_stub():
    STUB.update(webhook_status=200, webhook_delay=0, api_status=200, api_delay=0,
                api_body={"field1": "cyan"}, posts=[])

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _reply(self, status, body=b"{}"):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        STUB["posts"].append((json.loads(self.rfile.read(length)), self.headers.get("Authorization")))
        time.sleep(STUB["webhook_delay"])
        try:
            self._reply(STUB["webhook_status"])
        except OSError:
            pass  # client timed out and hung up

    def do_GET(self):
        time.sleep(STUB["api_delay"])
        try:
            self._reply(STUB["api_status"], json.dumps(STUB["api_body"]).encode())
        except OSError:
            pass

server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_address[1]}"

# ------------------------------------------------------------------ workspace
ENV_NAMES = ("TELEGRAM_BOT_TOKEN", "CHEERLIGHTS_WEBHOOK_USER", "CHEERLIGHTS_WEBHOOK_PASSWORD", "DB_PASSWORD")
POLL_CALLS = []   # run_polling calls: importing the bot must never start it

class Skip(Exception):
    pass

def make_env(logging_enabled=True, db_path=None, mutate=None, env=None, data_dir=False):
    """Fresh workspace + freshly imported bot module. Returns (bot, db_path).

    mutate: function applied to the config dict before it is written.
    data_dir: put config.json in <workspace>/data/ only (like a dev tree), not next to the bot (like the container).
    env: environment variables to set while the bot module is imported (secret vars are cleared otherwise).
    """
    reset_stub()
    del POLL_CALLS[:]
    shutil.rmtree(WS, ignore_errors=True)
    os.makedirs(WS)
    shutil.copytree(os.path.join(PROJECT, "src"), os.path.join(WS, "src"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(os.path.join(PROJECT, BOT_FILE), WS)

    real_db = os.path.join(WS, "test.db")
    config = {
        "logging_enabled": logging_enabled, "msg_wait_time": 30,
        "telegram": {"token": "fake-token"},
        "cl_wh": BASE + "/webhook", "wh_user": WH_USER, "wh_password": WH_PASS,
        "database": {"rdbms_type": "sqlite",
                     "credentials": {"username": "", "password": "", "host": "",
                                     "db": db_path or "test.db"}},
    }
    if mutate:
        mutate(config)
    files_dir = os.path.join(WS, "data") if data_dir else WS
    os.makedirs(files_dir, exist_ok=True)
    with open(os.path.join(files_dir, "config.json"), "w") as f:
        json.dump(config, f)

    import sqlalchemy as db
    engine = db.create_engine("sqlite:///" + real_db)
    meta = db.MetaData()
    db.Table('cheerlights_logs', meta,   # same columns as src/db_create.py
             db.Column('application', db.String(50)), db.Column('username', db.String(500)),
             db.Column('userid', db.String(500)), db.Column('message', db.String(500)),
             db.Column('color', db.String(500)),
             db.Column('dt_stamp', db.DateTime, server_default=db.func.now()))
    meta.create_all(engine)

    from telegram.ext import Application
    Application.run_polling = lambda self, *a, **k: POLL_CALLS.append(self)   # safety net: never poll Telegram

    asyncio.set_event_loop(asyncio.new_event_loop())   # asyncio.run() in earlier tests clears it
    os.chdir(WS)
    if WS not in sys.path:
        sys.path.insert(0, WS)
    # src.* modules are cached in sys.modules from an earlier load (they point at the previous workspace): reload them
    for name in [n for n in sys.modules if n == "src" or n.startswith("src.")]:
        del sys.modules[name]

    saved_env = {name: os.environ.pop(name, None) for name in ENV_NAMES}
    os.environ.update(env or {})
    try:
        spec = importlib.util.spec_from_file_location("bot_under_test", os.path.join(WS, BOT_FILE))
        bot = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bot)
    finally:
        for name in ENV_NAMES:
            os.environ.pop(name, None)
            if saved_env[name] is not None:
                os.environ[name] = saved_env[name]

    bot.CHEERLIGHTS_API_URL = BASE + "/api"
    bot.HTTP_TIMEOUT = 1
    return bot, real_db

def log_rows(db_path):
    import sqlalchemy as db
    with db.create_engine("sqlite:///" + db_path).connect() as c:
        return c.execute(db.text("SELECT application, username, userid, message, color FROM cheerlights_logs")).fetchall()

class FakeUser:
    def __init__(self, uid=111, first="Test", last="User"):
        self.id, self.first_name, self.last_name = uid, first, last

class FakeQuery:
    """Stands in for telegram.CallbackQuery."""
    def __init__(self, data, user=None):
        self.data = data
        self.from_user = user or FakeUser()
        self.edits = []          # (text, reply_markup)
        self.answered = 0
    async def answer(self):
        self.answered += 1
    async def edit_message_text(self, text, reply_markup=None):
        self.edits.append((text, reply_markup))

def update_for(query):
    return SimpleNamespace(callback_query=query)

async def press(bot, data, user=None):
    query = FakeQuery(data, user)
    await bot.handle_callback_query(update_for(query), None)
    return query

def expect_basic_auth(header):
    assert header == "Basic " + base64.b64encode(f"{WH_USER}:{WH_PASS}".encode()).decode(), header

SENT = "Setting CheerLights to color: "

# ---------------------------------------------------------------------- tests
def test_palette_layout_is_generated_from_color_pick():
    bot, _ = make_env()
    markup = bot.color_keyboard()
    rows = [[b.callback_data for b in row] for row in markup.inline_keyboard]
    assert [len(r) for r in rows] == [3, 3, 3, 2]
    assert [c for r in rows for c in r] == list(bot.COLOR_PICK)
    assert [b.text for b in markup.inline_keyboard[0]] == ["Red", "Green", "Blue"]

def test_start_shows_main_menu_for_both_commands():
    bot, _ = make_env()
    sent = []
    async def reply_text(text, reply_markup=None):
        sent.append((text, reply_markup))
    update = SimpleNamespace(message=SimpleNamespace(reply_text=reply_text))
    asyncio.run(bot.start(update, None))
    text, markup = sent[0]
    assert "Welcome to the CheerLights Bot" in text
    assert [r[0].callback_data for r in markup.inline_keyboard] == ["get_color", "set_color"]

def test_set_color_success_then_rate_limited():
    bot, db_path = make_env()
    assert bot.set_color("cyan", "Test_User", "111") == SENT + "cyan"
    assert len(STUB["posts"]) == 1
    payload, auth = STUB["posts"][0]
    assert payload == {"source": "telegram", "colours": ["cyan"], "username": "Test_User"}
    expect_basic_auth(auth)
    rows = log_rows(db_path)
    assert [tuple(r) for r in rows] == [("telegram", "Test_User", "111", "Command: Set Color to cyan", "cyan")]
    msg = bot.set_color("red", "Test_User", "111")
    assert msg.startswith("Slow down there sport!") and "30 seconds" in msg
    assert len(STUB["posts"]) == 1 and len(log_rows(db_path)) == 1

def test_rate_limit_expires_and_prunes_stale_entries():
    bot, _ = make_env()
    assert bot.set_color("red", "t", "111") == SENT + "red"
    bot.rate_limiter["222"] = time.time() - 100             # long expired
    bot.rate_limiter["111"] -= 31                           # msg_wait_time is 30 -> expired
    assert bot.set_color("red", "t", "111") == SENT + "red"
    assert len(STUB["posts"]) == 2
    assert "222" not in bot.rate_limiter and "111" in bot.rate_limiter

def test_rate_limit_is_per_user_id_not_per_name():
    bot, _ = make_env()
    assert bot.set_color("red", "Same_Name", "111") == SENT + "red"
    assert bot.set_color("red", "Same_Name", "222") == SENT + "red"      # same display name, different person
    assert bot.set_color("red", "Same_Name", "111").startswith("Slow down")
    assert len(STUB["posts"]) == 2

def test_logging_disabled_writes_no_rows():
    bot, db_path = make_env(logging_enabled=False)          # DB is up, logging is off
    assert bot.set_color("red", "t", "111") == SENT + "red"
    assert asyncio.run(press(bot, "get_color")).edits[0][0] == "The current CheerLights color is: cyan"
    assert log_rows(db_path) == []

async def ticks_while(coro):
    """Count 50 ms event-loop ticks that happen while coro runs. A blocked loop yields ~0."""
    task = asyncio.ensure_future(coro)
    ticks = 0
    while not task.done():
        await asyncio.sleep(0.05)
        ticks += 1
    await task
    return ticks

def test_slow_webhook_does_not_block_event_loop():
    bot, _ = make_env()
    STUB["webhook_delay"] = 0.8          # slower than the loop tick, faster than HTTP_TIMEOUT (1 s)
    async def run():
        holder = {}
        async def go():
            holder["q"] = await press(bot, "cyan")
        ticks = await ticks_while(go())
        assert holder["q"].edits[0][0] == SENT + "cyan"
        assert ticks >= 8, f"event loop was blocked (only {ticks} ticks in ~0.8 s)"
    asyncio.run(run())

def test_slow_api_does_not_block_event_loop():
    bot, _ = make_env()
    STUB["api_delay"] = 0.8
    async def run():
        holder = {}
        async def go():
            holder["q"] = await press(bot, "get_color")
        ticks = await ticks_while(go())
        assert holder["q"].edits[0][0] == "The current CheerLights color is: cyan"
        assert ticks >= 8, f"event loop was blocked (only {ticks} ticks in ~0.8 s)"
    asyncio.run(run())

def test_the_loop_check_can_fail():
    """Guards the two tests above: a blocking call on the loop must make ticks_while report few ticks."""
    async def run():
        async def blocking():
            time.sleep(0.5)
        assert await ticks_while(blocking()) <= 1
    asyncio.run(run())

def test_different_users_are_handled_in_parallel():
    bot, _ = make_env()
    bot.HTTP_TIMEOUT = 5
    STUB["webhook_delay"] = 1.0          # in parallel ~1 s; one after the other would be >= 2 s
    async def run():
        start = time.time()
        q1, q2 = await asyncio.gather(press(bot, "red", FakeUser(111)), press(bot, "blue", FakeUser(222)))
        elapsed = time.time() - start
        assert q1.edits[0][0] == SENT + "red" and q2.edits[0][0] == SENT + "blue"
        assert elapsed < 1.8, f"requests were serialized ({elapsed:.2f}s for two 1.0 s calls)"
    asyncio.run(run())

def test_concurrent_taps_from_one_user_send_only_once():
    bot, _ = make_env()
    STUB["webhook_delay"] = 0.4          # keep the first send in flight while the second tap arrives
    async def run():
        q1, q2 = await asyncio.gather(press(bot, "red"), press(bot, "blue"))
        texts = sorted([q1.edits[0][0], q2.edits[0][0]])
        assert sum(t.startswith(SENT) for t in texts) == 1 and sum(t.startswith("Slow down") for t in texts) == 1, texts
        assert len(STUB["posts"]) == 1
    asyncio.run(run())

def test_callback_routing():
    bot, db_path = make_env()
    async def run():
        q = await press(bot, "set_color")
        assert q.answered == 1 and q.edits[0][0] == "Choose a color to set:" and q.edits[0][1] is not None
        q = await press(bot, "oldlace")
        assert q.edits[0][0] == SENT + "oldlace" and STUB["posts"][0][0]["colours"] == ["oldlace"]
        q = await press(bot, "not-a-color")           # unknown data is ignored (and never reaches the webhook)
        assert q.answered == 1 and q.edits == [] and len(STUB["posts"]) == 1
    asyncio.run(run())

def test_user_info_names():
    bot, _ = make_env()
    assert bot.user_info(FakeUser(5, "Ann", "Lee")) == ("Ann_Lee", "5")
    assert bot.user_info(FakeUser(6, "Ann", None)) == ("Ann", "6")
    assert bot.user_info(FakeUser(7, None, None)) == ("Anonymous", "7")
    assert bot.user_info(FakeUser(8, "", "  ")) == ("Anonymous", "8")

def test_webhook_failure_reports_error_and_allows_retry():
    bot, db_path = make_env()
    STUB["webhook_status"] = 500
    msg = bot.set_color("red", "t", "111")
    assert msg.startswith("Sorry, the color could not be sent")
    STUB["webhook_status"] = 200
    assert bot.set_color("red", "t", "111") == SENT + "red"       # immediate retry must not be rate limited
    msgs = [r[3] for r in log_rows(db_path)]
    assert msgs == ["Command: Set Color to red | webhook failed", "Command: Set Color to red"]

def test_webhook_timeout():
    bot, _ = make_env()
    STUB["webhook_delay"] = 3
    start = time.time()
    assert bot.set_color("red", "t", "111").startswith("Sorry, the color could not be sent")
    assert time.time() - start < 2.5

def test_webhook_unreachable():
    bot, _ = make_env()
    bot.config["cl_wh"] = "http://127.0.0.1:1/webhook"          # nothing listens on port 1
    assert bot.set_color("red", "t", "111").startswith("Sorry, the color could not be sent")
    assert bot.rate_limiter == {}

def test_get_color_success_logs_name_and_user_id():
    bot, db_path = make_env()
    async def run():
        q = await press(bot, "get_color")
        assert q.edits[0][0] == "The current CheerLights color is: cyan"
    asyncio.run(run())
    assert [tuple(r) for r in log_rows(db_path)] == [
        ("telegram", "Test_User", "111", "Command: Get Current Color", "cyan")]

def test_get_color_api_failure_and_bad_body():
    bot, db_path = make_env()
    async def run():
        STUB["api_status"] = 500
        assert (await press(bot, "get_color")).edits[0][0].startswith("Sorry, the current color could not")
        STUB["api_status"] = 200
        STUB["api_body"] = {"other": 1}                           # no field1
        assert (await press(bot, "get_color")).edits[0][0].startswith("Sorry, the current color could not")
    asyncio.run(run())
    assert log_rows(db_path) == []

def test_db_down_with_logging_enabled_exits():
    try:
        make_env(logging_enabled=True, db_path="/nonexistent_dir_xyz/x.db")
    except SystemExit as e:
        assert "database is unavailable" in str(e)
    else:
        raise AssertionError("expected SystemExit")

def test_db_down_with_logging_disabled_still_works():
    bot, _ = make_env(logging_enabled=False, db_path="/nonexistent_dir_xyz/x.db")
    assert bot.cheerlights_log is None and bot.db_engine is None
    bot.log_event("m", "a", "1", "red")          # no-op, must not raise
    assert bot.set_color("red", "t", "111") == SENT + "red"

def test_log_insert_failure_is_swallowed():
    bot, _ = make_env()
    original = bot.dbf.insert_sql        # src.db_functions is shared via sys.modules: restore it
    bot.dbf.insert_sql = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db gone"))
    try:
        assert bot.set_color("red", "t", "111") == SENT + "red"
        assert asyncio.run(press(bot, "get_color")).edits[0][0].startswith("The current CheerLights color")
    finally:
        bot.dbf.insert_sql = original

def test_db_conn_escapes_password_and_rejects_unknown_type():
    bot, _ = make_env()
    from sqlalchemy.engine import make_url
    pw = "p@ss:w/rd#1"
    cfg = {"database": {"rdbms_type": "mssql",
                        "credentials": {"username": "u", "password": pw, "host": "h", "db": "d"}}}
    engine = bot.dbc.db_connection(cfg)
    assert engine.url.drivername == "mssql+pymssql" and engine.url.password == pw
    assert make_url(engine.url.render_as_string(hide_password=False)).password == pw
    cfg["database"]["rdbms_type"] = "oracle"
    try:
        bot.dbc.db_connection(cfg)
    except ValueError as e:
        assert "oracle" in str(e)
    else:
        raise AssertionError("expected ValueError")

def test_find_data_file_prefers_root_then_data_then_names_the_root():
    bot, _ = make_env()                                    # file next to the bot, like the container
    s = bot.settings
    root_cfg, data_cfg = os.path.join(WS, "config.json"), os.path.join(WS, "data", "config.json")
    assert s.find_data_file("config.json") == root_cfg
    os.makedirs(os.path.join(WS, "data"), exist_ok=True)
    shutil.copy(root_cfg, data_cfg)
    assert s.find_data_file("config.json") == root_cfg     # both exist: root wins
    os.remove(root_cfg)
    assert s.find_data_file("config.json") == data_cfg     # only data/ exists
    os.remove(data_cfg)
    assert s.find_data_file("config.json") == root_cfg     # neither: error messages name the usual place

def test_bot_works_with_config_only_in_data_dir():
    bot, _ = make_env(data_dir=True)
    assert not os.path.exists(os.path.join(WS, "config.json"))
    assert bot.set_color("red", "t", "111") == SENT + "red"

def test_missing_config_exits_with_a_clear_message():
    make_env(data_dir=True)
    os.remove(os.path.join(WS, "data", "config.json"))
    spec = importlib.util.spec_from_file_location("bot_missing_cfg", os.path.join(WS, BOT_FILE))
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except SystemExit as e:
        assert "Could not read the configuration file" in str(e) and "config.json" in str(e)
    else:
        raise AssertionError("expected SystemExit")

def test_config_example_is_complete_and_valid():
    path = os.path.join(PROJECT, "config.example.json")
    if not os.path.exists(path):
        raise Skip("config.example.json is created in Phase 6")
    bot, _ = make_env()
    with open(path) as f:
        example = json.load(f)
    bot.settings.validate(example)
    assert set(example) == {"logging_enabled", "msg_wait_time", "telegram", "cl_wh", "wh_user", "wh_password", "database"}
    assert set(example["telegram"]) == {"token"}
    assert set(example["database"]["credentials"]) == {"username", "password", "host", "db"}

def test_thingspeak_url_is_https_and_field1():
    with open(os.path.join(PROJECT, BOT_FILE)) as f:
        source = f.read()
    assert "CHEERLIGHTS_API_URL = 'https://api.thingspeak.com/channels/1417/field/1/last.json'" in source

def test_importing_the_bot_does_not_start_it():
    make_env()
    assert POLL_CALLS == []

def test_main_registers_handlers_and_polls():
    bot, _ = make_env()
    bot.main()
    assert len(POLL_CALLS) == 1
    handlers = [type(h).__name__ for group in POLL_CALLS[0].handlers.values() for h in group]
    assert handlers == ["CommandHandler", "CommandHandler", "CallbackQueryHandler"]
    commands = [sorted(h.commands) for group in POLL_CALLS[0].handlers.values() for h in group if hasattr(h, "commands")]
    assert commands == [["start"], ["cheerlights"]]

def test_httpx_does_not_log_request_urls():
    import logging
    make_env()
    assert logging.getLogger("httpx").level >= logging.WARNING   # request URLs contain the bot token

def test_settings_lists_every_problem():
    bot, _ = make_env()
    bad = {"logging_enabled": "yes", "msg_wait_time": -1,
           "telegram": {"token": "  "}, "cl_wh": "", "wh_user": "u",
           "database": {"rdbms_type": "oracle"}}
    try:
        bot.settings.validate(bad)
    except bot.settings.ConfigError as e:
        msg = str(e)
        for expected in ("logging_enabled", "msg_wait_time", "telegram.token", "TELEGRAM_BOT_TOKEN",
                         "cl_wh", "wh_password", "CHEERLIGHTS_WEBHOOK_PASSWORD"):
            assert expected in msg, f"{expected!r} not reported in: {msg}"
    else:
        raise AssertionError("expected ConfigError")

def test_settings_database_rules():
    bot, _ = make_env()
    s = bot.settings
    base = {"logging_enabled": True, "msg_wait_time": 30, "telegram": {"token": "t"},
            "cl_wh": "http://x", "wh_user": "u", "wh_password": "p"}
    s.validate({**base, "database": {"rdbms_type": "sqlite", "credentials": {"db": "x.db"}}})   # sqlite needs a path only
    try:
        s.validate({**base, "database": {"rdbms_type": "mssql", "credentials": {"username": "u", "host": "h", "db": "d"}}})
    except s.ConfigError as e:
        assert "database.credentials.password" in str(e) and "DB_PASSWORD" in str(e)
    else:
        raise AssertionError("expected ConfigError")
    s.validate({**base, "logging_enabled": False})                                              # no database section needed
    try:                                                                                        # unknown type is reported
        s.validate({**base, "database": {"rdbms_type": "oracle"}})
    except s.ConfigError as e:
        assert "database.rdbms_type" in str(e)
    else:
        raise AssertionError("expected ConfigError")

def test_settings_environment_overrides_file():
    bot, _ = make_env()
    saved = {n: os.environ.pop(n, None) for n in ENV_NAMES}
    os.environ.update({"TELEGRAM_BOT_TOKEN": "env-token", "DB_PASSWORD": "env-db-pass",
                       "CHEERLIGHTS_WEBHOOK_USER": "env-user", "CHEERLIGHTS_WEBHOOK_PASSWORD": "env-pass"})
    try:
        cfg = bot.settings.load_config(os.path.join(WS, "config.json"))
        os.environ["TELEGRAM_BOT_TOKEN"] = ""                  # an empty variable does not override
        cfg2 = bot.settings.load_config(os.path.join(WS, "config.json"))
    finally:
        for n in ENV_NAMES:
            os.environ.pop(n, None)
            if saved[n] is not None:
                os.environ[n] = saved[n]
    assert cfg["telegram"]["token"] == "env-token" and cfg["database"]["credentials"]["password"] == "env-db-pass"
    assert cfg["wh_user"] == "env-user" and cfg["wh_password"] == "env-pass"
    assert cfg2["telegram"]["token"] == "fake-token"

def test_bot_exits_on_invalid_config():
    try:
        make_env(mutate=lambda c: c["telegram"].update(token=""))
    except SystemExit as e:
        assert "Invalid configuration" in str(e) and "telegram.token" in str(e)
    else:
        raise AssertionError("expected SystemExit")

def test_bot_token_can_come_from_environment():
    bot, _ = make_env(mutate=lambda c: c["telegram"].update(token=""), env={"TELEGRAM_BOT_TOKEN": "env-token"})
    assert bot.config["telegram"]["token"] == "env-token"

def test_bot_does_not_connect_to_db_when_logging_disabled():
    bot, _ = make_env(logging_enabled=False)          # DB exists, but must not be opened
    assert bot.db_engine is None and bot.cheerlights_log is None

def test_db_functions_helpers():
    bot, db_path = make_env()
    dbf, engine, table = bot.dbf, bot.db_engine, bot.cheerlights_log
    dbf.insert_sql(engine, table.insert(), [{"application": "t", "username": "u", "userid": "1", "message": "m", "color": "red"}])
    assert [tuple(r) for r in log_rows(db_path)] == [("t", "u", "1", "m", "red")]     # committed
    dbf.exec_sql(engine, "UPDATE cheerlights_logs SET color = 'blue'")                # raw strings are accepted
    assert [r[0] for r in dbf.select_sql(engine, "SELECT color FROM cheerlights_logs")] == ["blue"]
    # a failure part-way through rolls the whole call back: row 1 is valid, row 2 violates NOT NULL
    import sqlalchemy as db
    strict = db.Table("strict", db.MetaData(), db.Column("a", db.String, nullable=False))
    strict.create(engine)
    try:
        dbf.insert_sql(engine, strict.insert(), [{"a": "ok"}, {"a": None}])
    except db.exc.IntegrityError:
        pass
    else:
        raise AssertionError("expected IntegrityError")
    assert dbf.select_sql(engine, "SELECT * FROM strict") == []

def test_db_create_table_definition():
    make_env()
    import sqlalchemy as db
    from src import db_create
    table = db_create.define_tables(db.MetaData())
    assert table.name == "cheerlights_logs"
    assert [c.name for c in table.columns] == ["application", "username", "userid", "message", "color", "dt_stamp"]

def test_create_db_is_idempotent_on_sqlite():
    bot, _ = make_env()
    import types
    import sqlalchemy as db
    from src import db_create

    stubbed = False
    try:
        import sqlalchemy_utils  # noqa: F401
    except ImportError:
        # Not installed here: stand in for the two functions (SQLite only) so OUR logic is still exercised.
        stub = types.ModuleType("sqlalchemy_utils")
        stub.database_exists = lambda url: os.path.exists(url.database)
        stub.create_database = lambda url: open(url.database, "a").close()
        sys.modules["sqlalchemy_utils"] = stub
        stubbed = True
        print("  (test_create_db: using a stand-in for sqlalchemy_utils)")

    try:
        cfg = {"database": {"rdbms_type": "sqlite", "credentials": {"db": "created.db"}}}
        db_create.create_db(cfg)
        db_create.create_db(cfg)       # second run must not fail
        engine = bot.dbc.db_connection(cfg)
        assert db.inspect(engine).has_table("cheerlights_logs")

        try:                           # invalid config is reported before anything is created
            db_create.create_db({"database": {"rdbms_type": "mssql", "credentials": {"db": "d"}}})
        except bot.settings.ConfigError as e:
            assert "database.credentials.username" in str(e)
        else:
            raise AssertionError("expected ConfigError")
    finally:
        if stubbed:
            del sys.modules["sqlalchemy_utils"]

# --------------------------------------------------------------------- runner
if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    failed = 0
    skipped = 0
    for name, fn in tests:
        try:
            fn()
            print("PASS", name)
        except Skip as why:
            skipped += 1
            print("SKIP", name, f"({why})")
        except Exception:
            failed += 1
            print("FAIL", name)
            traceback.print_exc()
    print(f"\n{len(tests) - failed - skipped}/{len(tests)} passed, {skipped} skipped, {failed} failed")
    sys.exit(1 if failed else 0)
