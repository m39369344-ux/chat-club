import os, sqlite3, hashlib, secrets
from aiohttp import web

DB = "chat.db"

def init_db():
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT UNIQUE, password TEXT, is_paid INTEGER DEFAULT 0, token TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, room TEXT, username TEXT, text TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)")
    conn.commit()
    conn.close()

def hash_pw(pw):
    return hashlib.sha256(pw.encode()).hexdigest()

clients = {}

async def index(request):
    return web.FileResponse("./index.html")

async def auth(request):
    data = await request.json()
    action = data.get("action")
    user = data.get("username", "").strip()
    pw = data.get("password", "").strip()
    if not user or not pw:
        return web.json_response({"error": "Заполните логин и пароль"}, status=400)
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    token = secrets.token_hex(16)
    if action == "register":
        try:
            c.execute("INSERT INTO users (username, password, token) VALUES (?, ?, ?)", (user, hash_pw(pw), token))
            conn.commit()
            is_paid = 0
        except sqlite3.IntegrityError:
            conn.close()
            return web.json_response({"error": "Логин уже занят"}, status=400)
    else:
        c.execute("SELECT is_paid FROM users WHERE username=? AND password=?", (user, hash_pw(pw)))
        row = c.fetchone()
        if not row:
            conn.close()
            return web.json_response({"error": "Неверный логин или пароль"}, status=400)
        is_paid = next(iter(row))
        c.execute("UPDATE users SET token=? WHERE username=?", (token, user))
        conn.commit()
    conn.close()
    return web.json_response({"token": token, "username": user, "is_paid": bool(is_paid)})

async def pay(request):
    data = await request.json()
    token = data.get("token")
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute("UPDATE users SET is_paid=1 WHERE token=?", (token,))
    conn.commit()
    c.execute("SELECT username FROM users WHERE token=?", (token,))
    row = c.fetchone()
    conn.close()
    if not row:
        return web.json_response({"error": "Ошибка доступа"}, status=401)
    return web.json_response({"status": "ok", "is_paid": True})

async def ws_handler(request):
    room = request.match_info.get("room", "общий")
    token = request.query.get("token")
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute("SELECT username, is_paid FROM users WHERE token=?", (token,))
    row = c.fetchone()
    if not row:
        conn.close()
        return web.Response(status=403, text="Доступ запрещен")
    it = iter(row)
    username = next(it)
    is_paid = next(it)
    if not is_paid:
        conn.close()
        return web.Response(status=403, text="Доступ не оплачен")
    c.execute("SELECT username, text, strftime('%H:%M', created_at) FROM messages WHERE room=? ORDER BY id DESC LIMIT 50", (room,))
    history = []
    for r in reversed(c.fetchall()):
        rit = iter(r)
        history.append({"username": next(rit), "text": next(rit), "time": next(rit)})
    conn.close()

    ws = web.WebSocketResponse()
    await ws.prepare(request)
    clients.setdefault(room, set()).add(ws)
    await ws.send_json({"type": "history", "messages": history})

    try:
        async for msg in ws:
            if msg.type == web.WSMsgType.TEXT:
                text = msg.data.strip()
                if text:
                    conn = sqlite3.connect(DB)
                    c = conn.cursor()
                    c.execute("INSERT INTO messages (room, username, text) VALUES (?, ?, ?)", (room, username, text))
                    conn.commit()
                    conn.close()
                    payload = {"type": "msg", "username": username, "text": text, "time": "сейчас"}
                    for client in list(clients.get(room, set())):
                        try:
                            await client.send_json(payload)
                        except:
                            clients.get(room, set()).discard(client)
    finally:
        clients.get(room, set()).discard(ws)
    return ws

init_db()
app = web.Application()
app.router.add_get("/", index)
app.router.add_post("/api/auth", auth)
app.router.add_post("/api/pay", pay)
app.router.add_get("/ws/{room}", ws_handler)

web.run_app(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
