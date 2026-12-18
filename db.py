import aiosqlite

from config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id     INTEGER PRIMARY KEY,
    first_name  TEXT,
    username    TEXT,
    joined_at   TEXT DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS admins (
    user_id   INTEGER PRIMARY KEY,
    added_at  TEXT DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS mods (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT NOT NULL,
    game         TEXT NOT NULL,
    description  TEXT NOT NULL,
    price        INTEGER NOT NULL DEFAULT 0,
    file_id      TEXT NOT NULL,
    video_id     TEXT,
    is_active    INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS cards (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    number      TEXT NOT NULL,
    holder      TEXT NOT NULL,
    is_active   INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS purchases (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL,
    mod_id        INTEGER NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('free', 'pending', 'approved', 'rejected')),
    receipt_chat  INTEGER,
    receipt_msg   INTEGER,
    created_at    TEXT DEFAULT (datetime('now', 'localtime')),
    decided_at    TEXT,
    decided_by    INTEGER
);

-- Bir foydalanuvchi bir modga bir vaqtning o‘zida bitta kutilayotgan chek va bitta tasdiqlangan xarid bo‘lishi mumkin.
-- Bu ikki marta tasdiqlash va ikki marta to‘lovdan himoya qiladi.
CREATE UNIQUE INDEX IF NOT EXISTS uq_one_pending
    ON purchases(user_id, mod_id) WHERE status = 'pending';
CREATE UNIQUE INDEX IF NOT EXISTS uq_one_approved
    ON purchases(user_id, mod_id) WHERE status = 'approved';
"""


async def _rows(sql: str, params: tuple = ()) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as conn:
        conn.row_factory = aiosqlite.Row
        async with conn.execute(sql, params) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def _one(sql: str, params: tuple = ()) -> dict | None:
    rows = await _rows(sql, params)
    return rows[0] if rows else None


async def _write(sql: str, params: tuple = ()) -> tuple[int, int]:
    async with aiosqlite.connect(DB_PATH) as conn:
        async with conn.execute(sql, params) as cur:
            await conn.commit()
            return cur.lastrowid, cur.rowcount


# ---------- Umumiy ----------

async def init_db():
    async with aiosqlite.connect(DB_PATH) as conn:
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.executescript(SCHEMA)
        await conn.commit()


# ---------- Foydalanuvchilar ----------

async def upsert_user(user_id: int, first_name: str, username: str | None):
    await _write(
        """INSERT INTO users (user_id, first_name, username) VALUES (?, ?, ?)
           ON CONFLICT(user_id) DO UPDATE SET
               first_name = excluded.first_name,
               username = excluded.username""",
        (user_id, first_name, username),
    )


async def count_users() -> int:
    return (await _one("SELECT COUNT(*) AS n FROM users"))["n"]


async def list_users(limit: int = 20) -> list[dict]:
    return await _rows(
        "SELECT user_id, first_name, username, joined_at FROM users "
        "ORDER BY joined_at DESC, user_id DESC LIMIT ?",
        (limit,),
    )


# ---------- Adminlar ----------

async def add_admin(user_id: int):
    await _write("INSERT OR IGNORE INTO admins (user_id) VALUES (?)", (user_id,))


async def is_db_admin(user_id: int) -> bool:
    return await _one("SELECT 1 AS ok FROM admins WHERE user_id = ?", (user_id,)) is not None


async def list_admin_ids() -> list[int]:
    return [r["user_id"] for r in await _rows("SELECT user_id FROM admins")]


# ---------- Modlar ----------

async def add_mod(title, game, description, price, file_id, video_id) -> int:
    last_id, _ = await _write(
        """INSERT INTO mods (title, game, description, price, file_id, video_id)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (title, game, description, price, file_id, video_id),
    )
    return last_id


async def get_mods(paid: bool | None = None) -> list[dict]:
    """paid=True -> pullik, paid=False -> tekin, None -> hammasi (faqat faollari)."""
    sql = "SELECT * FROM mods WHERE is_active = 1"
    if paid is True:
        sql += " AND price > 0"
    elif paid is False:
        sql += " AND price = 0"
    return await _rows(sql + " ORDER BY id DESC")


async def get_mod(mod_id: int, include_inactive: bool = False) -> dict | None:
    sql = "SELECT * FROM mods WHERE id = ?"
    if not include_inactive:
        sql += " AND is_active = 1"
    return await _one(sql, (mod_id,))


async def deactivate_mod(mod_id: int) -> bool:
    # O‘chirish soft-delete: xaridlar tarixi buzilmasligi uchun qatorni o‘chirmaymiz.
    _, rc = await _write("UPDATE mods SET is_active = 0 WHERE id = ? AND is_active = 1", (mod_id,))
    return rc > 0


# ---------- Kartalar ----------

async def add_card(number: str, holder: str) -> int:
    async with aiosqlite.connect(DB_PATH) as conn:
        await conn.execute("UPDATE cards SET is_active = 0")
        cur = await conn.execute(
            "INSERT INTO cards (number, holder, is_active) VALUES (?, ?, 1)", (number, holder)
        )
        await conn.commit()
        return cur.lastrowid


async def activate_card(card_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as conn:
        await conn.execute("UPDATE cards SET is_active = 0")
        cur = await conn.execute("UPDATE cards SET is_active = 1 WHERE id = ?", (card_id,))
        await conn.commit()
        return cur.rowcount > 0


async def get_active_card() -> dict | None:
    return await _one("SELECT * FROM cards WHERE is_active = 1 ORDER BY id DESC LIMIT 1")


async def list_cards() -> list[dict]:
    return await _rows("SELECT * FROM cards ORDER BY id DESC")


# ---------- Xaridlar / cheklar ----------

async def create_purchase(user_id, mod_id, status, chat_id=None, msg_id=None) -> int | None:
    try:
        last_id, _ = await _write(
            """INSERT INTO purchases (user_id, mod_id, status, receipt_chat, receipt_msg)
               VALUES (?, ?, ?, ?, ?)""",
            (user_id, mod_id, status, chat_id, msg_id),
        )
        return last_id
    except aiosqlite.IntegrityError:
        return None  # kutilayotgan yoki tasdiqlangan xarid allaqachon mavjud


async def get_purchase(purchase_id: int) -> dict | None:
    return await _one("SELECT * FROM purchases WHERE id = ?", (purchase_id,))


async def has_purchase(user_id: int, mod_id: int, statuses: tuple) -> bool:
    placeholders = ",".join("?" * len(statuses))
    row = await _one(
        f"SELECT 1 AS ok FROM purchases WHERE user_id = ? AND mod_id = ? "
        f"AND status IN ({placeholders}) LIMIT 1",
        (user_id, mod_id, *statuses),
    )
    return row is not None


async def decide_purchase(purchase_id: int, new_status: str, admin_id: int) -> bool:
    """Faqat 'pending' holatdagi chekni o‘zgartiradi. Ikki admin bir vaqtda bossa ham faqat bittasi o‘tadi."""
    try:
        _, rc = await _write(
            """UPDATE purchases
               SET status = ?, decided_at = datetime('now', 'localtime'), decided_by = ?
               WHERE id = ? AND status = 'pending'""",
            (new_status, admin_id, purchase_id),
        )
        return rc == 1
    except aiosqlite.IntegrityError:
        return False


async def list_pending() -> list[dict]:
    return await _rows(
        """SELECT p.id, p.user_id, p.receipt_chat, p.receipt_msg, p.created_at,
                  m.title, m.price, u.first_name, u.username
           FROM purchases p
           JOIN mods m ON m.id = p.mod_id
           LEFT JOIN users u ON u.user_id = p.user_id
           WHERE p.status = 'pending'
           ORDER BY p.id"""
    )


async def user_purchases(user_id: int, limit: int = 30) -> list[dict]:
    return await _rows(
        """SELECT p.status, p.created_at, m.title
           FROM purchases p
           JOIN mods m ON m.id = p.mod_id
           WHERE p.user_id = ?
           ORDER BY p.id DESC LIMIT ?""",
        (user_id, limit),
    )


async def get_user(user_id: int) -> dict | None:
    return await _one(
        "SELECT user_id, first_name, username, joined_at FROM users WHERE user_id = ?",
        (user_id,),
    )


async def user_counts(user_id: int) -> dict:
    rows = await _rows(
        "SELECT status, COUNT(*) AS n FROM purchases WHERE user_id = ? GROUP BY status",
        (user_id,),
    )
    counts = {r["status"]: r["n"] for r in rows}
    return {
        "total": sum(counts.values()),
        "approved": counts.get("approved", 0),
        "free": counts.get("free", 0),
        "pending": counts.get("pending", 0),
        "rejected": counts.get("rejected", 0),
    }


# ---------- Statistika ----------

async def stats() -> dict:
    queries = {
        "users": "SELECT COUNT(*) AS v FROM users",
        "paid_mods": "SELECT COUNT(*) AS v FROM mods WHERE is_active = 1 AND price > 0",
        "free_mods": "SELECT COUNT(*) AS v FROM mods WHERE is_active = 1 AND price = 0",
        "pending": "SELECT COUNT(*) AS v FROM purchases WHERE status = 'pending'",
        "approved": "SELECT COUNT(*) AS v FROM purchases WHERE status = 'approved'",
        "rejected": "SELECT COUNT(*) AS v FROM purchases WHERE status = 'rejected'",
        "free_downloads": "SELECT COUNT(*) AS v FROM purchases WHERE status = 'free'",
        "revenue": (
            "SELECT COALESCE(SUM(m.price), 0) AS v FROM purchases p "
            "JOIN mods m ON m.id = p.mod_id WHERE p.status = 'approved'"
        ),
    }
    result = {}
    for key, sql in queries.items():
        row = await _one(sql)
        result[key] = row["v"]
    return result
