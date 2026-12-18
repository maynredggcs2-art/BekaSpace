import hashlib
import hmac
import html
import json
import logging
import time
from functools import wraps
from pathlib import Path
from urllib.parse import parse_qsl

from aiogram import Bot
from aiogram.types import BufferedInputFile
from aiohttp import web

import db
from config import BOT_TOKEN, OWNER_ID

log = logging.getLogger("bekaspace.api")

MAX_BODY = 55 * 1024 * 1024  # 50 MB fayl + ustama
INDEX_FILE = Path(__file__).parent / "index.html"
INIT_DATA_MAX_AGE = 24 * 3600  # soniya


# =====================================================================
#  Telegram initData tekshiruvi
# =====================================================================

def verify_init_data(init_data: str) -> dict | None:
    """Telegram Web App imzosini tekshiradi. To‘g‘ri bo‘lsa foydalanuvchi ma’lumotini qaytaradi."""
    if not init_data:
        return None
    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        return None

    data_check = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    calculated = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated, received_hash):
        return None

    try:
        auth_date = int(parsed.get("auth_date", "0"))
    except ValueError:
        return None
    if time.time() - auth_date > INIT_DATA_MAX_AGE:
        return None

    try:
        return json.loads(parsed.get("user", "{}"))
    except json.JSONDecodeError:
        return None


async def is_admin(user_id: int) -> bool:
    return user_id == OWNER_ID or await db.is_db_admin(user_id)


def json_error(message: str, status: int = 400) -> web.Response:
    return web.json_response({"error": message}, status=status)


def admin_only(fn):
    @wraps(fn)
    async def wrapper(request: web.Request):
        if not await is_admin(request["user_id"]):
            return json_error("Ruxsat yo‘q", 403)
        return await fn(request)
    return wrapper


# =====================================================================
#  Middleware
# =====================================================================

@web.middleware
async def cors_mw(request: web.Request, handler):
    if request.method == "OPTIONS":
        resp = web.Response(status=204)
    else:
        try:
            resp = await handler(request)
        except web.HTTPException as ex:
            resp = ex
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Init-Data"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


@web.middleware
async def error_mw(request: web.Request, handler):
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except Exception:
        log.exception("API xatosi: %s %s", request.method, request.path)
        return json_error("Serverda xatolik yuz berdi", 500)


@web.middleware
async def auth_mw(request: web.Request, handler):
    if not request.path.startswith("/api/") or request.method == "OPTIONS":
        return await handler(request)
    user = verify_init_data(request.headers.get("X-Init-Data", ""))
    if not user or "id" not in user:
        return json_error("Mini appni Telegram ichidan oching", 401)
    request["user_id"] = int(user["id"])
    request["user_name"] = user.get("first_name", "")
    request["username"] = user.get("username")
    return await handler(request)


# =====================================================================
#  Yordamchi: modni foydalanuvchiga yuborish
# =====================================================================

async def deliver_mod(bot: Bot, chat_id: int, mod: dict):
    await bot.send_document(
        chat_id,
        mod["file_id"],
        caption=f"📦 <b>{html.escape(mod['title'])}</b>\n🎮 {html.escape(mod['game'])}\n\n✅ Fayl yuklandi.",
    )
    if mod.get("video_id"):
        await bot.send_video(chat_id, mod["video_id"], caption="🎬 O‘rnatish videosi")


# =====================================================================
#  Foydalanuvchi endpointlari
# =====================================================================

async def index(request: web.Request):
    return web.FileResponse(INDEX_FILE)


async def me(request: web.Request):
    uid = request["user_id"]
    return web.json_response({"is_admin": await is_admin(uid), "first_name": request["user_name"]})


async def list_mods(request: web.Request):
    mods = await db.get_mods()
    # file_id bu yerda yuborilmaydi: fayl faqat sotib olgandan keyin botdan yuboriladi
    return web.json_response([
        {k: m[k] for k in ("id", "title", "game", "description", "price")} for m in mods
    ])


async def profile(request: web.Request):
    uid = request["user_id"]
    info = await db.get_user(uid)
    counts = await db.user_counts(uid)
    return web.json_response({
        "user_id": uid,
        "first_name": request["user_name"],
        "username": request.get("username"),
        "joined_at": info["joined_at"] if info else None,
        "is_admin": await is_admin(uid),
        **counts,
    })


async def purchases(request: web.Request):
    rows = await db.user_purchases(request["user_id"])
    return web.json_response(rows)


async def download(request: web.Request):
    uid = request["user_id"]
    body = await request.json()
    mod_id = int(body.get("mod_id", 0))
    mod = await db.get_mod(mod_id)
    if not mod:
        return json_error("Mod topilmadi", 404)
    if mod["price"] != 0:
        return json_error("Bu mod pullik. Avval sotib oling.", 400)

    if not await db.has_purchase(uid, mod_id, ("free",)):
        await db.create_purchase(uid, mod_id, "free")
    try:
        await deliver_mod(request.app["bot"], uid, mod)
    except Exception:
        log.exception("Tekin modni yuborishda xato: mod=%s user=%s", mod_id, uid)
        return json_error("Faylni yuborib bo‘lmadi. Botga /start yozing.", 502)
    return web.json_response({"message": "✅ Fayl botga yuborildi"})


async def buy(request: web.Request):
    uid = request["user_id"]
    body = await request.json()
    mod_id = int(body.get("mod_id", 0))
    mod = await db.get_mod(mod_id)
    if not mod:
        return json_error("Mod topilmadi", 404)

    if await db.has_purchase(uid, mod_id, ("approved",)):
        try:
            await deliver_mod(request.app["bot"], uid, mod)
        except Exception:
            log.exception("Sotib olingan modni qayta yuborishda xato")
        return web.json_response({"status": "approved"})

    if await db.has_purchase(uid, mod_id, ("pending",)):
        return web.json_response({"status": "pending"})

    card = await db.get_active_card()
    if not card:
        return json_error("To‘lov kartasi hali sozlanmagan", 409)
    # Chek botga yuboriladi (bot ichidagi 🎮 Modlar → Sotib olish orqali)
    return web.json_response({
        "status": "card",
        "card": {"number": card["number"], "holder": card["holder"]},
    })


# =====================================================================
#  Admin endpointlari
# =====================================================================

@admin_only
async def admin_stats(request: web.Request):
    return web.json_response(await db.stats())


@admin_only
async def admin_pending(request: web.Request):
    rows = await db.list_pending()
    return web.json_response([
        {
            "id": r["id"],
            "title": r["title"],
            "price": r["price"],
            "user_name": r["first_name"] or str(r["user_id"]),
        }
        for r in rows
    ])


@admin_only
async def admin_decide(request: web.Request):
    body = await request.json()
    try:
        purchase_id = int(body["purchase_id"])
    except (KeyError, ValueError):
        return json_error("purchase_id noto‘g‘ri", 400)
    action = body.get("action")
    if action not in ("ok", "no"):
        return json_error("action noto‘g‘ri", 400)

    purchase = await db.get_purchase(purchase_id)
    if not purchase:
        return json_error("Chek topilmadi", 404)

    new_status = "approved" if action == "ok" else "rejected"
    # Atomik: faqat 'pending' chek o‘zgaradi — ikki marta tasdiqlanmaydi
    if not await db.decide_purchase(purchase_id, new_status, request["user_id"]):
        return json_error("Bu chek allaqachon ko‘rib chiqilgan", 409)

    bot: Bot = request.app["bot"]
    mod = await db.get_mod(purchase["mod_id"], include_inactive=True)
    try:
        if new_status == "approved":
            if mod:
                await deliver_mod(bot, purchase["user_id"], mod)
            await bot.send_message(
                purchase["user_id"],
                f"✅ To‘lovingiz tasdiqlandi! <b>{html.escape(mod['title']) if mod else ''}</b> yuborildi.",
            )
        else:
            await bot.send_message(
                purchase["user_id"],
                "❌ Afsuski, to‘lov cheki rad etildi. Savollaringiz bo‘lsa admin bilan bog‘laning.",
            )
    except Exception:
        log.exception("Foydalanuvchiga xabar yuborilmadi: chek=%s", purchase_id)
        return web.json_response({"message": "Qaror saqlandi, lekin foydalanuvchiga yuborib bo‘lmadi"})

    verdict = "✅ Tasdiqlandi" if new_status == "approved" else "❌ Rad etildi"
    log.info("Chek #%s: %s (admin: %s)", purchase_id, new_status, request["user_id"])
    return web.json_response({"message": verdict})


@admin_only
async def admin_upload(request: web.Request):
    """Faylni (document yoki video) admin chatiga yuklab, Telegram file_id ni qaytaradi."""
    kind = "document"
    data = None
    filename = "file"
    reader = await request.multipart()
    async for part in reader:
        if part.name == "kind":
            kind = (await part.text()).strip()
        elif part.name == "file":
            filename = part.filename or "file"
            data = await part.read(decode=False)

    if not data:
        return json_error("Fayl yuborilmadi", 400)

    bot: Bot = request.app["bot"]
    upload = BufferedInputFile(data, filename=filename)
    if kind == "video":
        msg = await bot.send_video(OWNER_ID, upload)
        file_id = msg.video.file_id
    else:
        msg = await bot.send_document(OWNER_ID, upload)
        file_id = msg.document.file_id

    # file_id xabar o‘chirilgandan keyin ham ishlaydi; chatni toza tutamiz
    try:
        await bot.delete_message(OWNER_ID, msg.message_id)
    except Exception:
        pass
    return web.json_response({"file_id": file_id})


@admin_only
async def admin_create_mod(request: web.Request):
    body = await request.json()
    title = str(body.get("title", "")).strip()[:120]
    game = str(body.get("game", "")).strip()[:120]
    description = str(body.get("description", "")).strip()[:1500]
    file_id = str(body.get("file_id", "")).strip()
    video_id = body.get("video_id") or None
    try:
        price = int(body.get("price") or 0)
    except (TypeError, ValueError):
        return json_error("Narx noto‘g‘ri", 400)

    if not (title and game and description and file_id):
        return json_error("Nomi, o‘yin, tavsif va fayl majburiy", 400)
    if price < 0:
        return json_error("Narx manfiy bo‘lishi mumkin emas", 400)

    mod_id = await db.add_mod(title, game, description, price, file_id, video_id)
    log.info("Yangi mod (API): #%s %s", mod_id, title)
    return web.json_response({"id": mod_id})


# =====================================================================
#  Server ishga tushirish
# =====================================================================

async def start_api(bot: Bot, host: str = "0.0.0.0", port: int | None = None) -> web.AppRunner:
    import os

    port = port or int(os.getenv("PORT", "8080"))
    app = web.Application(
        middlewares=[cors_mw, error_mw, auth_mw],
        client_max_size=MAX_BODY,
    )
    app["bot"] = bot

    app.router.add_get("/", index)
    app.router.add_get("/api/me", me)
    app.router.add_get("/api/mods", list_mods)
    app.router.add_get("/api/purchases", purchases)
    app.router.add_get("/api/profile", profile)
    app.router.add_post("/api/download", download)
    app.router.add_post("/api/buy", buy)
    app.router.add_get("/api/admin/stats", admin_stats)
    app.router.add_get("/api/admin/pending", admin_pending)
    app.router.add_post("/api/admin/decide", admin_decide)
    app.router.add_post("/api/admin/upload", admin_upload)
    app.router.add_post("/api/admin/mods", admin_create_mod)

    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    log.info("API ishga tushdi: http://%s:%s", host, port)
    return runner
