import asyncio
import html
import logging
import sys
from typing import Any

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    ErrorEvent,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    TelegramObject,
    User,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

import db
from config import BOT_TOKEN, LOG_FILE, OWNER_ID
from api import start_api

# ---------- Logging (xatolar faylga yoziladi) ----------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger("bekaspace")

router = Router(name="bekaspace")

STATUS_TEXT = {
    "free": "🆓 Yuklab olingan",
    "pending": "⏳ Tekshirilmoqda",
    "approved": "✅ Tasdiqlangan",
    "rejected": "❌ Rad etilgan",
}


# =====================================================================
#  Yordamchi funksiyalar
# =====================================================================

def e(value) -> str:
    """HTML xavfsizligi uchun matnni escape qiladi."""
    return html.escape(str(value if value is not None else ""))


def money(amount: int) -> str:
    return f"{amount:,}".replace(",", " ") + " so‘m"


def price_text(price: int) -> str:
    return "🆓 Bepul" if price == 0 else money(price)


async def is_admin(user_id: int) -> bool:
    return user_id == OWNER_ID or await db.is_db_admin(user_id)


async def admin_ids() -> list[int]:
    ids = set(await db.list_admin_ids())
    ids.add(OWNER_ID)
    return sorted(ids)


async def admin_only(cb: CallbackQuery) -> bool:
    if await is_admin(cb.from_user.id):
        return True
    await cb.answer("⛔ Sizda admin huquqi yo‘q.", show_alert=True)
    return False


async def safe_edit(message: Message, text: str, markup=None):
    try:
        await message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as ex:
        if "message is not modified" not in str(ex):
            await message.answer(text, reply_markup=markup)


def mod_card(mod: dict) -> str:
    return (
        f"🎮 <b>{e(mod['title'])}</b>\n"
        f"🕹 O‘yin: {e(mod['game'])}\n"
        f"💰 Narxi: {price_text(mod['price'])}\n\n"
        f"📝 {e(mod['description'])}"
    )


async def deliver_mod(bot: Bot, chat_id: int, mod: dict):
    """Mod faylini va o‘rnatish videosini Telegram file_id orqali yuboradi."""
    await bot.send_document(
        chat_id,
        mod["file_id"],
        caption=f"📦 <b>{e(mod['title'])}</b>\n🎮 {e(mod['game'])}\n\n✅ Fayl yuklandi.",
    )
    if mod.get("video_id"):
        await bot.send_video(chat_id, mod["video_id"], caption="🎬 O‘rnatish videosi")


# =====================================================================
#  Klaviaturalar
# =====================================================================

def main_menu_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="🎮 Modlar"), KeyboardButton(text="📜 Xaridlarim")]],
        resize_keyboard=True,
    )


def mods_menu_kb():
    b = InlineKeyboardBuilder()
    b.button(text="💎 Pullik modlar", callback_data="mods:paid")
    b.button(text="🆓 Tekin modlar", callback_data="mods:free")
    b.button(text="🔙 Orqaga", callback_data="mods:home")
    b.adjust(1)
    return b.as_markup()


def admin_menu_kb():
    b = InlineKeyboardBuilder()
    items = [
        ("💎 Pullik modlar", "adm:paid"),
        ("🆓 Tekin modlar", "adm:free"),
        ("➕ Mod qo‘shish", "adm:addmod"),
        ("🗑 Mod o‘chirish", "adm:delmods"),
        ("💳 Karta", "adm:cards"),
        ("🧾 Cheklar", "adm:checks"),
        ("👥 Foydalanuvchilar", "adm:users"),
        ("📊 Statistika", "adm:stats"),
    ]
    for text, data in items:
        b.button(text=text, callback_data=data)
    b.adjust(2)
    return b.as_markup()


def mods_list_kb(mods: list[dict], *, mode: str, back_text: str, back_cb: str):
    """mode='buy' — foydalanuvchi uchun; mode='del' — admin o‘chirish uchun."""
    b = InlineKeyboardBuilder()
    for m in mods:
        if mode == "del":
            b.button(text=f"❌ {m['title']}"[:64], callback_data=f"adm:del:{m['id']}")
        else:
            b.button(text=f"{m['title']} · {m['game']}"[:64], callback_data=f"mod:{m['id']}")
    b.button(text=back_text, callback_data=back_cb)
    b.adjust(1)
    return b.as_markup()


def buy_kb(mod_id: int):
    b = InlineKeyboardBuilder()
    b.button(text="💳 Sotib olish", callback_data=f"buy:{mod_id}")
    b.button(text="🔙 Orqaga", callback_data="mods:paid")
    b.adjust(1)
    return b.as_markup()


def decision_kb(purchase_id: int):
    b = InlineKeyboardBuilder()
    b.button(text="✅ Tasdiqlash", callback_data=f"pay:ok:{purchase_id}")
    b.button(text="❌ Rad etish", callback_data=f"pay:no:{purchase_id}")
    b.adjust(2)
    return b.as_markup()


def back_admin_kb():
    b = InlineKeyboardBuilder()
    b.button(text="🔙 Admin panel", callback_data="adm:home")
    return b.as_markup()


# =====================================================================
#  FSM holatlari
# =====================================================================

class BuyState(StatesGroup):
    waiting_receipt = State()


class AddMod(StatesGroup):
    title = State()
    game = State()
    description = State()
    price = State()
    file = State()
    video = State()


class AddCard(StatesGroup):
    number = State()
    holder = State()


# =====================================================================
#  Buyruqlar: /cancel, /start, /admin, /setadmin
# =====================================================================

@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("❎ Amal bekor qilindi.", reply_markup=main_menu_kb())


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    name = e(message.from_user.first_name)
    await message.answer(
        f"Salom, {name}! 👋\n\n"
        "BekaSpace botiga xush kelibsiz!\n\n"
        "Bu yerda siz o‘zingiz xohlagan o‘yin uchun turli xil modlarni topishingiz mumkin. 🎮\n\n"
        "Pastida: 🎮 Modlar tugmasi.",
        reply_markup=main_menu_kb(),
    )


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext):
    await state.clear()
    if not await is_admin(message.from_user.id):
        await message.answer("⛔ Sizda admin huquqi yo‘q.")
        return
    await message.answer("🛠 <b>Admin panel</b>", reply_markup=admin_menu_kb())


@router.message(Command("setadmin"))
async def cmd_setadmin(message: Message, command: CommandObject):
    if message.from_user.id != OWNER_ID:
        await message.answer("⛔ Bu buyruqni faqat asosiy egasi bajara oladi.")
        return
    arg = (command.args or "").strip()
    if not arg.isdigit():
        await message.answer("Foydalanish: <code>/setadmin USER_ID</code>")
        return
    new_admin = int(arg)
    await db.add_admin(new_admin)
    log.info("Yangi admin tayinlandi: %s (egasi: %s)", new_admin, OWNER_ID)
    await message.answer(f"✅ <code>{new_admin}</code> admin etib tayinlandi.")
    try:
        await message.bot.send_message(
            new_admin, "🎉 Siz BekaSpace bot admini etib tayinlandingiz. Panel: /admin"
        )
    except Exception:
        log.warning("Yangi adminga xabar yuborib bo‘lmadi: %s", new_admin)


# =====================================================================
#  Asosiy menyu: Modlar va Xaridlarim
# =====================================================================

@router.message(F.text == "🎮 Modlar")
async def open_mods(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "🎮 <b>Modlar bo‘limi</b>\n\nKerakli bo‘limni tanlang:", reply_markup=mods_menu_kb()
    )


@router.message(F.text == "📜 Xaridlarim")
async def my_history(message: Message, state: FSMContext):
    await state.clear()
    rows = await db.user_purchases(message.from_user.id)
    if not rows:
        await message.answer("Sizda hali xaridlar yo‘q.")
        return
    lines = [
        f"{i}. <b>{e(r['title'])}</b>\n   {STATUS_TEXT.get(r['status'], r['status'])} · {e(r['created_at'])}"
        for i, r in enumerate(rows, 1)
    ]
    await message.answer("📜 <b>Xaridlar tarixi</b>\n\n" + "\n".join(lines))


@router.callback_query(F.data == "mods:home")
async def mods_home(cb: CallbackQuery):
    await safe_edit(cb.message, "Bosh menyu. 🎮 Modlar tugmasidan foydalaning.")
    await cb.answer()


@router.callback_query(F.data == "mods:menu")
async def mods_menu(cb: CallbackQuery):
    await safe_edit(cb.message, "🎮 <b>Modlar bo‘limi</b>\n\nKerakli bo‘limni tanlang:", mods_menu_kb())
    await cb.answer()


@router.callback_query(F.data.in_({"mods:paid", "mods:free"}))
async def list_mods(cb: CallbackQuery):
    paid = cb.data == "mods:paid"
    mods = await db.get_mods(paid=paid)
    title = "💎 <b>Pullik modlar</b>" if paid else "🆓 <b>Tekin modlar</b>"
    text = f"{title}\n\n" + ("Modni tanlang:" if mods else "Hozircha bu bo‘limda modlar yo‘q.")
    await safe_edit(
        cb.message,
        text,
        mods_list_kb(mods, mode="buy", back_text="🔙 Orqaga", back_cb="mods:menu"),
    )
    await cb.answer()


@router.callback_query(F.data.startswith("mod:"))
async def open_mod(cb: CallbackQuery):
    mod_id = int(cb.data.split(":")[1])
    mod = await db.get_mod(mod_id)
    if not mod:
        await cb.answer("Mod topilmadi yoki o‘chirilgan.", show_alert=True)
        return

    uid = cb.from_user.id
    if mod["price"] == 0:
        # Tekin mod: darhol yuklab beriladi va xaridlar tarixiga yoziladi
        if not await db.has_purchase(uid, mod_id, ("free",)):
            await db.create_purchase(uid, mod_id, "free")
        await cb.answer("Yuklab olish boshlandi...")
        try:
            await deliver_mod(cb.bot, uid, mod)
        except Exception:
            log.exception("Tekin modni yuborishda xato: mod=%s user=%s", mod_id, uid)
            await cb.message.answer("⚠️ Faylni yuborishda xato yuz berdi. Keyinroq urinib ko‘ring.")
        return

    await cb.answer()
    await cb.message.answer(mod_card(mod), reply_markup=buy_kb(mod_id))


# =====================================================================
#  To‘lov: karta ko‘rsatish, chek qabul qilish
# =====================================================================

@router.callback_query(F.data.startswith("buy:"))
async def start_buy(cb: CallbackQuery, state: FSMContext):
    mod_id = int(cb.data.split(":")[1])
    uid = cb.from_user.id
    mod = await db.get_mod(mod_id)
    if not mod:
        await cb.answer("Mod topilmadi yoki o‘chirilgan.", show_alert=True)
        return

    # Ikki marta to‘lovdan himoya: allaqachon sotib olingan bo‘lsa, faylni qayta yuboramiz
    if await db.has_purchase(uid, mod_id, ("approved",)):
        await cb.answer("Bu mod sizda bor. Qayta yuboriladi.")
        try:
            await deliver_mod(cb.bot, uid, mod)
        except Exception:
            log.exception("Sotib olingan modni qayta yuborishda xato: mod=%s user=%s", mod_id, uid)
        return

    if await db.has_purchase(uid, mod_id, ("pending",)):
        await cb.answer("Chekingiz allaqachon yuborilgan. Tasdiqlashni kuting.", show_alert=True)
        return

    card = await db.get_active_card()
    if not card:
        await cb.answer("To‘lov kartasi hozircha sozlanmagan. Admin bilan bog‘laning.", show_alert=True)
        return

    await state.set_state(BuyState.waiting_receipt)
    await state.update_data(mod_id=mod_id)
    await cb.answer()
    await cb.message.answer(
        "💳 <b>To‘lov ma’lumotlari</b>\n\n"
        f"🎮 Mod: <b>{e(mod['title'])}</b>\n"
        f"💰 Summa: <b>{price_text(mod['price'])}</b>\n\n"
        f"Karta raqami: <code>{e(card['number'])}</code>\n"
        f"Karta egasi: <b>{e(card['holder'])}</b>\n\n"
        "To‘lovni amalga oshirgach, <b>chek</b>ni (skrinshot yoki fayl) shu yerga yuboring.\n"
        "Bekor qilish: /cancel"
    )


@router.message(BuyState.waiting_receipt, F.photo | F.document)
async def receive_receipt(message: Message, state: FSMContext):
    data = await state.get_data()
    mod_id = data.get("mod_id")
    uid = message.from_user.id
    await state.clear()

    mod = await db.get_mod(mod_id) if mod_id else None
    if not mod:
        await message.answer("⚠️ Mod topilmadi. Qaytadan urinib ko‘ring.", reply_markup=main_menu_kb())
        return

    if await db.has_purchase(uid, mod_id, ("pending", "approved")):
        await message.answer("Bu mod uchun chek allaqachon mavjud.", reply_markup=main_menu_kb())
        return

    purchase_id = await db.create_purchase(uid, mod_id, "pending", message.chat.id, message.message_id)
    if purchase_id is None:
        await message.answer("Bu mod uchun chek allaqachon mavjud.", reply_markup=main_menu_kb())
        return

    await message.answer(
        f"✅ Chek qabul qilindi (#{purchase_id}). Admin tasdiqlagach mod avtomatik yuboriladi.",
        reply_markup=main_menu_kb(),
    )

    uname = f"@{message.from_user.username}" if message.from_user.username else "—"
    text = (
        f"🧾 <b>Yangi chek #{purchase_id}</b>\n"
        f"👤 {e(message.from_user.full_name)} ({e(uname)})\n"
        f"🆔 <code>{uid}</code>\n"
        f"🎮 {e(mod['title'])}\n"
        f"💰 {price_text(mod['price'])}"
    )
    for aid in await admin_ids():
        try:
            await message.bot.forward_message(aid, message.chat.id, message.message_id)
            await message.bot.send_message(aid, text, reply_markup=decision_kb(purchase_id))
        except Exception:
            log.exception("Adminga chek yuborishda xato: admin=%s chek=%s", aid, purchase_id)


@router.message(BuyState.waiting_receipt)
async def receipt_invalid(message: Message):
    await message.answer(
        "Iltimos, to‘lov chekini <b>rasm</b> yoki <b>fayl</b> ko‘rinishida yuboring.\n"
        "Bekor qilish: /cancel"
    )


# =====================================================================
#  Chekni tasdiqlash / rad etish (admin)
# =====================================================================

@router.callback_query(F.data.startswith("pay:"))
async def decide_payment(cb: CallbackQuery):
    if not await is_admin(cb.from_user.id):
        await cb.answer("⛔ Sizda admin huquqi yo‘q.", show_alert=True)
        return

    _, action, pid_str = cb.data.split(":")
    purchase_id = int(pid_str)
    purchase = await db.get_purchase(purchase_id)
    if not purchase:
        await cb.answer("Chek topilmadi.", show_alert=True)
        return

    new_status = "approved" if action == "ok" else "rejected"
    # Atomik o‘tkazish: chek faqat 'pending' bo‘lsa o‘zgaradi — ikki marta tasdiqlanmaydi
    if not await db.decide_purchase(purchase_id, new_status, cb.from_user.id):
        await cb.answer("Bu chek allaqachon ko‘rib chiqilgan.", show_alert=True)
        return

    mod = await db.get_mod(purchase["mod_id"], include_inactive=True)
    user_id = purchase["user_id"]
    user_error = None
    try:
        if new_status == "approved":
            if mod:
                await deliver_mod(cb.bot, user_id, mod)
            await cb.bot.send_message(
                user_id,
                f"✅ To‘lovingiz tasdiqlandi! <b>{e(mod['title']) if mod else ''}</b> yuborildi.",
            )
        else:
            await cb.bot.send_message(
                user_id,
                "❌ Afsuski, to‘lov cheki rad etildi. Savollaringiz bo‘lsa admin bilan bog‘laning.",
            )
    except Exception as ex:
        log.exception("Foydalanuvchiga xabar yuborilmadi: user=%s chek=%s", user_id, purchase_id)
        user_error = f"Foydalanuvchiga yuborib bo‘lmadi: {ex}"

    verdict = "✅ Tasdiqlandi" if new_status == "approved" else "❌ Rad etildi"
    try:
        await cb.message.edit_text(
            f"{cb.message.html_text}\n\n<b>Natija:</b> {verdict} (admin: {e(cb.from_user.first_name)})",
            reply_markup=None,
        )
    except Exception:
        pass

    if user_error:
        await cb.answer(user_error, show_alert=True)
    else:
        await cb.answer(verdict)


# =====================================================================
#  Admin panel
# =====================================================================

@router.callback_query(F.data == "adm:home")
async def adm_home(cb: CallbackQuery, state: FSMContext):
    if not await admin_only(cb):
        return
    await state.clear()
    await safe_edit(cb.message, "🛠 <b>Admin panel</b>", admin_menu_kb())
    await cb.answer()


@router.callback_query(F.data.in_({"adm:paid", "adm:free"}))
async def adm_list(cb: CallbackQuery):
    if not await admin_only(cb):
        return
    paid = cb.data == "adm:paid"
    mods = await db.get_mods(paid=paid)
    title = "💎 <b>Pullik modlar</b>" if paid else "🆓 <b>Tekin modlar</b>"
    text = f"{title}\n\n" + (
        "O‘chirish uchun ❌ tugmasini bosing." if mods else "Bu bo‘limda modlar yo‘q."
    )
    await safe_edit(
        cb.message,
        text,
        mods_list_kb(mods, mode="del", back_text="🔙 Admin panel", back_cb="adm:home"),
    )
    await cb.answer()


@router.callback_query(F.data == "adm:delmods")
async def adm_delmods(cb: CallbackQuery):
    if not await admin_only(cb):
        return
    mods = await db.get_mods()
    text = "🗑 <b>Mod o‘chirish</b>\n\n" + (
        "O‘chirish uchun ❌ tugmasini bosing." if mods else "Faol modlar yo‘q."
    )
    await safe_edit(
        cb.message,
        text,
        mods_list_kb(mods, mode="del", back_text="🔙 Admin panel", back_cb="adm:home"),
    )
    await cb.answer()


@router.callback_query(F.data.startswith("adm:del:"))
async def adm_delete_mod(cb: CallbackQuery):
    if not await admin_only(cb):
        return
    mod_id = int(cb.data.split(":")[2])
    ok = await db.deactivate_mod(mod_id)
    await cb.answer("✅ O‘chirildi (xaridlar tarixi saqlanadi)" if ok else "Mod topilmadi.", show_alert=not ok)
    mods = await db.get_mods()
    await safe_edit(
        cb.message,
        "🗑 <b>Mod o‘chirish</b>\n\n" + ("O‘chirish uchun ❌ tugmasini bosing." if mods else "Faol modlar yo‘q."),
        mods_list_kb(mods, mode="del", back_text="🔙 Admin panel", back_cb="adm:home"),
    )


# ---------- Mod qo‘shish (FSM) ----------

@router.callback_query(F.data == "adm:addmod")
async def adm_addmod(cb: CallbackQuery, state: FSMContext):
    if not await admin_only(cb):
        return
    await state.clear()
    await state.set_state(AddMod.title)
    await cb.answer()
    await cb.message.answer(
        "➕ <b>Yangi mod</b>\n\n1/6 — Mod nomini kiriting.\n\nBekor qilish: /cancel"
    )


@router.message(AddMod.title, F.text)
async def am_title(message: Message, state: FSMContext):
    await state.update_data(title=message.text.strip()[:120])
    await state.set_state(AddMod.game)
    await message.answer("2/6 — O‘yin nomini kiriting.")


@router.message(AddMod.game, F.text)
async def am_game(message: Message, state: FSMContext):
    await state.update_data(game=message.text.strip()[:120])
    await state.set_state(AddMod.description)
    await message.answer("3/6 — Mod tavsifini kiriting.")


@router.message(AddMod.description, F.text)
async def am_description(message: Message, state: FSMContext):
    await state.update_data(description=message.text.strip()[:1500])
    await state.set_state(AddMod.price)
    await message.answer("4/6 — Narxini so‘mda kiriting (masalan: 25000). Tekin mod uchun <code>0</code>.")


@router.message(AddMod.price, F.text)
async def am_price(message: Message, state: FSMContext):
    raw = message.text.replace(" ", "").replace(",", "").replace(".", "")
    if not raw.isdigit():
        await message.answer("❗ Narxni faqat raqamda kiriting (masalan: 25000). Tekin uchun 0.")
        return
    await state.update_data(price=int(raw))
    await state.set_state(AddMod.file)
    await message.answer("5/6 — Mod faylini <b>fayl (document)</b> ko‘rinishida yuboring.")


@router.message(AddMod.file, F.document)
async def am_file(message: Message, state: FSMContext):
    await state.update_data(file_id=message.document.file_id)
    await state.set_state(AddMod.video)
    await message.answer(
        "6/6 — O‘rnatish videosini yuboring yoki videosiz saqlash uchun <code>-</code> yozing."
    )


@router.message(AddMod.file)
async def am_file_invalid(message: Message):
    await message.answer("❗ Mod faylini <b>document</b> ko‘rinishida yuboring.")


async def _finish_mod(message: Message, state: FSMContext, video_id: str | None):
    data = await state.get_data()
    mod_id = await db.add_mod(
        data["title"], data["game"], data["description"], data["price"], data["file_id"], video_id
    )
    await state.clear()
    log.info("Yangi mod qo‘shildi: #%s (%s)", mod_id, data["title"])
    await message.answer(
        f"✅ Mod saqlandi (#{mod_id}).\n💰 Narx: {price_text(data['price'])}",
        reply_markup=admin_menu_kb(),
    )


@router.message(AddMod.video, F.video)
async def am_video(message: Message, state: FSMContext):
    await _finish_mod(message, state, message.video.file_id)


@router.message(AddMod.video, F.text)
async def am_video_skip(message: Message, state: FSMContext):
    if message.text.strip() == "-":
        await _finish_mod(message, state, None)
    else:
        await message.answer("Video yuboring yoki videosiz saqlash uchun <code>-</code> yozing.")


# ---------- Kartalar ----------

async def render_cards(message: Message):
    cards = await db.list_cards()
    active = next((c for c in cards if c["is_active"]), None)
    lines = ["💳 <b>To‘lov kartalari</b>", ""]
    if active:
        lines.append(f"Faol karta: <code>{e(active['number'])}</code> — {e(active['holder'])}")
    else:
        lines.append("Faol karta yo‘q.")

    b = InlineKeyboardBuilder()
    for c in cards:
        if not c["is_active"]:
            b.button(
                text=f"🔁 Faollashtirish: •••• {c['number'][-4:]} ({c['holder']})"[:64],
                callback_data=f"card:act:{c['id']}",
            )
    b.button(text="➕ Yangi karta qo‘shish", callback_data="adm:addcard")
    b.button(text="🔙 Admin panel", callback_data="adm:home")
    b.adjust(1)
    await safe_edit(message, "\n".join(lines), b.as_markup())


@router.callback_query(F.data == "adm:cards")
async def adm_cards(cb: CallbackQuery):
    if not await admin_only(cb):
        return
    await render_cards(cb.message)
    await cb.answer()


@router.callback_query(F.data.startswith("card:act:"))
async def card_activate(cb: CallbackQuery):
    if not await admin_only(cb):
        return
    card_id = int(cb.data.split(":")[2])
    ok = await db.activate_card(card_id)
    await cb.answer("✅ Karta faollashtirildi" if ok else "Karta topilmadi.", show_alert=not ok)
    await render_cards(cb.message)


@router.callback_query(F.data == "adm:addcard")
async def adm_addcard(cb: CallbackQuery, state: FSMContext):
    if not await admin_only(cb):
        return
    await state.clear()
    await state.set_state(AddCard.number)
    await cb.answer()
    await cb.message.answer("💳 Karta raqamini kiriting (16 ta raqam):\n\nBekor qilish: /cancel")


@router.message(AddCard.number, F.text)
async def ac_number(message: Message, state: FSMContext):
    digits = message.text.replace(" ", "").replace("-", "")
    if not (digits.isdigit() and 12 <= len(digits) <= 19):
        await message.answer("❗ Karta raqami noto‘g‘ri. Faqat raqamlar (12–19 ta).")
        return
    await state.update_data(number=digits)
    await state.set_state(AddCard.holder)
    await message.answer("Karta egasining ismini kiriting:")


@router.message(AddCard.holder, F.text)
async def ac_holder(message: Message, state: FSMContext):
    data = await state.get_data()
    holder = message.text.strip()[:100]
    await db.add_card(data["number"], holder)
    await state.clear()
    grouped = " ".join(data["number"][i:i + 4] for i in range(0, len(data["number"]), 4))
    await message.answer(
        f"✅ Yangi karta qo‘shildi va faollashtirildi.\n💳 <code>{e(grouped)}</code> — {e(holder)}",
        reply_markup=admin_menu_kb(),
    )


# ---------- Cheklar ----------

@router.callback_query(F.data == "adm:checks")
async def adm_checks(cb: CallbackQuery):
    if not await admin_only(cb):
        return
    await cb.answer()
    rows = await db.list_pending()
    if not rows:
        await cb.message.answer("🧾 Kutilayotgan cheklar yo‘q.", reply_markup=back_admin_kb())
        return

    for r in rows[:30]:
        try:
            if r["receipt_chat"] and r["receipt_msg"]:
                await cb.bot.forward_message(cb.from_user.id, r["receipt_chat"], r["receipt_msg"])
        except Exception:
            log.warning("Chek nusxasini ko‘rsatib bo‘lmadi: chek=%s", r["id"])
        uname = f"@{r['username']}" if r["username"] else "—"
        text = (
            f"🧾 <b>Chek #{r['id']}</b>\n"
            f"👤 {e(r['first_name'])} ({e(uname)})\n"
            f"🆔 <code>{r['user_id']}</code>\n"
            f"🎮 {e(r['title'])}\n"
            f"💰 {price_text(r['price'])}\n"
            f"🕒 {e(r['created_at'])}"
        )
        await cb.message.answer(text, reply_markup=decision_kb(r["id"]))


# ---------- Foydalanuvchilar va statistika ----------

@router.callback_query(F.data == "adm:users")
async def adm_users(cb: CallbackQuery):
    if not await admin_only(cb):
        return
    total = await db.count_users()
    rows = await db.list_users(20)
    lines = []
    for i, r in enumerate(rows, 1):
        uname = f"@{r['username']}" if r["username"] else "—"
        lines.append(f"{i}. {e(r['first_name'])} ({e(uname)}) — <code>{r['user_id']}</code>")
    text = (
        f"👥 <b>Foydalanuvchilar:</b> {total} ta\n\n"
        f"So‘nggi {len(rows)} ta:\n" + ("\n".join(lines) if lines else "Hozircha yo‘q.")
    )
    await safe_edit(cb.message, text, back_admin_kb())
    await cb.answer()


@router.callback_query(F.data == "adm:stats")
async def adm_stats(cb: CallbackQuery):
    if not await admin_only(cb):
        return
    s = await db.stats()
    text = (
        "📊 <b>Statistika</b>\n\n"
        f"👥 Foydalanuvchilar: {s['users']}\n"
        f"💎 Pullik modlar: {s['paid_mods']}\n"
        f"🆓 Tekin modlar: {s['free_mods']}\n\n"
        f"⬇️ Tekin yuklab olishlar: {s['free_downloads']}\n"
        f"🧾 Kutilayotgan cheklar: {s['pending']}\n"
        f"✅ Tasdiqlangan xaridlar: {s['approved']}\n"
        f"❌ Rad etilgan cheklar: {s['rejected']}\n\n"
        f"💰 Jami tushum: {money(s['revenue'])}"
    )
    await safe_edit(cb.message, text, back_admin_kb())
    await cb.answer()


# =====================================================================
#  Middleware va xatolarni boshqarish
# =====================================================================

class TrackUser(BaseMiddleware):
    """Har bir yangilanishda foydalanuvchini bazaga yozib boradi."""

    async def __call__(self, handler, event: TelegramObject, data: dict[str, Any]):
        user: User | None = data.get("event_from_user")
        if user is not None and not user.is_bot:
            try:
                await db.upsert_user(user.id, user.first_name or "", user.username)
            except Exception:
                log.exception("Foydalanuvchini saqlashda xato: %s", user.id)
        return await handler(event, data)


async def on_error(event: ErrorEvent):
    log.error(
        "Kutilmagan xato | update_id=%s | %s",
        event.update.update_id,
        event.exception,
        exc_info=event.exception,
    )
    upd = event.update
    try:
        if upd.message:
            await upd.message.answer("⚠️ Xatolik yuz berdi. Iltimos, keyinroq urinib ko‘ring.")
        elif upd.callback_query:
            await upd.callback_query.answer("⚠️ Xatolik yuz berdi.", show_alert=True)
    except Exception:
        pass
    return True


# =====================================================================
#  Ishga tushirish
# =====================================================================

async def main():
    await db.init_db()
    log.info("Ma’lumotlar bazasi tayyor: %s", db.DB_PATH if hasattr(db, "DB_PATH") else "ok")

    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp.update.outer_middleware(TrackUser())
    dp.errors.register(on_error)
    dp.include_router(router)

    await start_api(bot)  # mini app uchun API + index.html (PORT, standart 8080)

    await bot.set_my_commands([
        BotCommand(command="start", description="Botni ishga tushirish"),
        BotCommand(command="cancel", description="Amalni bekor qilish"),
    ])

    log.info("BekaSpace bot ishga tushdi. Egasi ID: %s", OWNER_ID)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        log.info("Bot to‘xtatildi.")
