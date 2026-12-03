import hashlib
import hmac
import json
import os
import sqlite3
import time
from urllib.parse import parse_qsl

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise RuntimeError("Set BOT_TOKEN in .env")

DB = "rubup.db"
app = FastAPI(title="Rubup Style API")
app.mount("/static", StaticFiles(directory="static"), name="static")

REWARDS = [
    {"name": "Обычная рамка", "kind": "frame"},
    {"name": "Сияющая рамка", "kind": "frame"},
    {"name": "Звёздный значок", "kind": "badge"},
    {"name": "Неоновый значок", "kind": "badge"},
]

def connect():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with connect() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT NOT NULL DEFAULT 'Игрок',
                coins INTEGER NOT NULL DEFAULT 100,
                spins INTEGER NOT NULL DEFAULT 0,
                cases INTEGER NOT NULL DEFAULT 0,
                last_daily INTEGER NOT NULL DEFAULT 0,
                last_spin INTEGER NOT NULL DEFAULT 0,
                last_case INTEGER NOT NULL DEFAULT 0
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS inventory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                item_name TEXT NOT NULL,
                item_kind TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )
        """)

init_db()

def verify_init_data(init_data: str):
    if not init_data:
        raise HTTPException(401, "Telegram authentication required")
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = pairs.pop("hash")
        auth_date = int(pairs.get("auth_date", "0"))
        if time.time() - auth_date > 86400:
            raise ValueError("Expired initData")
        data_check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calculated = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated, received_hash):
            raise ValueError("Invalid signature")
        user = json.loads(pairs["user"])
        return int(user["id"]), user.get("username") or user.get("first_name") or "Игрок"
    except Exception:
        raise HTTPException(401, "Invalid or expired Telegram session")

def current_user(x_telegram_init_data: str = Header(default="")):
    user_id, username = verify_init_data(x_telegram_init_data)
    with connect() as con:
        con.execute(
            "INSERT OR IGNORE INTO users(user_id, username) VALUES(?, ?)",
            (user_id, username)
        )
        con.execute("UPDATE users SET username=? WHERE user_id=?", (username, user_id))
        row = con.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
    return row

@app.get("/")
def index():
    return FileResponse("static/index.html")

@app.get("/api/state")
def state(user=__import__("fastapi").Depends(current_user)):
    with connect() as con:
        items = con.execute(
            "SELECT item_name, item_kind FROM inventory WHERE user_id=? ORDER BY id DESC LIMIT 20",
            (user["user_id"],)
        ).fetchall()
        leaders = con.execute(
            "SELECT username, coins FROM users ORDER BY coins DESC LIMIT 10"
        ).fetchall()
    return {
        "username": user["username"],
        "coins": user["coins"],
        "spins": user["spins"],
        "cases": user["cases"],
        "inventory": [dict(x) for x in items],
        "leaders": [dict(x) for x in leaders],
        "daily_ready": int(time.time()) - user["last_daily"] >= 86400,
        "spin_ready": int(time.time()) - user["last_spin"] >= 86400,
        "case_ready": int(time.time()) - user["last_case"] >= 86400,
    }

@app.post("/api/daily")
def daily(user=__import__("fastapi").Depends(current_user)):
    now = int(time.time())
    with connect() as con:
        row = con.execute("SELECT last_daily FROM users WHERE user_id=?", (user["user_id"],)).fetchone()
        if now - row["last_daily"] < 86400:
            raise HTTPException(429, "Ежедневный бонус уже получен")
        con.execute(
            "UPDATE users SET coins=coins+100, last_daily=? WHERE user_id=?",
            (now, user["user_id"])
        )
    return {"ok": True, "message": "+100 монет"}

@app.post("/api/spin")
def spin(user=__import__("fastapi").Depends(current_user)):
    now = int(time.time())
    with connect() as con:
        row = con.execute("SELECT last_spin FROM users WHERE user_id=?", (user["user_id"],)).fetchone()
        if now - row["last_spin"] < 86400:
            raise HTTPException(429, "Бесплатная рулетка уже использована сегодня")
        reward = REWARDS[int.from_bytes(os.urandom(2), "big") % len(REWARDS)]
        con.execute(
            "UPDATE users SET spins=spins+1, last_spin=? WHERE user_id=?",
            (now, user["user_id"])
        )
        con.execute(
            "INSERT INTO inventory(user_id,item_name,item_kind,created_at) VALUES(?,?,?,?)",
            (user["user_id"], reward["name"], reward["kind"], now)
        )
    return {"ok": True, "reward": reward["name"]}

@app.post("/api/case")
def open_case(user=__import__("fastapi").Depends(current_user)):
    now = int(time.time())
    with connect() as con:
        row = con.execute("SELECT last_case FROM users WHERE user_id=?", (user["user_id"],)).fetchone()
        if now - row["last_case"] < 86400:
            raise HTTPException(429, "Бесплатный кейс уже открыт сегодня")
        reward = REWARDS[int.from_bytes(os.urandom(2), "big") % len(REWARDS)]
        con.execute(
            "UPDATE users SET cases=cases+1, last_case=? WHERE user_id=?",
            (now, user["user_id"])
        )
        con.execute(
            "INSERT INTO inventory(user_id,item_name,item_kind,created_at) VALUES(?,?,?,?)",
            (user["user_id"], reward["name"], reward["kind"], now)
        )
    return {"ok": True, "reward": reward["name"]}
CASE_PRICES = {
    "обычный": 100,
    "редкий": 300,
    "эпический": 700
}

@app.post("/api/buy-case/{case_type}")
def buy_case(case_type: str, user=__import__("fastapi").Depends(current_user)):
    if case_type not in CASE_PRICES:
        raise HTTPException(400, "Неизвестный кейс")

    price = CASE_PRICES[case_type]
    now = int(time.time())
    reward = REWARDS[int.from_bytes(os.urandom(2), "big") % len(REWARDS)]

    with connect() as con:
        result = con.execute(
            "UPDATE users SET coins=coins-?, cases=cases+1 WHERE user_id=? AND coins>=?",
            (price, user["user_id"], price)
        )

        if result.rowcount == 0:
            raise HTTPException(400, "Недостаточно монет")

        con.execute(
            "INSERT INTO inventory(user_id,item_name,item_kind,created_at) VALUES(?,?,?,?)",
            (user["user_id"], reward["name"], reward["kind"], now)
        )

    return {"ok": True, "reward": reward["name"]}
