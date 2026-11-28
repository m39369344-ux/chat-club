import os
import hashlib
import secrets
import asyncpg
from aiohttp import web

DATABASE_URL = os.environ.get("DATABASE_URL")
clients = {}

def hash_pw(pw):
    return hashlib.sha256(pw.encode()).hexdigest()

async def init_db(app):
    app["db"] = await asyncpg.create_pool(DATABASE_URL)
    async with app["db"].acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id SERIAL PRIMARY KEY,
                username TEXT UNIQUE,
                password TEXT,
                is_paid INTEGER DEFAULT 0,
                token TEXT
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id SERIAL PRIMARY KEY,
                room TEXT,
                username TEXT,
                text TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

async def close_db(app):
    await app["db"].close()

async def index(request):
    return web.FileResponse("./index.html")

async def auth(request):
    data = await request.json()
    action = data.get("action")
    user = data.get("username", "").strip()
    pw = data.get("password", "").strip()
    if not user or not pw:
        return web.json_response({"error": "Заполните логин и пароль"}, status=400)

    pool = request.app["db"]
    token = secrets.token_hex(16)

    if action == "register":
        try:
            await pool.execute(
                "INSERT INTO users (username, password, token) VALUES ($1, $2, $3)",
                user, hash_pw(pw), token
            )
            is_paid = 0
        except asyncpg.UniqueViolationError:
            return web.json_response({"error": "Логин уже занят"}, status=400)
    else:
        row = await pool.fetchrow(
            "SELECT is_paid FROM users WHERE username=$1 AND password=$2",
            user, hash_pw(pw)
        )
        if not row:
            return web.json_response({"error": "Неверный логин или пароль"}, status=401)
        is_paid = row["is_paid"]
        await pool.execute("UPDATE users SET token=$1 WHERE username=$2", token, user)

    return web.json_response({"token": token, "username": user, "is_paid": bool(is_paid)})

async def pay(request):
    data = await request.json()
    token = data.get("token")
    pool = request.app["db"]
    row = await pool.fetchrow(
        "UPDATE users SET is_paid=1 WHERE token=$1 RETURNING username",
        token
    )
    if not row:
        return web.json_response({"error": "Ошибка доступа"}, status=401)
    return web.json_response({"status": "ok", "is_paid": True})

async def ws_handler(request):
    room = request.match_info.get("room", "общий")
    token = request.query.get("token")
    pool = request.app["db"]

    row = await pool.fetchrow("SELECT username, is_paid FROM users WHERE token=$1", token)
    if not row:
        return web.Response(status=403, text="Доступ запрещен")
    username = row["username"]
    is_paid = row["is_paid"]
    if not is_paid:
        return web.Response(status=403, text="Доступ не оплачен")

    rows = await pool.fetch(
        "SELECT username, text, to_char(created_at + interval '3 hours', 'HH24:MI') AS t "
        "FROM messages WHERE room=$1 ORDER BY id DESC LIMIT 50",
        room
    )
    history = [{"username": r["username"], "text": r["text"], "time": r["t"]} for r in reversed(rows)]

    ws = web.WebSocketResponse()
    await ws.prepare(request)
    clients.setdefault(room, set()).add(ws)
    await ws.send_json({"type": "history", "messages": history})

    try:
        async for msg in ws:
            if msg.type == web.WSMsgType.TEXT:
                data = msg.json()
                text = data.get("text", "").strip()
                if text:
                    await pool.execute(
                        "INSERT INTO messages (room, username, text) VALUES ($1, $2, $3)",
                        room, username, text
                    )
                    payload = {"type": "msg", "username": username, "text": text, "time": "сейчас"}
                    for client in list(clients.get(room, set())):
                        try:
                            await client.send_json(payload)
                        except Exception:
                            clients.get(room, set()).discard(client)
    finally:
        clients.get(room, set()).discard(ws)
    return ws

app = web.Application()
app.on_startup.append(init_db)
app.on_cleanup.append(close_db)
app.router.add_get("/", index)
app.router.add_post("/api/auth", auth)
app.router.add_post("/api/pay", pay)
app.router.add_get("/ws/{room}", ws_handler)

web.run_app(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
