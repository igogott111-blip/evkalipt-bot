import os
import sqlite3
import logging
from contextlib import contextmanager
from datetime import datetime, date
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.types import Message, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
TIMEZONE = os.getenv("TIMEZONE", "Europe/Moscow")
DB_PATH = os.getenv("DB_PATH", "evkalipt.sqlite3")

if not TOKEN:
    raise RuntimeError("Укажите BOT_TOKEN в файле .env")
if not ADMIN_IDS:
    raise RuntimeError("Укажите хотя бы один Telegram ID в ADMIN_IDS в файле .env")

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("evkalipt")

def now_local():
    return datetime.now(ZoneInfo(TIMEZONE))

@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS employees(
            user_id INTEGER PRIMARY KEY,
            full_name TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            added_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS products(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            stock INTEGER NOT NULL DEFAULT 0 CHECK(stock >= 0),
            buy_price REAL NOT NULL DEFAULT 0,
            sell_price REAL NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sales(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL REFERENCES products(id),
            employee_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            buy_price REAL NOT NULL,
            sell_price REAL NOT NULL,
            revenue REAL NOT NULL,
            cost REAL NOT NULL,
            profit REAL NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS writeoffs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL REFERENCES products(id),
            employee_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS stock_moves(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL REFERENCES products(id),
            employee_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            note TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bouquets(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            sell_price REAL NOT NULL DEFAULT 0,
            stock INTEGER NOT NULL DEFAULT 0 CHECK(stock >= 0),
            stock_cost REAL NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bouquet_components(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bouquet_id INTEGER NOT NULL REFERENCES bouquets(id) ON DELETE CASCADE,
            product_id INTEGER NOT NULL REFERENCES products(id),
            quantity INTEGER NOT NULL CHECK(quantity > 0),
            UNIQUE(bouquet_id, product_id)
        );
        CREATE TABLE IF NOT EXISTS bouquet_assemblies(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bouquet_id INTEGER NOT NULL REFERENCES bouquets(id),
            employee_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            unit_cost REAL NOT NULL,
            total_cost REAL NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bouquet_sales(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bouquet_id INTEGER NOT NULL REFERENCES bouquets(id),
            employee_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            sell_price REAL NOT NULL,
            unit_cost REAL NOT NULL,
            revenue REAL NOT NULL,
            cost REAL NOT NULL,
            profit REAL NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bouquet_writeoffs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bouquet_id INTEGER NOT NULL REFERENCES bouquets(id),
            employee_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            unit_cost REAL NOT NULL,
            total_cost REAL NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """)
        bouquet_cols = {r["name"] for r in c.execute("PRAGMA table_info(bouquets)").fetchall()}
        if "stock_cost" not in bouquet_cols:
            c.execute("ALTER TABLE bouquets ADD COLUMN stock_cost REAL NOT NULL DEFAULT 0")
        for uid in ADMIN_IDS:
            c.execute(
                "INSERT INTO employees(user_id, full_name, active, added_at) VALUES(?,?,1,?) "
                "ON CONFLICT(user_id) DO UPDATE SET active=1",
                (uid, "Администратор", now_local().isoformat(timespec="seconds"))
            )

class Form(StatesGroup):
    product_name = State()
    product_stock = State()
    product_buy = State()
    product_sell = State()
    restock_product = State()
    restock_qty = State()
    writeoff_product = State()
    writeoff_qty = State()
    writeoff_reason = State()
    sale_product = State()
    sale_qty = State()
    employee_id = State()
    employee_name = State()
    employee_rename = State()
    bouquet_name = State()
    bouquet_price = State()
    bouquet_component = State()
    bouquet_assembly = State()
    bouquet_assembly_qty = State()
    bouquet_sale = State()
    bouquet_sale_qty = State()
    bouquet_writeoff = State()
    bouquet_writeoff_qty = State()
    bouquet_writeoff_reason = State()

def kb(user_id: int):
    rows = [
        [KeyboardButton(text="📦 Остатки"), KeyboardButton(text="➕ Добавить цветок")],
        [KeyboardButton(text="📥 Приход"), KeyboardButton(text="🗑 Списание")],
        [KeyboardButton(text="💰 Продажа"), KeyboardButton(text="📊 Отчёт за день")],
        [KeyboardButton(text="💐 Букеты"), KeyboardButton(text="🧺 Собрать букет")],
    ]
    if user_id in ADMIN_IDS:
        rows += [
            [KeyboardButton(text="👥 Сотрудники"), KeyboardButton(text="📚 История")],
            [KeyboardButton(text="⚙️ Админ-панель")]
        ]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)

def employee(user_id):
    with db() as c:
        return c.execute("SELECT * FROM employees WHERE user_id=? AND active=1", (user_id,)).fetchone()

def products():
    with db() as c:
        return c.execute("SELECT * FROM products ORDER BY name").fetchall()

def product_by_name(name):
    with db() as c:
        return c.execute("SELECT * FROM products WHERE name=? COLLATE NOCASE", (name.strip(),)).fetchone()

def product_list_text():
    items = products()
    if not items:
        return "Склад пока пуст. Добавьте первый цветок через «➕ Добавить цветок»."
    lines = ["📦 <b>Остатки EVKALIPT</b>"]
    for p in items:
        lines.append(f"• {esc(p['name'])}: <b>{p['stock']} шт.</b>  | закупка {money(p['buy_price'])} ₽ | продажа {money(p['sell_price'])} ₽")
    return "\n".join(lines)

def money(v):
    return f"{v:,.2f}".replace(",", " ").rstrip("0").rstrip(".")

def esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def product_choices():
    return "\n".join(f"• {p['name']}" for p in products()) or "Склад пуст."

def parse_positive_int(value):
    n = int(value.strip())
    if n <= 0:
        raise ValueError
    return n

async def require_access(message: Message):
    if not employee(message.from_user.id):
        await message.answer("⛔ У вас нет доступа. Попросите администратора EVKALIPT добавить вас в сотрудники.")
        return False
    return True

async def start(message: Message):
    if not employee(message.from_user.id):
        await message.answer(
            f"Привет! Это бот учёта цветочного магазина <b>EVKALIPT</b> 🌿\n"
            f"Ваш Telegram ID: <code>{message.from_user.id}</code>\n"
            "Попросите администратора добавить этот ID в список сотрудников, затем отправьте /start ещё раз.",
            parse_mode="HTML"
        )
        return
    await message.answer("🌿 <b>EVKALIPT — учёт магазина</b>\nВыберите действие в меню.", reply_markup=kb(message.from_user.id), parse_mode="HTML")

async def cmd_id(message: Message):
    await message.answer(f"Ваш Telegram ID: <code>{message.from_user.id}</code>", parse_mode="HTML")

async def inventory(message: Message):
    if await require_access(message):
        await message.answer(product_list_text() + "\\n\\n" + bouquet_list_text(), parse_mode="HTML")

async def add_product_start(message: Message, state: FSMContext):
    if not await require_access(message): return
    await state.clear()
    await state.set_state(Form.product_name)
    await message.answer("Введите название цветка, например: <b>Роза алая</b>", parse_mode="HTML")

async def add_product_name(message: Message, state: FSMContext):
    name = message.text.strip()
    if len(name) < 2 or len(name) > 80:
        await message.answer("Название должно быть от 2 до 80 символов. Попробуйте ещё раз.")
        return
    if product_by_name(name):
        await message.answer("Такой товар уже есть. Используйте «📥 Приход», чтобы увеличить остаток.")
        await state.clear()
        return
    await state.update_data(name=name)
    await state.set_state(Form.product_stock)
    await message.answer("Сколько штук сейчас добавить на склад? Введите целое число.")

async def add_product_stock(message: Message, state: FSMContext):
    try: qty = parse_positive_int(message.text)
    except Exception:
        await message.answer("Введите целое число больше нуля.")
        return
    await state.update_data(stock=qty)
    await state.set_state(Form.product_buy)
    await message.answer("Укажите закупочную цену за 1 штуку в рублях (можно 0).")

async def add_product_buy(message: Message, state: FSMContext):
    try:
        price = float(message.text.replace(",", ".").strip())
        if price < 0: raise ValueError
    except Exception:
        await message.answer("Введите корректную цену, например 120 или 120.50.")
        return
    await state.update_data(buy=price)
    await state.set_state(Form.product_sell)
    await message.answer("Укажите продажную цену за 1 штуку в рублях.")

async def add_product_sell(message: Message, state: FSMContext):
    try:
        price = float(message.text.replace(",", ".").strip())
        if price < 0: raise ValueError
    except Exception:
        await message.answer("Введите корректную цену, например 220.")
        return
    data = await state.get_data()
    with db() as c:
        c.execute("INSERT INTO products(name,stock,buy_price,sell_price,created_at) VALUES(?,?,?,?,?)",
                  (data["name"], data["stock"], data["buy"], price, now_local().isoformat(timespec="seconds")))
    await state.clear()
    await message.answer(f"✅ Добавлено: <b>{esc(data['name'])}</b>\nОстаток: {data['stock']} шт.\nЗакупка: {money(data['buy'])} ₽\nПродажа: {money(price)} ₽",
                         parse_mode="HTML", reply_markup=kb(message.from_user.id))

async def restock_start(message: Message, state: FSMContext):
    if not await require_access(message): return
    await state.clear()
    if not products():
        await message.answer("Сначала добавьте цветок на склад.")
        return
    await state.set_state(Form.restock_product)
    await message.answer("Введите точное название товара для прихода:\n" + product_choices())

async def restock_product(message: Message, state: FSMContext):
    p = product_by_name(message.text)
    if not p:
        await message.answer("Не нашёл такой товар. Введите название точно, как в списке.")
        return
    await state.update_data(product_id=p["id"], product_name=p["name"])
    await state.set_state(Form.restock_qty)
    await message.answer(f"Сколько штук поступило для «{esc(p['name'])}»?")

async def restock_qty(message: Message, state: FSMContext):
    try: qty = parse_positive_int(message.text)
    except Exception:
        await message.answer("Введите целое число больше нуля.")
        return
    d = await state.get_data()
    with db() as c:
        c.execute("UPDATE products SET stock=stock+? WHERE id=?", (qty, d["product_id"]))
        c.execute("INSERT INTO stock_moves(product_id,employee_id,quantity,note,created_at) VALUES(?,?,?,?,?)",
                  (d["product_id"], message.from_user.id, qty, "Приход", now_local().isoformat(timespec="seconds")))
    await state.clear()
    await message.answer(f"📥 Приход записан: {esc(d['product_name'])} +{qty} шт.\nНовый остаток: {product_stock(d['product_id'])} шт.",
                         parse_mode="HTML", reply_markup=kb(message.from_user.id))

def product_stock(pid):
    with db() as c:
        row = c.execute("SELECT stock FROM products WHERE id=?", (pid,)).fetchone()
        return row["stock"] if row else 0

async def writeoff_start(message: Message, state: FSMContext):
    if not await require_access(message): return
    await state.clear()
    if not products():
        await message.answer("Склад пуст.")
        return
    await state.set_state(Form.writeoff_product)
    await message.answer("Какой цветок списываем? Введите точное название:\n" + product_choices())

async def writeoff_product(message: Message, state: FSMContext):
    p = product_by_name(message.text)
    if not p:
        await message.answer("Товар не найден. Проверьте название.")
        return
    await state.update_data(product_id=p["id"], product_name=p["name"], stock=p["stock"])
    await state.set_state(Form.writeoff_qty)
    await message.answer(f"На складе «{esc(p['name'])}»: {p['stock']} шт.\nСколько списать?")

async def writeoff_qty(message: Message, state: FSMContext):
    try: qty = parse_positive_int(message.text)
    except Exception:
        await message.answer("Введите целое число больше нуля.")
        return
    d = await state.get_data()
    if qty > d["stock"]:
        await message.answer(f"Нельзя списать {qty} шт.: на складе только {d['stock']} шт.")
        return
    await state.update_data(quantity=qty)
    await state.set_state(Form.writeoff_reason)
    await message.answer("Укажите причину списания (например: увяли, сломаны, испорчены).")

async def writeoff_reason(message: Message, state: FSMContext):
    reason = message.text.strip()
    if len(reason) < 2:
        await message.answer("Укажите причину подробнее.")
        return
    d = await state.get_data()
    with db() as c:
        cur = c.execute("UPDATE products SET stock=stock-? WHERE id=? AND stock>=?", (d["quantity"], d["product_id"], d["quantity"]))
        if cur.rowcount != 1:
            await message.answer("Не удалось списать: остаток уже изменился. Проверьте склад и повторите.")
            await state.clear()
            return
        c.execute("INSERT INTO writeoffs(product_id,employee_id,quantity,reason,created_at) VALUES(?,?,?,?,?)",
                  (d["product_id"], message.from_user.id, d["quantity"], reason, now_local().isoformat(timespec="seconds")))
    await state.clear()
    await message.answer(f"🗑 Списание записано\n{esc(d['product_name'])}: −{d['quantity']} шт.\nПричина: {esc(reason)}\nОстаток: {product_stock(d['product_id'])} шт.",
                         parse_mode="HTML", reply_markup=kb(message.from_user.id))

async def sale_start(message: Message, state: FSMContext):
    if not await require_access(message): return
    await state.clear()
    if not products():
        await message.answer("Склад пуст.")
        return
    await state.set_state(Form.sale_product)
    await message.answer("Что продано? Введите точное название:\n" + product_choices())

async def sale_product(message: Message, state: FSMContext):
    p = product_by_name(message.text)
    if not p:
        await message.answer("Товар не найден. Проверьте название.")
        return
    await state.update_data(product_id=p["id"], product_name=p["name"], stock=p["stock"])
    await state.set_state(Form.sale_qty)
    await message.answer(f"«{esc(p['name'])}» — остаток {p['stock']} шт.\nСколько продано?")

async def sale_qty(message: Message, state: FSMContext):
    try: qty = parse_positive_int(message.text)
    except Exception:
        await message.answer("Введите целое число больше нуля.")
        return
    d = await state.get_data()
    if qty > d["stock"]:
        await message.answer(f"Недостаточно товара: на складе {d['stock']} шт.")
        return
    with db() as c:
        p = c.execute("SELECT * FROM products WHERE id=?", (d["product_id"],)).fetchone()
        revenue = qty * p["sell_price"]
        cost = qty * p["buy_price"]
        profit = revenue - cost
        cur = c.execute("UPDATE products SET stock=stock-? WHERE id=? AND stock>=?", (qty, d["product_id"], qty))
        if cur.rowcount != 1:
            await message.answer("Остаток изменился, продажа не записана. Проверьте склад и повторите.")
            await state.clear()
            return
        c.execute("""INSERT INTO sales(product_id,employee_id,quantity,buy_price,sell_price,revenue,cost,profit,created_at)
                     VALUES(?,?,?,?,?,?,?,?,?)""",
                  (d["product_id"], message.from_user.id, qty, p["buy_price"], p["sell_price"], revenue, cost, profit,
                   now_local().isoformat(timespec="seconds")))
        new_stock = c.execute("SELECT stock FROM products WHERE id=?", (d["product_id"],)).fetchone()["stock"]
    await state.clear()
    await message.answer(
        f"💰 <b>Продажа записана</b>\n{esc(d['product_name'])}: {qty} шт.\n"
        f"Выручка: <b>{money(revenue)} ₽</b>\nСебестоимость: {money(cost)} ₽\n"
        f"Валовая прибыль: <b>{money(profit)} ₽</b>\nОстаток: {new_stock} шт.",
        parse_mode="HTML", reply_markup=kb(message.from_user.id)
    )


def bouquet_rows():
    with db() as c:
        return c.execute("SELECT * FROM bouquets WHERE active=1 ORDER BY name").fetchall()

def bouquet_by_name(name):
    with db() as c:
        return c.execute("SELECT * FROM bouquets WHERE name=? COLLATE NOCASE AND active=1", (name.strip(),)).fetchone()

def bouquet_components_text(bid):
    with db() as c:
        rows = c.execute("""SELECT p.name, bc.quantity, p.buy_price
                            FROM bouquet_components bc JOIN products p ON p.id=bc.product_id
                            WHERE bc.bouquet_id=? ORDER BY p.name""", (bid,)).fetchall()
    return rows

def bouquet_list_text():
    rows = bouquet_rows()
    if not rows:
        return "Букетов пока нет. Нажмите «Создать букет»."
    lines = ["💐 <b>Готовые букеты</b>"]
    for b in rows:
        comps = bouquet_components_text(b["id"])
        recipe = ", ".join(f"{esc(x['name'])} × {x['quantity']}" for x in comps) or "состав не задан"
        lines.append(f"\n<b>{esc(b['name'])}</b> — {b['stock']} шт. на витрине | цена {money(b['sell_price'])} ₽\nСостав: {recipe}")
    return "\n".join(lines)

async def bouquet_list_handler(message: Message):
    if await require_access(message):
        await message.answer(bouquet_list_text(), parse_mode="HTML")

async def main_menu(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Главное меню.", reply_markup=kb(message.from_user.id))

async def bouquets_menu(message: Message, state: FSMContext):
    if not await require_access(message): return
    await state.clear()
    rows = [
        [KeyboardButton(text="➕ Создать букет"), KeyboardButton(text="📋 Список букетов")],
        [KeyboardButton(text="🧺 Собрать букет"), KeyboardButton(text="💐 Продать букет")],
        [KeyboardButton(text="🗑 Списать букет"), KeyboardButton(text="⬅️ Главное меню")]
    ]
    await message.answer("💐 <b>Букеты</b>\nВыберите действие.", parse_mode="HTML",
                         reply_markup=ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True))

async def bouquet_create_start(message: Message, state: FSMContext):
    if not await require_access(message): return
    await state.clear()
    await state.set_state(Form.bouquet_name)
    await message.answer("Введите название букета:")

async def bouquet_create_name(message: Message, state: FSMContext):
    name = message.text.strip()
    if len(name) < 2 or len(name) > 80:
        await message.answer("Название должно быть от 2 до 80 символов.")
        return
    if bouquet_by_name(name):
        await message.answer("Такой букет уже существует.")
        await state.clear()
        return
    await state.update_data(bouquet_name=name)
    await state.set_state(Form.bouquet_price)
    await message.answer("Укажите цену продажи букета в рублях:")

async def bouquet_create_price(message: Message, state: FSMContext):
    try:
        price = float(message.text.replace(",", ".").strip())
        if price < 0: raise ValueError
    except Exception:
        await message.answer("Введите корректную цену, например 3500.")
        return
    d = await state.get_data()
    with db() as c:
        cur = c.execute("INSERT INTO bouquets(name,sell_price,created_at) VALUES(?,?,?)",
                        (d["bouquet_name"], price, now_local().isoformat(timespec="seconds")))
        bid = cur.lastrowid
    await state.update_data(bouquet_id=bid, components_added=0)
    await state.set_state(Form.bouquet_component)
    await message.answer(
        f"Букет «{esc(d['bouquet_name'])}» создан.\n"
        "Теперь добавьте компоненты по одному в формате:\n<b>Название товара | количество</b>\n"
        "Например: Роза алая | 7\nКогда закончите, отправьте /done.",
        parse_mode="HTML")

async def bouquet_add_component(message: Message, state: FSMContext):
    raw = message.text.strip()
    if "|" not in raw:
        await message.answer("Формат: Название товара | количество. Для завершения — /done.")
        return
    name, qty_raw = [x.strip() for x in raw.rsplit("|", 1)]
    try: qty = parse_positive_int(qty_raw)
    except Exception:
        await message.answer("Количество должно быть целым числом больше нуля.")
        return
    p = product_by_name(name)
    if not p:
        await message.answer("Товар не найден. Сначала добавьте его через «➕ Добавить цветок».")
        return
    d = await state.get_data()
    with db() as c:
        c.execute("""INSERT INTO bouquet_components(bouquet_id,product_id,quantity) VALUES(?,?,?)
                     ON CONFLICT(bouquet_id,product_id) DO UPDATE SET quantity=excluded.quantity""",
                  (d["bouquet_id"], p["id"], qty))
    await state.update_data(components_added=d.get("components_added", 0)+1)
    await message.answer(f"Добавлено: {esc(p['name'])} × {qty}. Можно добавить следующий компонент или отправить /done.")

async def bouquet_create_done(message: Message, state: FSMContext):
    d = await state.get_data()
    with db() as c:
        count = c.execute("SELECT COUNT(*) n FROM bouquet_components WHERE bouquet_id=?", (d.get("bouquet_id"),)).fetchone()["n"]
        if not count:
            c.execute("DELETE FROM bouquets WHERE id=?", (d.get("bouquet_id"),))
            await state.clear()
            await message.answer("Букет удалён: нужно добавить хотя бы один компонент.")
            return
        b = c.execute("SELECT name FROM bouquets WHERE id=?", (d["bouquet_id"],)).fetchone()
    await state.clear()
    await message.answer(f"✅ Рецепт букета «{esc(b['name'])}» сохранён. Теперь его можно собирать.", parse_mode="HTML",
                         reply_markup=kb(message.from_user.id))

async def bouquet_assembly_start(message: Message, state: FSMContext):
    if not await require_access(message): return
    await state.clear()
    rows = bouquet_rows()
    if not rows:
        await message.answer("Сначала создайте букет.")
        return
    await state.set_state(Form.bouquet_assembly)
    await message.answer("Какой букет собрать? Введите название:\n" + "\n".join(f"• {esc(x['name'])}" for x in rows), parse_mode="HTML")

async def bouquet_assembly_name(message: Message, state: FSMContext):
    b = bouquet_by_name(message.text)
    if not b:
        await message.answer("Букет не найден.")
        return
    comps = bouquet_components_text(b["id"])
    if not comps:
        await message.answer("У букета нет состава. Создайте рецепт заново.")
        return
    await state.update_data(bouquet_id=b["id"], bouquet_name=b["name"])
    await state.set_state(Form.bouquet_assembly_qty)
    await message.answer(f"Сколько букетов «{esc(b['name'])}» собрать? Сейчас готово: {b['stock']} шт.", parse_mode="HTML")

async def bouquet_assembly_quantity(message: Message, state: FSMContext):
    try: qty = parse_positive_int(message.text)
    except Exception:
        await message.answer("Введите целое число больше нуля.")
        return
    d = await state.get_data()
    with db() as c:
        comps = c.execute("SELECT bc.product_id,bc.quantity,p.name,p.stock,p.buy_price FROM bouquet_components bc JOIN products p ON p.id=bc.product_id WHERE bc.bouquet_id=?", (d["bouquet_id"],)).fetchall()
        shortage = [f"{x['name']}: нужно {x['quantity']*qty}, есть {x['stock']}" for x in comps if x["stock"] < x["quantity"]*qty]
        if shortage:
            await message.answer("❌ Недостаточно компонентов:\n" + "\n".join(shortage))
            return
        unit_cost = sum(x["quantity"] * x["buy_price"] for x in comps)
        for x in comps:
            c.execute("UPDATE products SET stock=stock-? WHERE id=? AND stock>=?", (x["quantity"]*qty, x["product_id"], x["quantity"]*qty))
        current = c.execute("SELECT stock,stock_cost FROM bouquets WHERE id=?", (d["bouquet_id"],)).fetchone()
        new_stock = current["stock"] + qty
        avg_cost = ((current["stock"] * current["stock_cost"]) + (qty * unit_cost)) / new_stock
        c.execute("UPDATE bouquets SET stock=?,stock_cost=? WHERE id=?", (new_stock, avg_cost, d["bouquet_id"]))
        c.execute("INSERT INTO bouquet_assemblies(bouquet_id,employee_id,quantity,unit_cost,total_cost,created_at) VALUES(?,?,?,?,?,?)",
                  (d["bouquet_id"], message.from_user.id, qty, unit_cost, unit_cost*qty, now_local().isoformat(timespec="seconds")))
    await state.clear()
    await message.answer(f"✅ Собрано: {esc(d['bouquet_name'])} × {qty}\nКомпоненты списаны со склада.\nСебестоимость 1 букета: {money(unit_cost)} ₽\nНа витрине: {bouquet_by_name(d['bouquet_name'])['stock']} шт.",
                         parse_mode="HTML", reply_markup=kb(message.from_user.id))

async def bouquet_sale_start(message: Message, state: FSMContext):
    if not await require_access(message): return
    await state.clear()
    rows = [x for x in bouquet_rows() if x["stock"] > 0]
    if not rows:
        await message.answer("Готовых букетов на витрине нет.")
        return
    await state.set_state(Form.bouquet_sale)
    await message.answer("Какой букет продан? Введите название:\n" + "\n".join(f"• {esc(x['name'])} — {x['stock']} шт." for x in rows), parse_mode="HTML")

async def bouquet_sale_name(message: Message, state: FSMContext):
    b = bouquet_by_name(message.text)
    if not b:
        await message.answer("Букет не найден.")
        return
    await state.update_data(bouquet_id=b["id"], bouquet_name=b["name"], stock=b["stock"])
    await state.set_state(Form.bouquet_sale_qty)
    await message.answer(f"«{esc(b['name'])}» — на витрине {b['stock']} шт. Сколько продано?", parse_mode="HTML")

async def bouquet_sale_quantity(message: Message, state: FSMContext):
    try: qty = parse_positive_int(message.text)
    except Exception:
        await message.answer("Введите целое число больше нуля.")
        return
    d = await state.get_data()
    with db() as c:
        b = c.execute("SELECT * FROM bouquets WHERE id=?", (d["bouquet_id"],)).fetchone()
        if qty > b["stock"]:
            await message.answer(f"Недостаточно готовых букетов: на витрине {b['stock']} шт.")
            return
        unit_cost = b["stock_cost"]
        if unit_cost <= 0:
            # Нулевой закупочный расход допустим, например для бесплатных компонентов.
            unit_cost = 0
        revenue, cost = qty*b["sell_price"], qty*unit_cost
        cur = c.execute("UPDATE bouquets SET stock=stock-? WHERE id=? AND stock>=?", (qty,b["id"],qty))
        if cur.rowcount != 1:
            await message.answer("Остаток изменился. Продажа не проведена.")
            return
        c.execute("""INSERT INTO bouquet_sales(bouquet_id,employee_id,quantity,sell_price,unit_cost,revenue,cost,profit,created_at)
                     VALUES(?,?,?,?,?,?,?,?,?)""",
                  (b["id"],message.from_user.id,qty,b["sell_price"],unit_cost,revenue,cost,revenue-cost,now_local().isoformat(timespec="seconds")))
        stock = b["stock"]-qty
    await state.clear()
    await message.answer(f"💰 Продажа букета записана\n{esc(d['bouquet_name'])}: {qty} шт.\nВыручка: {money(revenue)} ₽\nСебестоимость: {money(cost)} ₽\nПрибыль: {money(revenue-cost)} ₽\nОстаток: {stock} шт.",
                         parse_mode="HTML", reply_markup=kb(message.from_user.id))

async def bouquet_writeoff_start(message: Message, state: FSMContext):
    if not await require_access(message): return
    await state.clear()
    rows = [x for x in bouquet_rows() if x["stock"] > 0]
    if not rows:
        await message.answer("Готовых букетов для списания нет.")
        return
    await state.set_state(Form.bouquet_writeoff)
    await message.answer("Какой букет списать? Введите название:\n" + "\n".join(f"• {esc(x['name'])} — {x['stock']} шт." for x in rows), parse_mode="HTML")

async def bouquet_writeoff_name(message: Message, state: FSMContext):
    b = bouquet_by_name(message.text)
    if not b:
        await message.answer("Букет не найден.")
        return
    await state.update_data(bouquet_id=b["id"], bouquet_name=b["name"], stock=b["stock"])
    await state.set_state(Form.bouquet_writeoff_qty)
    await message.answer(f"«{esc(b['name'])}» — {b['stock']} шт. Сколько списать?", parse_mode="HTML")

async def bouquet_writeoff_quantity(message: Message, state: FSMContext):
    try: qty = parse_positive_int(message.text)
    except Exception:
        await message.answer("Введите целое число больше нуля.")
        return
    d = await state.get_data()
    if qty > d["stock"]:
        await message.answer(f"На витрине только {d['stock']} шт.")
        return
    await state.update_data(quantity=qty)
    await state.set_state(Form.bouquet_writeoff_reason)
    await message.answer("Укажите причину списания (например: завял, потерял товарный вид).")

async def bouquet_writeoff_reason(message: Message, state: FSMContext):
    reason = message.text.strip()
    if len(reason) < 2:
        await message.answer("Укажите причину подробнее.")
        return
    d = await state.get_data()
    with db() as c:
        current = c.execute("SELECT stock_cost FROM bouquets WHERE id=?", (d["bouquet_id"],)).fetchone()
        unit_cost = current["stock_cost"] if current else 0
        cur = c.execute("UPDATE bouquets SET stock=stock-? WHERE id=? AND stock>=?", (d["quantity"],d["bouquet_id"],d["quantity"]))
        if cur.rowcount != 1:
            await message.answer("Остаток изменился, списание не проведено.")
            await state.clear()
            return
        c.execute("INSERT INTO bouquet_writeoffs(bouquet_id,employee_id,quantity,unit_cost,total_cost,reason,created_at) VALUES(?,?,?,?,?,?,?)",
                  (d["bouquet_id"],message.from_user.id,d["quantity"],unit_cost,unit_cost*d["quantity"],reason,now_local().isoformat(timespec="seconds")))
    await state.clear()
    await message.answer(f"🗑 Списание букета записано: {esc(d['bouquet_name'])} −{d['quantity']} шт.\nПричина: {esc(reason)}\nПотеря: {money(unit_cost*d['quantity'])} ₽",
                         parse_mode="HTML", reply_markup=kb(message.from_user.id))

async def daily_report(message: Message):
    if not await require_access(message): return
    day = now_local().date().isoformat()
    with db() as c:
        s = c.execute("SELECT COALESCE(SUM(quantity),0) q, COALESCE(SUM(revenue),0) rev, COALESCE(SUM(cost),0) cost, COALESCE(SUM(profit),0) profit, COUNT(*) n FROM sales WHERE substr(created_at,1,10)=?", (day,)).fetchone()
        w = c.execute("SELECT COALESCE(SUM(quantity),0) q, COUNT(*) n FROM writeoffs WHERE substr(created_at,1,10)=?", (day,)).fetchone()
        moves = c.execute("SELECT COALESCE(SUM(quantity),0) q FROM stock_moves WHERE substr(created_at,1,10)=?", (day,)).fetchone()
        bs = c.execute("SELECT COALESCE(SUM(quantity),0) q, COALESCE(SUM(revenue),0) rev, COALESCE(SUM(cost),0) cost, COALESCE(SUM(profit),0) profit, COUNT(*) n FROM bouquet_sales WHERE substr(created_at,1,10)=?", (day,)).fetchone()
        bw = c.execute("SELECT COALESCE(SUM(quantity),0) q, COALESCE(SUM(total_cost),0) cost, COUNT(*) n FROM bouquet_writeoffs WHERE substr(created_at,1,10)=?", (day,)).fetchone()
    await message.answer(
        f"📊 <b>Отчёт за {day}</b>\n\n"
        f"Продаж: {s['n']} операций / {s['q']} шт.\n"
        f"Выручка: <b>{money(s['rev'])} ₽</b>\nСебестоимость: {money(s['cost'])} ₽\n"
        f"Валовая прибыль: <b>{money(s['profit'])} ₽</b>\n\n"
        f"💐 Продажи букетов: {bs['n']} операций / {bs['q']} шт.\n"
        f"Выручка букетов: <b>{money(bs['rev'])} ₽</b>\n"
        f"Себестоимость букетов: {money(bs['cost'])} ₽\n"
        f"Прибыль от букетов: <b>{money(bs['profit'])} ₽</b>\n"
        f"Списания букетов: {bw['n']} операций / {bw['q']} шт. "
        f"(потери {money(bw['cost'])} ₽)\n\n"
        f"Списаний цветов: {w['n']} операций / {w['q']} шт.\nПриход: {moves['q']} шт.",
        parse_mode="HTML"
    )

async def admin_panel(message: Message):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("Эта функция доступна только администратору.")
        return
    await message.answer("⚙️ <b>Админ-панель EVKALIPT</b>\n\nДобавляйте сотрудников через «👥 Сотрудники».\nПросматривайте операции через «📚 История».\nПолный контроль остатков — «📦 Остатки».", parse_mode="HTML")

async def employees_menu(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("Только для администратора.")
        return
    await state.clear()
    with db() as c:
        rows = c.execute("SELECT user_id,full_name,active FROM employees ORDER BY added_at").fetchall()
    lines = ["👥 <b>Сотрудники</b>"]
    buttons = []
    for r in rows:
        status = "активен" if r['active'] else "отключён"
        lines.append(f"• {esc(r['full_name'])} — <code>{r['user_id']}</code> ({status})")
        if r['user_id'] not in ADMIN_IDS and r['active']:
            buttons.append([
                InlineKeyboardButton(text=f"✏️ {r['full_name']}", callback_data=f"emp_rename:{r['user_id']}"),
                InlineKeyboardButton(text=f"🗑 Удалить", callback_data=f"emp_delete:{r['user_id']}")
            ])
    lines.append("\nЧтобы добавить сотрудника, отправьте его Telegram ID.")
    markup = InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None
    await message.answer("\n".join(lines), parse_mode="HTML", reply_markup=markup)
    await state.set_state(Form.employee_id)

async def employee_rename_callback(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Только для администратора", show_alert=True)
        return
    uid = int(callback.data.split(":", 1)[1])
    with db() as c:
        row = c.execute("SELECT full_name, active FROM employees WHERE user_id=?", (uid,)).fetchone()
    if not row or not row["active"] or uid in ADMIN_IDS:
        await callback.answer("Сотрудник не найден или недоступен", show_alert=True)
        return
    await state.clear()
    await state.update_data(rename_user_id=uid)
    await state.set_state(Form.employee_rename)
    await callback.message.answer(f"Введите новое имя для сотрудника <b>{esc(row['full_name'])}</b>:", parse_mode="HTML")
    await callback.answer()

async def employee_rename_save(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.clear()
        return
    name = message.text.strip()
    if len(name) < 2 or len(name) > 80:
        await message.answer("Имя должно быть от 2 до 80 символов. Попробуйте ещё раз или отправьте /cancel.")
        return
    data = await state.get_data()
    uid = data.get("rename_user_id")
    with db() as c:
        c.execute("UPDATE employees SET full_name=? WHERE user_id=? AND active=1", (name, uid))
    await state.clear()
    await message.answer(f"✅ Имя сотрудника изменено на <b>{esc(name)}</b>.", parse_mode="HTML", reply_markup=kb(message.from_user.id))

async def employee_delete_callback(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Только для администратора", show_alert=True)
        return
    uid = int(callback.data.split(":", 1)[1])
    if uid in ADMIN_IDS:
        await callback.answer("Нельзя удалить доступ администратора", show_alert=True)
        return
    with db() as c:
        row = c.execute("SELECT full_name FROM employees WHERE user_id=? AND active=1", (uid,)).fetchone()
        if row:
            c.execute("UPDATE employees SET active=0 WHERE user_id=?", (uid,))
    if not row:
        await callback.answer("Сотрудник уже отключён или не найден", show_alert=True)
        return
    await callback.message.answer(f"🗑 Сотрудник <b>{esc(row['full_name'])}</b> отключён. История его операций сохранена.", parse_mode="HTML")
    await callback.answer("Доступ отключён")

async def employee_id(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.clear()
        return
    try: uid = int(message.text.strip())
    except Exception:
        await message.answer("Нужен числовой Telegram ID. Чтобы отменить, отправьте /cancel.")
        return
    if uid <= 0:
        await message.answer("ID должен быть положительным числом.")
        return
    await state.update_data(user_id=uid)
    await state.set_state(Form.employee_name)
    await message.answer("Введите имя сотрудника для журнала.")

async def employee_name(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.clear()
        return
    name = message.text.strip()
    if len(name) < 2 or len(name) > 80:
        await message.answer("Введите имя от 2 до 80 символов.")
        return
    d = await state.get_data()
    with db() as c:
        c.execute("INSERT INTO employees(user_id,full_name,active,added_at) VALUES(?,?,1,?) "
                  "ON CONFLICT(user_id) DO UPDATE SET full_name=excluded.full_name, active=1",
                  (d["user_id"], name, now_local().isoformat(timespec="seconds")))
    await state.clear()
    await message.answer(f"✅ Сотрудник {esc(name)} добавлен.\nПусть он откроет бота и отправит /start.", parse_mode="HTML", reply_markup=kb(message.from_user.id))

async def history(message: Message):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("Только для администратора.")
        return
    with db() as c:
        sales = c.execute("""SELECT s.*,p.name,e.full_name FROM sales s JOIN products p ON p.id=s.product_id
                            LEFT JOIN employees e ON e.user_id=s.employee_id ORDER BY s.id DESC LIMIT 10""").fetchall()
        writes = c.execute("""SELECT w.*,p.name,e.full_name FROM writeoffs w JOIN products p ON p.id=w.product_id
                             LEFT JOIN employees e ON e.user_id=w.employee_id ORDER BY w.id DESC LIMIT 10""").fetchall()
    lines = ["📚 <b>Последние операции</b>", "\n<b>Продажи:</b>"]
    if sales:
        for x in sales:
            lines.append(f"• {x['created_at'][5:16]} — {esc(x['name'])}, {x['quantity']} шт., {money(x['revenue'])} ₽ — {esc(x['full_name'] or str(x['employee_id']))}")
    else: lines.append("Пока нет продаж.")
    lines.append("\n<b>Списания:</b>")
    if writes:
        for x in writes:
            lines.append(f"• {x['created_at'][5:16]} — {esc(x['name'])}, {x['quantity']} шт. — {esc(x['reason'])} ({esc(x['full_name'] or str(x['employee_id']))})")
    else: lines.append("Пока нет списаний.")
    await message.answer("\n".join(lines), parse_mode="HTML")

async def cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Действие отменено.", reply_markup=kb(message.from_user.id))

async def main():
    init_db()
    bot = Bot(TOKEN)
    dp = Dispatcher(storage=MemoryStorage())

    dp.message.register(start, CommandStart())
    dp.message.register(cmd_id, Command("id"))
    dp.message.register(cancel, Command("cancel"))

    dp.message.register(inventory, F.text == "📦 Остатки")
    dp.message.register(add_product_start, F.text == "➕ Добавить цветок")
    dp.message.register(restock_start, F.text == "📥 Приход")
    dp.message.register(writeoff_start, F.text == "🗑 Списание")
    dp.message.register(sale_start, F.text == "💰 Продажа")
    dp.message.register(daily_report, F.text == "📊 Отчёт за день")
    dp.message.register(employees_menu, F.text == "👥 Сотрудники")
    dp.message.register(history, F.text == "📚 История")
    dp.message.register(admin_panel, F.text == "⚙️ Админ-панель")
    dp.message.register(bouquets_menu, F.text == "💐 Букеты")
    dp.message.register(bouquet_create_start, F.text == "➕ Создать букет")
    dp.message.register(bouquet_list_handler, F.text == "📋 Список букетов")
    dp.message.register(bouquet_assembly_start, F.text == "🧺 Собрать букет")
    dp.message.register(bouquet_sale_start, F.text == "💐 Продать букет")
    dp.message.register(bouquet_writeoff_start, F.text == "🗑 Списать букет")
    dp.message.register(main_menu, F.text == "⬅️ Главное меню")

    dp.message.register(add_product_name, Form.product_name)
    dp.message.register(add_product_stock, Form.product_stock)
    dp.message.register(add_product_buy, Form.product_buy)
    dp.message.register(add_product_sell, Form.product_sell)
    dp.message.register(restock_product, Form.restock_product)
    dp.message.register(restock_qty, Form.restock_qty)
    dp.message.register(writeoff_product, Form.writeoff_product)
    dp.message.register(writeoff_qty, Form.writeoff_qty)
    dp.message.register(writeoff_reason, Form.writeoff_reason)
    dp.message.register(sale_product, Form.sale_product)
    dp.message.register(sale_qty, Form.sale_qty)
    dp.message.register(employee_id, Form.employee_id)
    dp.message.register(employee_name, Form.employee_name)
    dp.message.register(employee_rename_save, Form.employee_rename)
    dp.message.register(bouquet_create_name, Form.bouquet_name)
    dp.message.register(bouquet_create_price, Form.bouquet_price)
    dp.message.register(bouquet_create_done, Command("done"))
    dp.message.register(bouquet_add_component, Form.bouquet_component)
    dp.message.register(bouquet_assembly_name, Form.bouquet_assembly)
    dp.message.register(bouquet_assembly_quantity, Form.bouquet_assembly_qty)
    dp.message.register(bouquet_sale_name, Form.bouquet_sale)
    dp.message.register(bouquet_sale_quantity, Form.bouquet_sale_qty)
    dp.message.register(bouquet_writeoff_name, Form.bouquet_writeoff)
    dp.message.register(bouquet_writeoff_quantity, Form.bouquet_writeoff_qty)
    dp.message.register(bouquet_writeoff_reason, Form.bouquet_writeoff_reason)
    dp.callback_query.register(employee_rename_callback, F.data.startswith("emp_rename:"))
    dp.callback_query.register(employee_delete_callback, F.data.startswith("emp_delete:"))

    log.info("EVKALIPT bot started")
    await dp.start_polling(bot)

if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
