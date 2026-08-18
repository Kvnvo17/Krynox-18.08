import logging
import asyncio
import sqlite3
import uuid
import json
import os
from datetime import datetime, timedelta
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder
from flask import Flask
from threading import Thread

TOKEN = "8743018547:AAHQnIkRFeYKddN-KCGY8u8w61JNE-nEqso"
BOSH_ADMIN = 5694315751

app = Flask('')

@app.route('/')
def home():
    return "Bot ishlayapti!"

def run_flask():
    port = int(os.getenv("FLASK_PORT", 3000))
    app.run(host='0.0.0.0', port=port)

Thread(target=run_flask, daemon=True).start()

logging.basicConfig(level=logging.INFO)

if not TOKEN:
    print("❌ TELEGRAM_BOT_TOKEN topilmadi! Bot ishga tushmaydi.")

bot = Bot(token=TOKEN) if TOKEN else None
dp = Dispatcher(storage=MemoryStorage())

conn = sqlite3.connect("donat_bot_v3.db", check_same_thread=False)
cursor = conn.cursor()

cursor.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT, status TEXT DEFAULT 'active', total_orders INTEGER DEFAULT 0, last_seen TEXT)")
cursor.execute("CREATE TABLE IF NOT EXISTS admin_levels (user_id INTEGER PRIMARY KEY, level INTEGER)")
cursor.execute("CREATE TABLE IF NOT EXISTS categories (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE)")
cursor.execute("CREATE TABLE IF NOT EXISTS products (id INTEGER PRIMARY KEY AUTOINCREMENT, category_id INTEGER, photo_id TEXT DEFAULT NULL, description TEXT)")
cursor.execute("CREATE TABLE IF NOT EXISTS product_archive (id INTEGER PRIMARY KEY AUTOINCREMENT, category_id INTEGER, description TEXT, archived_at TEXT)")
cursor.execute("CREATE TABLE IF NOT EXISTS promocodes (code TEXT PRIMARY KEY, game TEXT, max_uses INTEGER, used_count INTEGER DEFAULT 0)")
cursor.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, val_text TEXT, val_photo TEXT)")
cursor.execute("CREATE TABLE IF NOT EXISTS channels (id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id TEXT UNIQUE, title TEXT)")
cursor.execute("CREATE TABLE IF NOT EXISTS order_messages (order_id TEXT PRIMARY KEY, messages TEXT, status TEXT DEFAULT 'pending', user_id INTEGER, details TEXT, created_at TEXT)")
cursor.execute("CREATE TABLE IF NOT EXISTS ratings (order_id TEXT PRIMARY KEY, user_id INTEGER, rating INTEGER)")
cursor.execute("CREATE TABLE IF NOT EXISTS pending_actions (user_id INTEGER PRIMARY KEY, action TEXT, order_id TEXT)")
conn.commit()

# Eski bazalarni yangilash uchun (ustunlar allaqachon bo'lsa xato bermaydi)
for alter_sql in [
    "ALTER TABLE users ADD COLUMN last_seen TEXT",
    "ALTER TABLE users ADD COLUMN notified_inactive TEXT DEFAULT NULL",
    "ALTER TABLE order_messages ADD COLUMN details TEXT",
    "ALTER TABLE order_messages ADD COLUMN created_at TEXT",
]:
    try:
        cursor.execute(alter_sql)
        conn.commit()
    except sqlite3.OperationalError:
        pass

cursor.execute("INSERT OR IGNORE INTO settings VALUES ('card_info', '8600 0000 0000 0000\nEshmatov Toshmat', NULL)")
cursor.execute("INSERT OR IGNORE INTO settings VALUES ('qayerdan', 'Kanalimizga a''zo bo''ling!', NULL)")
cursor.execute("INSERT OR IGNORE INTO settings VALUES ('murojaat', 'Aloqa uchun ish vaqti: 09:00 - 22:00\nAdmin: @username', NULL)")
conn.commit()


# ---------------------------------------------------------------------------
# Yordamchi funksiyalar
# ---------------------------------------------------------------------------

def get_admin_level(user_id):
    if user_id == BOSH_ADMIN:
        return 1
    cursor.execute("SELECT level FROM admin_levels WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    return row[0] if row else 0

async def get_all_admins():
    cursor.execute("SELECT user_id FROM admin_levels")
    return [BOSH_ADMIN] + [r[0] for r in cursor.fetchall()]

async def check_subscription(user_id):
    cursor.execute("SELECT channel_id FROM channels")
    channels = cursor.fetchall()
    for ch in channels:
        try:
            member = await bot.get_chat_member(ch[0], user_id)
            if member.status in ["left", "kicked"]:
                return False, ch[0]
        except Exception as e:
            logging.warning(f"Obuna tekshirishda xato ({ch[0]}): {e}")
    return True, None

def update_last_seen(user_id):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute("UPDATE users SET last_seen = ?, notified_inactive = NULL WHERE id = ?", (now, user_id))
    conn.commit()

def set_pending(user_id, action, order_id):
    cursor.execute("INSERT OR REPLACE INTO pending_actions (user_id, action, order_id) VALUES (?, ?, ?)", (user_id, action, order_id))
    conn.commit()

def get_pending(user_id):
    cursor.execute("SELECT action, order_id FROM pending_actions WHERE user_id = ?", (user_id,))
    return cursor.fetchone()

def clear_pending(user_id):
    cursor.execute("DELETE FROM pending_actions WHERE user_id = ?", (user_id,))
    conn.commit()

def build_products_list_text(cat_name, items):
    """items: [(id_or_0, description), ...] — bitta postda ko'rsatiladigan ro'yxat matni."""
    text = f"🛍 *{cat_name}*\n\n"
    if not items:
        text += "Hozircha tarif yo'q."
        return text
    for i, it in enumerate(items, 1):
        desc = it[1]
        text += f"{i}. {desc}\n"
    return text

async def render_cat_manage(target_message, cat_id):
    """Admin uchun kategoriya tariflarini boshqarish (tahrirlash/o'chirish) ko'rinishi."""
    cursor.execute("SELECT name FROM categories WHERE id = ?", (cat_id,))
    row = cursor.fetchone()
    cat_name = row[0] if row else "Do'kon"
    cursor.execute("SELECT id, description FROM products WHERE category_id = ? ORDER BY id", (cat_id,))
    products = cursor.fetchall()
    text = build_products_list_text(cat_name, products)
    builder = InlineKeyboardBuilder()
    for i, p in enumerate(products, 1):
        builder.button(text=f"✏️ {i}", callback_data=f"padm_edit_{p[0]}")
        builder.button(text=f"🗑 {i}", callback_data=f"padm_del_{p[0]}_{cat_id}")
    builder.button(text="➕ Yangi tarif qo'shish", callback_data=f"add_post_{cat_id}")
    builder.button(text="🗄 Arxiv", callback_data=f"padm_archive_{cat_id}")
    builder.adjust(2)
    await target_message.answer(text, reply_markup=builder.as_markup(), parse_mode="Markdown")


class BuilderStates(StatesGroup):
    add_category = State()
    building_tarif = State()

class AdminStates(StatesGroup):
    add_admin_id = State()
    add_admin_level = State()
    remove_admin_id = State()
    change_card = State()
    change_qayerdan = State()
    change_murojaat = State()
    add_promo_game = State()
    add_promo_code = State()
    add_promo_limit = State()
    ban_user = State()
    ban_reason = State()
    unban_user = State()
    search_user = State()
    search_username = State()
    broadcast_msg = State()
    add_channel = State()
    edit_category_name = State()
    send_msg_to_user = State()
    edit_tarif_text = State()
    search_order = State()

class UserStates(StatesGroup):
    wait_for_player_id = State()
    wait_for_receipt = State()
    wait_for_promo = State()
    wait_for_promo_id = State()
    wait_for_confirm = State()
    wait_for_extra_msg = State()
    wait_for_rating = State()

@dp.message.middleware()
async def check_ban_middleware(handler, event: types.Message, data: dict):
    cursor.execute("SELECT status FROM users WHERE id = ?", (event.from_user.id,))
    row = cursor.fetchone()
    if row and row[0] == 'banned':
        await event.answer("❌ Siz botdan bloklangansiz!")
        return
    update_last_seen(event.from_user.id)
    return await handler(event, data)

def get_main_menu(user_id):
    builder = ReplyKeyboardBuilder()
    builder.button(text="🛍 Do'konlar va Narxlar")
    builder.button(text="🎟 Promokod")
    builder.button(text="✍️ Adminga murojaat")
    builder.button(text="📜 Buyurtma tarixi")
    builder.button(text="🏆 Top donaterlar")
    if get_admin_level(user_id) in [1, 2, 3]:
        builder.button(text="👑 Admin Panel")
    builder.adjust(2)
    return builder.as_markup(resize_keyboard=True)

def get_admin_menu(user_id):
    lvl = get_admin_level(user_id)
    builder = InlineKeyboardBuilder()
    if lvl == 1:
        builder.button(text="👥 Adminlarni Boshqarish", callback_data="adm_manage_admins")
        builder.button(text="📡 Majburiy Obuna", callback_data="adm_channels")
        builder.button(text="🔍 Username bo'yicha ID topish", callback_data="adm_find_username")
    if lvl in [1, 2]:
        builder.button(text="💳 Karta Sozlamalari", callback_data="adm_card_set")
        builder.button(text="📝 Qayerdan olaman tahriri", callback_data="adm_qayerdan_set")
        builder.button(text="✍️ Murojaat matni tahriri", callback_data="adm_murojaat_set")
        builder.button(text="🎟 Promokod Qo'shish", callback_data="adm_add_promo")
        builder.button(text="✉️ Rassilka", callback_data="adm_broadcast")
        builder.button(text="📊 Statistika", callback_data="adm_stats")
        builder.button(text="🔍 Foydalanuvchi Qidirish", callback_data="adm_search")
    if lvl in [1, 2, 3]:
        builder.button(text="🔎 Orderni Qidirish", callback_data="adm_order_search")
    if lvl in [1, 2, 3]:
        builder.button(text="🚫 Ban", callback_data="adm_ban")
        builder.button(text="🟢 Unban", callback_data="adm_unban")
    builder.adjust(1)
    return builder.as_markup()

@dp.message(Command("start"))
async def start_cmd(message: types.Message):
    user_id = message.from_user.id
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute("INSERT OR IGNORE INTO users (id, username, last_seen) VALUES (?, ?, ?)", (user_id, message.from_user.username, now))
    cursor.execute("UPDATE users SET username = ?, last_seen = ? WHERE id = ?", (message.from_user.username, now, user_id))
    conn.commit()
    lvl = get_admin_level(user_id)
    role = "Bosh Admin 👑" if lvl == 1 else ("Asosiy Admin 🥈" if lvl == 2 else ("Moderator 🥉" if lvl == 3 else "Player 🎮"))
    await message.answer(f"👋 Xush kelibsiz!\n\nDarajangiz: *{role}*", reply_markup=get_main_menu(user_id), parse_mode="Markdown")

@dp.callback_query(F.data == "adm_channels")
async def adm_channels(call: types.CallbackQuery):
    if get_admin_level(call.from_user.id) != 1: return
    cursor.execute("SELECT id, channel_id, title FROM channels")
    channels = cursor.fetchall()
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Kanal qo'shish", callback_data="adm_add_channel")
    for ch in channels:
        builder.button(text=f"🗑 {ch[2]} o'chirish", callback_data=f"adm_del_channel_{ch[0]}")
    builder.adjust(1)
    text = "📡 Majburiy obuna kanallari:\n\n"
    if not channels:
        text += "Hozircha kanal yo'q."
    else:
        for ch in channels:
            text += f"• {ch[2]} — `{ch[1]}`\n"
    await call.message.answer(text, reply_markup=builder.as_markup(), parse_mode="Markdown")

@dp.callback_query(F.data == "adm_add_channel")
async def adm_add_channel_start(call: types.CallbackQuery, state: FSMContext):
    await call.message.answer("📡 Kanal yoki guruh ID sini yuboring:\nMasalan: @kanalim yoki -1001234567890\n\n⚠️ Bot kanalga admin qilingan bo'lishi kerak!")
    await state.set_state(AdminStates.add_channel)

@dp.message(AdminStates.add_channel)
async def adm_add_channel_finish(message: types.Message, state: FSMContext):
    channel_id = message.text.strip()
    try:
        chat = await bot.get_chat(channel_id)
        cursor.execute("INSERT OR IGNORE INTO channels (channel_id, title) VALUES (?, ?)", (channel_id, chat.title))
        conn.commit()
        await message.answer(f"✅ '{chat.title}' kanali qo'shildi!")
    except Exception as e:
        logging.error(f"Kanal qo'shishda xato: {e}")
        await message.answer("❌ Kanal topilmadi! Bot kanalga admin qilinganmi?")
    await state.clear()

@dp.callback_query(F.data.startswith("adm_del_channel_"))
async def adm_del_channel(call: types.CallbackQuery):
    if get_admin_level(call.from_user.id) != 1: return
    ch_id = int(call.data.split("_")[3])
    cursor.execute("DELETE FROM channels WHERE id = ?", (ch_id,))
    conn.commit()
    await call.message.answer("🗑 Kanal o'chirildi.")

@dp.callback_query(F.data == "check_sub")
async def check_sub(call: types.CallbackQuery):
    subscribed, channel = await check_subscription(call.from_user.id)
    if subscribed:
        await call.message.answer("✅ Rahmat! Endi botdan foydalanishingiz mumkin.", reply_markup=get_main_menu(call.from_user.id))
    else:
        await call.answer("❌ Hali a'zo bo'lmadingiz!", show_alert=True)

@dp.callback_query(F.data == "adm_find_username")
async def find_username_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) != 1: return
    await call.message.answer("🔍 Username kiriting (@username):")
    await state.set_state(AdminStates.search_username)

@dp.message(AdminStates.search_username)
async def find_username_finish(message: types.Message, state: FSMContext):
    username = message.text.strip().replace("@", "")
    cursor.execute("SELECT id, username, status, total_orders FROM users WHERE username = ?", (username,))
    row = cursor.fetchone()
    if row:
        await message.answer(f"✅ Topildi!\n\n🆔 ID: `{row[0]}`\n👤 Username: @{row[1]}\n⚙️ Holat: {row[2]}\n📈 Xaridlar: {row[3]} ta", parse_mode="Markdown")
    else:
        await message.answer("❌ Topilmadi. Foydalanuvchi /start bosmagandir.")
    await state.clear()

@dp.callback_query(F.data == "adm_manage_admins")
async def manage_admins(call: types.CallbackQuery):
    if get_admin_level(call.from_user.id) != 1: return
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Admin Qo'shish", callback_data="adm_add_new")
    builder.button(text="➖ Adminni O'chirish", callback_data="adm_del")
    builder.button(text="📋 Adminlar Ro'yxati", callback_data="adm_list")
    builder.adjust(1)
    await call.message.answer("👥 Adminlarni boshqarish:", reply_markup=builder.as_markup())

@dp.callback_query(F.data == "adm_add_new")
async def add_admin_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) != 1: return
    await call.message.answer("🔢 Yangi adminning Telegram ID sini yozing:")
    await state.set_state(AdminStates.add_admin_id)

@dp.message(AdminStates.add_admin_id)
async def add_admin_id_handler(message: types.Message, state: FSMContext):
    try:
        target_id = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Faqat raqam (Telegram ID) kiriting!")
        return
    await state.update_data(target_adm_id=target_id)
    builder = InlineKeyboardBuilder()
    builder.button(text="2-daraja (Asosiy Admin)", callback_data="set_lvl_2")
    builder.button(text="3-daraja (Moderator/Kassir)", callback_data="set_lvl_3")
    builder.adjust(1)
    await message.answer("Daraja tanlang:", reply_markup=builder.as_markup())
    await state.set_state(AdminStates.add_admin_level)

@dp.callback_query(AdminStates.add_admin_level, F.data.startswith("set_lvl_"))
async def add_admin_finish(call: types.CallbackQuery, state: FSMContext):
    lvl = int(call.data.split("_")[2])
    data = await state.get_data()
    cursor.execute("INSERT OR REPLACE INTO admin_levels (user_id, level) VALUES (?, ?)", (data['target_adm_id'], lvl))
    conn.commit()
    await call.message.answer("✅ Admin tayinlandi!")
    await state.clear()

@dp.callback_query(F.data == "adm_del")
async def del_admin_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) != 1: return
    await call.message.answer("🔢 O'chiriladigan admin ID sini kiriting:")
    await state.set_state(AdminStates.remove_admin_id)

@dp.message(AdminStates.remove_admin_id)
async def del_admin_finish(message: types.Message, state: FSMContext):
    try:
        target_id = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Faqat raqam kiriting!")
        return
    cursor.execute("DELETE FROM admin_levels WHERE user_id = ?", (target_id,))
    conn.commit()
    await message.answer("🗑 Admin o'chirildi.")
    await state.clear()

@dp.callback_query(F.data == "adm_list")
async def list_admins(call: types.CallbackQuery):
    cursor.execute("SELECT user_id, level FROM admin_levels")
    text = f"👑 Bosh Admin: `{BOSH_ADMIN}`\n\n"
    rows = cursor.fetchall()
    if not rows:
        text += "Boshqa adminlar yo'q."
    for r in rows:
        role = "Asosiy Admin (2)" if r[1] == 2 else "Moderator (3)"
        text += f"👤 ID: `{r[0]}` — {role}\n"
    await call.message.answer(text, parse_mode="Markdown")

@dp.callback_query(F.data == "adm_card_set")
async def change_card_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    await call.message.answer("💳 Yangi karta raqami va egasining ismini kiriting:")
    await state.set_state(AdminStates.change_card)

@dp.message(AdminStates.change_card)
async def change_card_finish(message: types.Message, state: FSMContext):
    cursor.execute("UPDATE settings SET val_text = ? WHERE key = 'card_info'", (message.text.strip(),))
    conn.commit()
    await message.answer("✅ Karta yangilandi!")
    await state.clear()

@dp.callback_query(F.data == "adm_qayerdan_set")
async def change_q_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    await call.message.answer("📝 Yangi postni (rasm yoki matn) yuboring:")
    await state.set_state(AdminStates.change_qayerdan)

@dp.message(AdminStates.change_qayerdan)
async def change_q_finish(message: types.Message, state: FSMContext):
    p_id = message.photo[-1].file_id if message.photo else None
    desc = message.caption if message.photo else message.text
    cursor.execute("UPDATE settings SET val_text = ?, val_photo = ? WHERE key = 'qayerdan'", (desc, p_id))
    conn.commit()
    await message.answer("✅ Post yangilandi!")
    await state.clear()

@dp.callback_query(F.data == "adm_murojaat_set")
async def change_m_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    await call.message.answer("✍️ Yangi murojaat matnini kiriting:")
    await state.set_state(AdminStates.change_murojaat)

@dp.message(AdminStates.change_murojaat)
async def change_m_finish(message: types.Message, state: FSMContext):
    cursor.execute("UPDATE settings SET val_text = ? WHERE key = 'murojaat'", (message.text.strip(),))
    conn.commit()
    await message.answer("✅ Murojaat matni yangilandi!")
    await state.clear()

@dp.message(F.text == "🛍 Do'konlar va Narxlar")
async def show_games(message: types.Message):
    subscribed, channel = await check_subscription(message.from_user.id)
    if not subscribed:
        builder = InlineKeyboardBuilder()
        builder.button(text="✅ A'zo bo'ldim", callback_data="check_sub")
        await message.answer(f"❌ Botdan foydalanish uchun avval kanalga a'zo bo'ling:\n{channel}", reply_markup=builder.as_markup())
        return
    cursor.execute("SELECT id, name FROM categories")
    cats = cursor.fetchall()
    builder = InlineKeyboardBuilder()
    lvl = get_admin_level(message.from_user.id)
    for c in cats:
        if lvl in [1, 2]:
            builder.button(text=f"⚙️ {c[1]}", callback_data=f"adm_cat_manage_{c[0]}")
        else:
            builder.button(text=c[1], callback_data=f"v_cat_{c[0]}")
    if lvl in [1, 2]:
        builder.button(text="➕ Yangi Do'kon Qo'shish", callback_data="add_new_cat")
    builder.adjust(2)
    await message.answer("🛍 Do'konni tanlang:", reply_markup=builder.as_markup())

@dp.callback_query(F.data == "add_new_cat")
async def add_new_cat_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    await call.message.answer("📝 Yangi do'kon nomini kiriting:")
    await state.set_state(BuilderStates.add_category)

@dp.message(BuilderStates.add_category)
async def add_new_cat_finish(message: types.Message, state: FSMContext):
    name = message.text.strip()
    try:
        cursor.execute("INSERT INTO categories (name) VALUES (?)", (name,))
        conn.commit()
        await message.answer(f"✅ '{name}' do'koni qo'shildi!")
    except sqlite3.IntegrityError:
        await message.answer("❌ Bu nomdagi do'kon allaqachon mavjud!")
    await state.clear()

@dp.callback_query(F.data.startswith("adm_cat_del_"))
async def adm_cat_delete(call: types.CallbackQuery):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    cat_id = int(call.data.split("_")[3])
    cursor.execute("DELETE FROM categories WHERE id = ?", (cat_id,))
    cursor.execute("DELETE FROM products WHERE category_id = ?", (cat_id,))
    conn.commit()
    await call.answer("🗑 Do'kon va uning barcha tariflari o'chirildi!", show_alert=True)
    await call.message.delete()

@dp.callback_query(F.data.startswith("adm_cat_edit_"))
async def adm_cat_edit_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    cat_id = int(call.data.split("_")[3])
    await state.update_data(edit_cat_id=cat_id)
    await call.message.answer("📝 Ushbu do'kon uchun yangi nom kiriting:")
    await state.set_state(AdminStates.edit_category_name)

@dp.message(AdminStates.edit_category_name)
async def adm_cat_edit_finish(message: types.Message, state: FSMContext):
    new_name = message.text.strip()
    data = await state.get_data()
    cat_id = data['edit_cat_id']
    try:
        cursor.execute("UPDATE categories SET name = ? WHERE id = ?", (new_name, cat_id))
        conn.commit()
        await message.answer(f"✅ Do'kon nomi *{new_name}* ga o'zgartirildi!", parse_mode="Markdown")
    except sqlite3.IntegrityError:
        await message.answer("❌ Xatolik! Bu nom mavjud bo'lishi mumkin.")
    await state.clear()

# ---------------------------------------------------------------------------
# Foydalanuvchi uchun: tariflarni bitta post ichida ro'yxat + raqamli tugmalar
# ---------------------------------------------------------------------------

@dp.callback_query(F.data.startswith("v_cat_"))
async def view_category(call: types.CallbackQuery):
    cat_id = int(call.data.split("_")[2])
    cursor.execute("SELECT name FROM categories WHERE id = ?", (cat_id,))
    cat_row = cursor.fetchone()
    cat_name = cat_row[0] if cat_row else "Do'kon"
    cursor.execute("SELECT id, description FROM products WHERE category_id = ? ORDER BY id", (cat_id,))
    products = cursor.fetchall()
    text = build_products_list_text(cat_name, products)
    if not products:
        await call.message.answer(text, parse_mode="Markdown")
        return
    builder = InlineKeyboardBuilder()
    for i, p in enumerate(products, 1):
        builder.button(text=str(i), callback_data=f"b_prod_{p[0]}")
    builder.adjust(5)
    await call.message.answer(text, reply_markup=builder.as_markup(), parse_mode="Markdown")

# ---------------------------------------------------------------------------
# Admin uchun: tariflarni boshqarish (tahrirlash / o'chirish / arxiv)
# ---------------------------------------------------------------------------

@dp.callback_query(F.data.startswith("adm_cat_manage_"))
async def adm_cat_manage(call: types.CallbackQuery):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    cat_id = int(call.data.split("_")[3])
    await render_cat_manage(call.message, cat_id)

@dp.callback_query(F.data.startswith("padm_edit_"))
async def padm_edit_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    prod_id = int(call.data.split("_")[2])
    await state.update_data(edit_prod_id=prod_id)
    await call.message.answer("✏️ Yangi matnni yozing (masalan: 100 almaz — 12000):")
    await state.set_state(AdminStates.edit_tarif_text)

@dp.message(AdminStates.edit_tarif_text)
async def padm_edit_finish(message: types.Message, state: FSMContext):
    data = await state.get_data()
    prod_id = data.get('edit_prod_id')
    cursor.execute("SELECT category_id, description FROM products WHERE id = ?", (prod_id,))
    row = cursor.fetchone()
    if not row:
        await message.answer("❌ Bu tarif topilmadi (o'chirilgan bo'lishi mumkin).")
        await state.clear()
        return
    cat_id, old_desc = row
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute("INSERT INTO product_archive (category_id, description, archived_at) VALUES (?, ?, ?)", (cat_id, old_desc, now))
    cursor.execute("UPDATE products SET description = ? WHERE id = ?", (message.text.strip(), prod_id))
    conn.commit()
    await message.answer("✅ Tarif yangilandi! Eski versiyasi arxivga saqlandi.")
    await render_cat_manage(message, cat_id)
    await state.clear()

@dp.callback_query(F.data.startswith("padm_del_"))
async def padm_del(call: types.CallbackQuery):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    parts = call.data.split("_")
    prod_id = int(parts[2])
    cat_id = int(parts[3])
    cursor.execute("SELECT description FROM products WHERE id = ?", (prod_id,))
    row = cursor.fetchone()
    if row:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cursor.execute("INSERT INTO product_archive (category_id, description, archived_at) VALUES (?, ?, ?)", (cat_id, row[0], now))
        cursor.execute("DELETE FROM products WHERE id = ?", (prod_id,))
        conn.commit()
    await call.answer("🗑 Arxivga ko'chirildi.")
    await render_cat_manage(call.message, cat_id)

@dp.callback_query(F.data.startswith("padm_archive_"))
async def padm_archive_view(call: types.CallbackQuery):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    cat_id = int(call.data.split("_")[2])
    cursor.execute("SELECT id, description, archived_at FROM product_archive WHERE category_id = ? ORDER BY id DESC LIMIT 20", (cat_id,))
    rows = cursor.fetchall()
    if not rows:
        await call.message.answer("🗄 Arxiv bo'sh.")
        return
    text = "🗄 *Arxiv (oxirgi 20 ta):*\n\n"
    builder = InlineKeyboardBuilder()
    for i, r in enumerate(rows, 1):
        text += f"{i}. {r[1]}  _({r[2]})_\n"
        builder.button(text=f"🔄 {i}", callback_data=f"padm_restore_{r[0]}_{cat_id}")
    builder.adjust(3)
    await call.message.answer(text, reply_markup=builder.as_markup(), parse_mode="Markdown")

@dp.callback_query(F.data.startswith("padm_restore_"))
async def padm_restore(call: types.CallbackQuery):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    parts = call.data.split("_")
    archive_id = int(parts[2])
    cat_id = int(parts[3])
    cursor.execute("SELECT description FROM product_archive WHERE id = ?", (archive_id,))
    row = cursor.fetchone()
    if row:
        cursor.execute("INSERT INTO products (category_id, photo_id, description) VALUES (?, NULL, ?)", (cat_id, row[0]))
        cursor.execute("DELETE FROM product_archive WHERE id = ?", (archive_id,))
        conn.commit()
        await call.answer("✅ Tarif tiklandi!", show_alert=True)
    else:
        await call.answer("❌ Topilmadi.", show_alert=True)
    await render_cat_manage(call.message, cat_id)

# ---------------------------------------------------------------------------
# Tarif qo'shish: bitta post ichida ketma-ket qo'shib borish
# ---------------------------------------------------------------------------

@dp.callback_query(F.data.startswith("add_post_"))
async def add_post_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    cat_id = int(call.data.split("_")[2])
    await state.update_data(build_cat_id=cat_id, build_items=[], build_msg_id=None, build_chat_id=None)
    await call.message.answer("📝 1-tarif nomi va narxini yozing (masalan: 100 almaz — 11000):")
    await state.set_state(BuilderStates.building_tarif)

@dp.message(BuilderStates.building_tarif)
async def building_tarif_handler(message: types.Message, state: FSMContext):
    data = await state.get_data()
    items = data.get('build_items', [])
    items.append(message.text.strip())
    cat_id = data.get('build_cat_id')
    cursor.execute("SELECT name FROM categories WHERE id = ?", (cat_id,))
    row = cursor.fetchone()
    cat_name = row[0] if row else "Do'kon"
    text = build_products_list_text(cat_name, [(0, it) for it in items])

    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Yana qo'shish", callback_data="build_add")
    builder.button(text="🗑 Oxirgisini o'chirish", callback_data="build_undo")
    builder.button(text="✅ Tugatish", callback_data="build_finish")
    builder.adjust(1)

    build_msg_id = data.get('build_msg_id')
    build_chat_id = data.get('build_chat_id')
    if build_msg_id:
        try:
            await bot.edit_message_text(text, chat_id=build_chat_id, message_id=build_msg_id, reply_markup=builder.as_markup(), parse_mode="Markdown")
        except Exception as e:
            logging.error(f"Post tahrirlashda xato: {e}")
    else:
        sent = await message.answer(text, reply_markup=builder.as_markup(), parse_mode="Markdown")
        await state.update_data(build_msg_id=sent.message_id, build_chat_id=sent.chat.id)

    await state.update_data(build_items=items)
    await state.set_state(None)

@dp.callback_query(F.data == "build_add")
async def build_add(call: types.CallbackQuery, state: FSMContext):
    await call.message.answer("📝 Keyingi tarif nomi va narxini yozing:")
    await state.set_state(BuilderStates.building_tarif)

@dp.callback_query(F.data == "build_undo")
async def build_undo(call: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    items = data.get('build_items', [])
    if items:
        items.pop()
    await state.update_data(build_items=items)

    cat_id = data.get('build_cat_id')
    cursor.execute("SELECT name FROM categories WHERE id = ?", (cat_id,))
    row = cursor.fetchone()
    cat_name = row[0] if row else "Do'kon"
    text = build_products_list_text(cat_name, [(0, it) for it in items])

    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Yana qo'shish", callback_data="build_add")
    if items:
        builder.button(text="🗑 Oxirgisini o'chirish", callback_data="build_undo")
    builder.button(text="✅ Tugatish", callback_data="build_finish")
    builder.adjust(1)
    try:
        await call.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="Markdown")
    except Exception as e:
        logging.error(f"Post tahrirlashda xato: {e}")

@dp.callback_query(F.data == "build_finish")
async def build_finish(call: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    items = data.get('build_items', [])
    cat_id = data.get('build_cat_id')
    for it in items:
        cursor.execute("INSERT INTO products (category_id, photo_id, description) VALUES (?, NULL, ?)", (cat_id, it))
    conn.commit()
    await call.message.answer(f"✅ {len(items)} ta tarif saqlandi!")
    if cat_id:
        await render_cat_manage(call.message, cat_id)
    await state.clear()

# ---------------------------------------------------------------------------
# Xarid qilish oqimi
# ---------------------------------------------------------------------------

@dp.callback_query(F.data.startswith("b_prod_"))
async def buy_start(call: types.CallbackQuery, state: FSMContext):
    subscribed, channel = await check_subscription(call.from_user.id)
    if not subscribed:
        builder = InlineKeyboardBuilder()
        builder.button(text="✅ A'zo bo'ldim", callback_data="check_sub")
        await call.message.answer(f"❌ Avval kanalga a'zo bo'ling:\n{channel}", reply_markup=builder.as_markup())
        return
    p_id = int(call.data.split("_")[2])
    cursor.execute("SELECT p.description, c.name, p.category_id FROM products p JOIN categories c ON p.category_id = c.id WHERE p.id = ?", (p_id,))
    row = cursor.fetchone()
    if not row:
        await call.answer("❌ Bu tarif endi mavjud emas.", show_alert=True)
        return
    desc, cat_name, cat_id = row
    cursor.execute("SELECT id FROM products WHERE category_id = ? ORDER BY id", (cat_id,))
    ids = [r[0] for r in cursor.fetchall()]
    pos = ids.index(p_id) + 1 if p_id in ids else 0

    await state.update_data(o_game=cat_name, o_desc=desc, o_pos=pos)
    await call.message.answer(f"🛍 *Do'kon:* {cat_name}\n📋 *Tanlangan tarif:* {pos}-tarif — {desc}\n\n🆔 O'yindagi *ID raqamingizni* yozing yoki telegram username:", parse_mode="Markdown")
    await state.set_state(UserStates.wait_for_player_id)

@dp.message(UserStates.wait_for_player_id)
async def buy_id_input(message: types.Message, state: FSMContext):
    await state.update_data(o_player=message.text.strip())
    cursor.execute("SELECT val_text FROM settings WHERE key = 'card_info'")
    card = cursor.fetchone()[0]
    await message.answer(f"💳 *To'lov ma'lumotlari:*\n\nKarta raqami:\n`{card}`\n\nTo'lov qiling va *chek rasmini* yuboring:", parse_mode="Markdown")
    await state.set_state(UserStates.wait_for_receipt)

@dp.message(UserStates.wait_for_receipt, F.photo)
async def buy_receipt_finish(message: types.Message, state: FSMContext):
    data = await state.get_data()
    await state.update_data(receipt_photo=message.photo[-1].file_id)
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Ha, to'g'ri", callback_data="confirm_yes")
    builder.button(text="❌ Yo'q, xato", callback_data="confirm_no")
    builder.adjust(2)
    await message.answer(
        f"📋 *Buyurtma ma'lumotlari:*\n\n"
        f"🛍 Do'kon: {data['o_game']}\n"
        f"🆔 O'yin ID: `{data['o_player']}`\n\n"
        f"Ma'lumotlar to'g'rimi? ✅",
        reply_markup=builder.as_markup(),
        parse_mode="Markdown"
    )
    await state.set_state(UserStates.wait_for_confirm)

@dp.callback_query(UserStates.wait_for_confirm, F.data == "confirm_yes")
async def confirm_yes(call: types.CallbackQuery, state: FSMContext):
    await call.message.edit_reply_markup()
    await call.message.answer("✅ Zo'r! Buyurtmangiz adminga yuborilmoqda...")
    await send_order_to_admins(call.message, state, call.from_user)

@dp.callback_query(UserStates.wait_for_confirm, F.data == "confirm_no")
async def confirm_no(call: types.CallbackQuery, state: FSMContext):
    await call.message.edit_reply_markup()
    await call.message.answer("✏️ Xabaringizni yozing, to'g'rilab yuboramiz:")
    await state.set_state(UserStates.wait_for_extra_msg)

@dp.message(UserStates.wait_for_extra_msg)
async def extra_msg_handler(message: types.Message, state: FSMContext):
    await state.update_data(extra_msg=message.text.strip())
    await message.answer("✅ Xabaringiz qabul qilindi! Adminga yuborilmoqda...")
    await send_order_to_admins(message, state, message.from_user)

async def send_order_to_admins(message, state: FSMContext, user):
    data = await state.get_data()
    cursor.execute("SELECT total_orders FROM users WHERE id = ?", (user.id,))
    row = cursor.fetchone()
    orders = row[0] if row else 0
    order_id = str(uuid.uuid4())[:8]
    extra = data.get('extra_msg', '')
    pos = data.get('o_pos', 0)

    builder = InlineKeyboardBuilder()
    builder.button(text="✉️ Mijozga xabar", callback_data=f"msg_user_{user.id}_{order_id}")
    builder.button(text="🟢 Bajarildi", callback_data=f"done_{user.id}_{order_id}")
    builder.button(text="🔴 Bekor qilish", callback_data=f"cancel_{user.id}_{order_id}")
    builder.button(text="🚫 Tezkor Bloklash", callback_data=f"quickban_{user.id}")
    builder.button(text="📋 Shablon", callback_data=f"shablon_{user.id}_{order_id}")
    builder.adjust(2)

    msg_text = (
        f"🛍 YANGI BUYURTMA!\n\n"
        f"🆔 ID: {user.id}\n"
        f"🌐 User: @{user.username or 'Yoq'}\n"
        f"🛍 Do'kon: {data['o_game']}\n"
        f"📋 Tarif: {pos}-tarif — {data['o_desc']}\n"
        f"🎮 O'yin ID: {data['o_player']}\n"
        f"📈 Jami: {orders + 1}-marta\n"
        f"🔖 Order: #{order_id}"
    )
    if extra:
        msg_text += f"\n\n💬 Mijoz xabari: {extra}"

    order_details = json.dumps(
        {
            "game": data.get("o_game", ""),
            "tariff": f"{pos}-tarif — {data.get('o_desc', '')}",
            "player_id": data.get("o_player", ""),
            "extra": extra,
            "receipt_photo": data.get("receipt_photo", ""),
        },
        ensure_ascii=False,
    )
    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    sent_messages = {}
    for adm in await get_all_admins():
        try:
            sent = await bot.send_photo(
                chat_id=adm,
                photo=data['receipt_photo'],
                caption=msg_text,
                reply_markup=builder.as_markup(),
            )
            sent_messages[str(adm)] = sent.message_id
        except Exception as e:
            logging.warning(f"Buyurtmani adminga yuborib bo'lmadi ({adm}): {e}")

    cursor.execute(
        """
        INSERT INTO order_messages
            (order_id, messages, status, user_id, details, created_at)
        VALUES (?, ?, 'pending', ?, ?, ?)
        """,
        (order_id, json.dumps(sent_messages), user.id, order_details, created_at),
    )
    conn.commit()

    await message.answer(
        f"✅ Buyurtmangiz adminga yuborildi!\n\n🔖 Buyurtma raqami: *#{order_id}*\n⏳ Holat: Kutilmoqda",
        parse_mode="Markdown"
    )
    await state.clear()

@dp.callback_query(F.data.startswith("msg_user_"))
async def msg_user_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) not in [1, 2, 3]: return
    parts = call.data.split("_")
    t_id = int(parts[2])
    order_id = parts[3]
    await state.update_data(msg_target_id=t_id, msg_order_id=order_id)
    await call.message.answer(f"✉️ Mijozga yuboriladigan xabarni yozing:\n(Order: #{order_id})")
    await state.set_state(AdminStates.send_msg_to_user)

@dp.message(AdminStates.send_msg_to_user)
async def msg_user_finish(message: types.Message, state: FSMContext):
    data = await state.get_data()
    t_id = data['msg_target_id']
    order_id = data['msg_order_id']
    try:
        await bot.send_message(
            t_id,
            f"📩 *Admindan xabar* (Order #{order_id}):\n\n{message.text}",
            parse_mode="Markdown"
        )
        await message.answer("✅ Xabar mijozga yuborildi!")
    except Exception as e:
        logging.warning(f"Mijozga xabar yuborib bo'lmadi: {e}")
        await message.answer("❌ Xabar yuborib bo'lmadi.")
    await state.clear()

@dp.callback_query(F.data.startswith("done_"))
async def order_done(call: types.CallbackQuery):
    if get_admin_level(call.from_user.id) not in [1, 2, 3]: return
    parts = call.data.split("_")
    t_id = int(parts[1])
    order_id = parts[2]

    cursor.execute("SELECT status FROM order_messages WHERE order_id = ?", (order_id,))
    existing = cursor.fetchone()
    if existing and existing[0] != 'pending':
        await call.answer("⚠️ Bu buyurtma allaqachon yakunlangan!", show_alert=True)
        return

    cursor.execute("UPDATE users SET total_orders = total_orders + 1 WHERE id = ?", (t_id,))
    cursor.execute("UPDATE order_messages SET status = 'done' WHERE order_id = ?", (order_id,))
    conn.commit()

    cursor.execute("SELECT messages FROM order_messages WHERE order_id = ?", (order_id,))
    row = cursor.fetchone()
    order_caption = call.message.caption or ""

    now = datetime.now().strftime("%d.%m.%Y %H:%M")
    chek_text = (
        f"✅ *Buyurtmangiz bajarildi!*\n\n"
        f"🔖 Order: *#{order_id}*\n"
        f"📅 Sana: {now}\n\n"
        f"Xarid qilganingiz uchun rahmat! 🎮"
    )

    rating_builder = InlineKeyboardBuilder()
    for i in range(1, 6):
        rating_builder.button(text=f"{'⭐' * i}", callback_data=f"rate_{order_id}_{i}")
    rating_builder.adjust(5)

    try:
        await bot.send_message(t_id, chek_text, parse_mode="Markdown")
        await bot.send_message(t_id, "⭐ Xizmatimizga baho bering:", reply_markup=rating_builder.as_markup())
    except Exception as e:
        logging.warning(f"Mijozga xabar yuborib bo'lmadi: {e}")

    if row:
        messages = json.loads(row[0])
        new_caption = f"{order_caption}\n\n✅ Bajarildi! (@{call.from_user.username or call.from_user.id})"
        for adm_id, msg_id in messages.items():
            try:
                await bot.edit_message_caption(
                    chat_id=int(adm_id),
                    message_id=msg_id,
                    caption=new_caption,
                    reply_markup=None,
                )
            except Exception as e:
                logging.warning(f"Admin xabarini tahrirlab bo'lmadi ({adm_id}): {e}")

@dp.callback_query(F.data.startswith("cancel_"))
async def order_cancel(call: types.CallbackQuery):
    if get_admin_level(call.from_user.id) not in [1, 2, 3]: return
    parts = call.data.split("_")
    t_id = int(parts[1])
    order_id = parts[2]

    cursor.execute("SELECT status, messages FROM order_messages WHERE order_id = ?", (order_id,))
    row = cursor.fetchone()
    if row and row[0] != 'pending':
        await call.answer("⚠️ Bu buyurtma allaqachon yakunlangan!", show_alert=True)
        return

    cursor.execute("UPDATE order_messages SET status = 'cancelled' WHERE order_id = ?", (order_id,))
    conn.commit()

    try:
        await bot.send_message(
            t_id,
            f"❌ *Buyurtmangiz bekor qilindi.*\n\n🔖 Order: *#{order_id}*\n\nSavollar uchun adminga murojaat qiling.",
            parse_mode="Markdown"
        )
    except Exception as e:
        logging.warning(f"Mijozga xabar yuborib bo'lmadi: {e}")

    if row:
        messages = json.loads(row[1])
        order_caption = call.message.caption or ""
        new_caption = f"{order_caption}\n\n❌ Bekor qilindi! (@{call.from_user.username or call.from_user.id})"
        for adm_id, msg_id in messages.items():
            try:
                await bot.edit_message_caption(
                    chat_id=int(adm_id),
                    message_id=msg_id,
                    caption=new_caption,
                    reply_markup=None,
                )
            except Exception as e:
                logging.warning(f"Admin xabarini tahrirlab bo'lmadi ({adm_id}): {e}")

@dp.callback_query(F.data.startswith("rate_"))
async def rate_order(call: types.CallbackQuery):
    parts = call.data.split("_")
    order_id = parts[1]
    rating = int(parts[2])
    cursor.execute("INSERT OR IGNORE INTO ratings (order_id, user_id, rating) VALUES (?, ?, ?)",
                   (order_id, call.from_user.id, rating))
    conn.commit()
    stars = "⭐" * rating
    await call.message.edit_text(f"Rahmat! Bahoyingiz: {stars} ({rating}/5)")
    for adm in await get_all_admins():
        try:
            await bot.send_message(
                adm,
                f"⭐ *Yangi baho!*\n\n"
                f"🔖 Order: #{order_id}\n"
                f"👤 @{call.from_user.username or call.from_user.id}\n"
                f"Baho: {stars} ({rating}/5)",
                parse_mode="Markdown"
            )
        except Exception as e:
            logging.warning(f"Adminga baho xabarini yuborib bo'lmadi ({adm}): {e}")

@dp.callback_query(F.data.startswith("quickban_"))
async def quick_ban(call: types.CallbackQuery):
    if get_admin_level(call.from_user.id) not in [1, 2, 3]: return
    t_id = int(call.data.split("_")[1])
    if t_id == BOSH_ADMIN: return
    cursor.execute("UPDATE users SET status = 'banned' WHERE id = ?", (t_id,))
    conn.commit()
    try:
        await bot.send_message(t_id, "🚫 *Siz botdan bloklangansiz!*\n\nMurojaat uchun: @admin", parse_mode="Markdown")
    except Exception as e:
        logging.warning(f"Mijozga xabar yuborib bo'lmadi: {e}")
    try:
        await call.message.edit_caption(caption=f"{call.message.caption}\n\n🚫 Bloklandi!")
    except Exception as e:
        logging.warning(f"Caption tahrirlashda xato: {e}")

@dp.callback_query(F.data == "adm_add_promo")
async def add_promo_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    await call.message.answer("🎟 O'yin nomini kiriting:")
    await state.set_state(AdminStates.add_promo_game)

@dp.message(AdminStates.add_promo_game)
async def add_promo_game_handler(message: types.Message, state: FSMContext):
    await state.update_data(p_game=message.text.strip())
    await message.answer("🔑 Promokod matnini kiriting:")
    await state.set_state(AdminStates.add_promo_code)

@dp.message(AdminStates.add_promo_code)
async def add_promo_code_handler(message: types.Message, state: FSMContext):
    await state.update_data(p_code=message.text.strip().upper())
    await message.answer("🔢 Limit (raqam) kiriting:")
    await state.set_state(AdminStates.add_promo_limit)

@dp.message(AdminStates.add_promo_limit)
async def add_promo_limit_handler(message: types.Message, state: FSMContext):
    try:
        limit = int(message.text.strip())
        data = await state.get_data()
        cursor.execute("INSERT OR REPLACE INTO promocodes VALUES (?, ?, ?, 0)", (data['p_code'], data['p_game'], limit))
        conn.commit()
        await message.answer("✅ Promokod yaratildi!")
    except (ValueError, KeyError) as e:
        logging.error(f"Promokod yaratishda xato: {e}")
        await message.answer("❌ Xato! Limitni raqam sifatida kiriting.")
    await state.clear()

@dp.message(F.text == "🎟 Promokod")
async def user_promo(message: types.Message):
    subscribed, channel = await check_subscription(message.from_user.id)
    if not subscribed:
        builder = InlineKeyboardBuilder()
        builder.button(text="✅ A'zo bo'ldim", callback_data="check_sub")
        await message.answer(f"❌ Avval kanalga a'zo bo'ling:\n{channel}", reply_markup=builder.as_markup())
        return
    builder = InlineKeyboardBuilder()
    builder.button(text="🔑 Promokod ishlatish", callback_data="u_use_promo")
    builder.button(text="❓ Qayerdan olaman?", callback_data="u_get_promo")
    builder.adjust(1)
    await message.answer("🎟 Promokod bo'limi:", reply_markup=builder.as_markup())

@dp.callback_query(F.data == "u_get_promo")
async def u_get_promo(call: types.CallbackQuery):
    cursor.execute("SELECT val_text, val_photo FROM settings WHERE key = 'qayerdan'")
    row = cursor.fetchone()
    if row[1]:
        await call.message.answer_photo(photo=row[1], caption=row[0])
    else:
        await call.message.answer(row[0])

@dp.callback_query(F.data == "u_use_promo")
async def u_use_promo_start(call: types.CallbackQuery, state: FSMContext):
    await call.message.answer("🔑 Promokodni yozib yuboring:")
    await state.set_state(UserStates.wait_for_promo)

@dp.message(UserStates.wait_for_promo)
async def u_use_promo_finish(message: types.Message, state: FSMContext):
    code_input = message.text.strip().upper()
    cursor.execute("SELECT game, max_uses, used_count FROM promocodes WHERE code = ?", (code_input,))
    row = cursor.fetchone()
    if row:
        game, max_uses, used_count = row
        if used_count < max_uses:
            await state.update_data(p_code=code_input, p_game=game)
            await message.answer(f"✅ Kod to'g'ri! Bu promokod *{game}* uchun.\n\n🆔 O'yindagi *ID raqamingizni* yozing:", parse_mode="Markdown")
            await state.set_state(UserStates.wait_for_promo_id)
        else:
            await message.answer("❌ Bu promokodning limiti tugagan!")
            await state.clear()
    else:
        await message.answer("❌ Bunday promokod topilmadi!")
        await state.clear()

@dp.message(UserStates.wait_for_promo_id)
async def u_promo_id_finish(message: types.Message, state: FSMContext):
    player_data = message.text.strip()
    data = await state.get_data()
    code_input = data['p_code']
    game = data['p_game']
    cursor.execute("UPDATE promocodes SET used_count = used_count + 1 WHERE code = ?", (code_input,))
    conn.commit()
    await message.answer("Muvaffaqiyatli! Tez orada donat tashlab beriladi.")
    builder = InlineKeyboardBuilder()
    builder.button(text="Bajarildi", callback_data=f"promodone_{message.from_user.id}")
    builder.adjust(1)
    admin_msg = (
        f"*PROMOKOD ISHLATILDI!*\n\n"
        f"TG ID: `{message.from_user.id}`\n"
        f"User: @{message.from_user.username or 'Yashirin'}\n"
        f"Kod: `{code_input}`\n"
        f"O'yin: {game}\n"
        f"O'yin ID: {player_data}"
    )
    for adm in await get_all_admins():
        try:
            await bot.send_message(chat_id=adm, text=admin_msg, reply_markup=builder.as_markup(), parse_mode="Markdown")
        except Exception as e:
            logging.warning(f"Adminga promokod xabarini yuborib bo'lmadi ({adm}): {e}")
    await state.clear()

@dp.callback_query(F.data.startswith("promodone_"))
async def promo_done(call: types.CallbackQuery):
    if get_admin_level(call.from_user.id) not in [1, 2, 3]: return
    t_id = int(call.data.split("_")[1])
    try:
        await bot.send_message(t_id, "✅ Promokodingiz bajarildi!")
    except Exception as e:
        logging.warning(f"Mijozga xabar yuborib bo'lmadi: {e}")
    await call.message.edit_text(f"{call.message.text}\n\n✅ Bajarildi! (@{call.from_user.username or call.from_user.id})")

@dp.callback_query(F.data == "adm_ban")
async def ban_s(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) not in [1, 2, 3]: return
    await call.message.answer("Bloklanadigan foydalanuvchi ID sini kiriting:")
    await state.set_state(AdminStates.ban_user)

@dp.message(AdminStates.ban_user)
async def ban_id_handler(message: types.Message, state: FSMContext):
    try:
        t_id = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Xato ID!")
        await state.clear()
        return
    if t_id == BOSH_ADMIN:
        await message.answer("❌ Bosh adminni bloklash mumkin emas!")
        await state.clear()
        return
    await state.update_data(ban_target_id=t_id)
    await message.answer("📝 Bloklash sababini kiriting:")
    await state.set_state(AdminStates.ban_reason)

@dp.message(AdminStates.ban_reason)
async def ban_reason_handler(message: types.Message, state: FSMContext):
    data = await state.get_data()
    t_id = data['ban_target_id']
    reason = message.text.strip()
    cursor.execute("UPDATE users SET status = 'banned' WHERE id = ?", (t_id,))
    conn.commit()
    try:
        await bot.send_message(t_id, f"*Siz botdan bloklangansiz!*\n\nSabab: {reason}\n\nMurojaat uchun: @admin", parse_mode="Markdown")
    except Exception as e:
        logging.warning(f"Mijozga xabar yuborib bo'lmadi: {e}")
    await message.answer(f"✅ Bloklandi!\nID: `{t_id}`\nSabab: {reason}", parse_mode="Markdown")
    await state.clear()

@dp.callback_query(F.data == "adm_unban")
async def unban_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) not in [1, 2, 3]: return
    await call.message.answer("Blokdan ochiladigan foydalanuvchi ID sini yozing:")
    await state.set_state(AdminStates.unban_user)

@dp.message(AdminStates.unban_user)
async def unban_finish(message: types.Message, state: FSMContext):
    try:
        t_id = int(message.text.strip())
        cursor.execute("UPDATE users SET status = 'active' WHERE id = ?", (t_id,))
        conn.commit()
        try:
            await bot.send_message(t_id, "✅ *Siz botdan blokingiz ochildi!*", parse_mode="Markdown")
        except Exception as e:
            logging.warning(f"Mijozga xabar yuborib bo'lmadi: {e}")
        await message.answer(f"✅ Blokdan ochildi!\nID: `{t_id}`", parse_mode="Markdown")
    except ValueError:
        await message.answer("❌ Xato ID!")
    await state.clear()

@dp.callback_query(F.data == "adm_search")
async def search_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    await call.message.answer("🔍 ID kiriting:")
    await state.set_state(AdminStates.search_user)

@dp.message(AdminStates.search_user)
async def search_finish(message: types.Message, state: FSMContext):
    try:
        target_id = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Xato ID!")
        await state.clear()
        return
    cursor.execute("SELECT username, status, total_orders FROM users WHERE id = ?", (target_id,))
    row = cursor.fetchone()
    if row:
        await message.answer(f"ID: `{message.text}`\nUsername: @{row[0] or 'Yoq'}\nHolat: {row[1]}\nXaridlar: {row[2]} ta", parse_mode="Markdown")
    else:
        await message.answer("❌ Topilmadi.")
    await state.clear()

@dp.callback_query(F.data == "adm_order_search")
async def order_search_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) not in [1, 2, 3]:
        return
    await call.message.answer(
        "🔎 Buyurtma raqamini kiriting:\n\n"
        "Masalan: `a1b2c3d4` yoki `#a1b2c3d4`",
        parse_mode="Markdown",
    )
    await state.set_state(AdminStates.search_order)
    await call.answer()

@dp.message(AdminStates.search_order)
async def order_search_finish(message: types.Message, state: FSMContext):
    if get_admin_level(message.from_user.id) not in [1, 2, 3]:
        await state.clear()
        return

    order_id = message.text.strip().lstrip("#").lower()
    if not order_id:
        await message.answer("❌ Buyurtma raqami bo'sh bo'lishi mumkin emas.")
        return

    cursor.execute(
        """
        SELECT o.order_id, o.status, o.user_id, o.details, o.created_at,
               u.username, u.status, u.total_orders
        FROM order_messages o
        LEFT JOIN users u ON u.id = o.user_id
        WHERE lower(o.order_id) = ?
        """,
        (order_id,),
    )
    row = cursor.fetchone()
    if not row:
        await message.answer(
            f"❌ `{order_id}` raqamli buyurtma topilmadi.\n"
            "Buyurtma raqamini to'g'ri kiritganingizni tekshiring.",
            parse_mode="Markdown",
        )
        await state.clear()
        return

    found_order_id, status, user_id, details_json, created_at, username, user_status, total_orders = row
    status_names = {
        "pending": "⏳ Kutilmoqda",
        "done": "✅ Bajarilgan",
        "cancelled": "❌ Bekor qilingan",
    }
    status_text = status_names.get(status, status or "Noma'lum")

    details = {}
    if details_json:
        try:
            details = json.loads(details_json)
        except (TypeError, json.JSONDecodeError):
            logging.warning(f"Order tafsilotlarini o'qib bo'lmadi: {found_order_id}")

    display_username = username or "Yashirin"
    display_user_status = user_status or "Noma'lum"
    text = (
        f"🔎 BUYURTMA MA'LUMOTI\n\n"
        f"🔖 Order: #{found_order_id}\n"
        f"📌 Holati: {status_text}\n"
        f"📅 Sana: {created_at or 'Eski buyurtma'}\n\n"
        f"👤 Mijoz Telegram ID: {user_id}\n"
        f"🌐 Username: @{display_username}\n"
        f"⚙️ Mijoz holati: {display_user_status}\n"
        f"📈 Jami buyurtmalari: {total_orders or 0} ta\n"
    )

    if details:
        text += (
            f"\n🛍 Do'kon: {details.get('game', 'Saqlanmagan')}\n"
            f"📋 Tarif: {details.get('tariff', 'Saqlanmagan')}\n"
            f"🎮 O'yin ID: {details.get('player_id', 'Saqlanmagan')}\n"
        )
        if details.get("extra"):
            text += f"💬 Mijoz xabari: {details['extra']}\n"
    else:
        text += "\nℹ️ Bu eski buyurtma. Tafsilotlari avvalgi versiyada alohida saqlanmagan.\n"

    builder = InlineKeyboardBuilder()
    if status == "pending":
        builder.button(text="✉️ Mijozga xabar", callback_data=f"msg_user_{user_id}_{found_order_id}")
        builder.button(text="🟢 Bajarildi", callback_data=f"done_{user_id}_{found_order_id}")
        builder.button(text="🔴 Bekor qilish", callback_data=f"cancel_{user_id}_{found_order_id}")
        builder.adjust(1)
    await message.answer(text, reply_markup=builder.as_markup() if status == "pending" else None)
    await state.clear()

@dp.callback_query(F.data == "adm_stats")
async def adm_stats(call: types.CallbackQuery):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    cursor.execute("SELECT COUNT(*) FROM users")
    u_c = cursor.fetchone()[0]
    cursor.execute("SELECT SUM(total_orders) FROM users")
    total = cursor.fetchone()[0] or 0
    cursor.execute("SELECT COUNT(*) FROM users WHERE status = 'banned'")
    banned = cursor.fetchone()[0]
    cursor.execute("SELECT AVG(rating) FROM ratings")
    avg_rating = cursor.fetchone()[0]
    avg_str = f"{avg_rating:.1f}" if avg_rating else "Yo'q"
    await call.message.answer(
        f"*Statistika:*\n\nA'zolar: {u_c} ta\nJami donatlar: {total} ta\nBloklangan: {banned} ta\nO'rtacha baho: {avg_str}",
        parse_mode="Markdown"
    )

@dp.callback_query(F.data == "adm_broadcast")
async def broad_start(call: types.CallbackQuery, state: FSMContext):
    if get_admin_level(call.from_user.id) not in [1, 2]: return
    cursor.execute("SELECT COUNT(*) FROM users WHERE status = 'active'")
    count = cursor.fetchone()[0]
    await call.message.answer(f"*Rassilka*\n\nFaol foydalanuvchilar: {count} ta\n\nXabaringizni yuboring:", parse_mode="Markdown")
    await state.set_state(AdminStates.broadcast_msg)

@dp.message(AdminStates.broadcast_msg)
async def broad_finish(message: types.Message, state: FSMContext):
    cursor.execute("SELECT id FROM users WHERE status = 'active'")
    users = cursor.fetchall()
    sent = 0
    failed = 0
    for u in users:
        try:
            await message.copy_to(chat_id=u[0])
            sent += 1
            await asyncio.sleep(0.05)
        except Exception as e:
            logging.warning(f"Rassilka yuborilmadi ({u[0]}): {e}")
            failed += 1
    await message.answer(f"*Rassilka yakunlandi!*\n\nYuborildi: {sent} ta\nYuborilmadi: {failed} ta", parse_mode="Markdown")
    await state.clear()

@dp.message(F.text == "✍️ Adminga murojaat")
async def user_murojaat(message: types.Message):
    cursor.execute("SELECT val_text FROM settings WHERE key = 'murojaat'")
    await message.answer(cursor.fetchone()[0])

@dp.message(F.text == "👑 Admin Panel")
async def show_admin_panel(message: types.Message):
    if get_admin_level(message.from_user.id) in [1, 2, 3]:
        await message.answer("👑 Admin boshqaruv paneli:", reply_markup=get_admin_menu(message.from_user.id))

@dp.message(F.text == "📜 Buyurtma tarixi")
async def history(message: types.Message):
    cursor.execute("SELECT total_orders FROM users WHERE id = ?", (message.from_user.id,))
    row = cursor.fetchone()
    total = row[0] if row else 0
    cursor.execute("SELECT order_id, status FROM order_messages WHERE user_id = ? ORDER BY rowid DESC LIMIT 5", (message.from_user.id,))
    orders = cursor.fetchall()
    text = f"*Buyurtma tarixingiz:*\n\nJami xaridlar: *{total}* marta\n\n"
    if orders:
        text += "*Oxirgi 5 buyurtma:*\n"
        for o in orders:
            status_icon = "✅" if o[1] == "done" else ("❌" if o[1] == "cancelled" else "⏳")
            status_text = "Bajarildi" if o[1] == "done" else ("Bekor qilindi" if o[1] == "cancelled" else "Kutilmoqda")
            text += f"{status_icon} #{o[0]} — {status_text}\n"
    await message.answer(text, parse_mode="Markdown")

@dp.message(F.text == "🏆 Top donaterlar")
async def top_donat(message: types.Message):
    cursor.execute("SELECT username, total_orders FROM users ORDER BY total_orders DESC LIMIT 10")
    text = "*TOP 10 Reyting:*\n\n"
    for i, r in enumerate(cursor.fetchall(), 1):
        text += f"{i}. @{r[0] or 'Yashirin'} — {r[1]} ta\n"
    await message.answer(text, parse_mode="Markdown")

SHABLON_XABARLAR = [
    ("✅ Qabul qilindi", "✅ Buyurtmangiz qabul qilindi! Tez orada bajariladi."),
    ("⏳ Biroz kuting", "⏳ Buyurtmangiz ko'rib chiqilmoqda. Biroz sabr qiling."),
    ("❓ ID xato", "❓ O'yindagi ID raqamingiz xato kiritilgan. Iltimos, to'g'ri ID ni yuboring."),
    ("💳 To'lov yetmadi", "💳 To'lov miqdori yetarli emas. Iltimos, to'liq to'lov qiling va chekni qayta yuboring."),
    ("✅ Bajarildi", "✅ Buyurtmangiz muvaffaqiyatli bajarildi! Xarid uchun rahmat"),
]

@dp.callback_query(F.data.startswith("shablon_"))
async def shablon_menu(call: types.CallbackQuery):
    if get_admin_level(call.from_user.id) not in [1, 2, 3]: return
    parts = call.data.split("_")
    t_id = parts[1]
    order_id = parts[2]
    builder = InlineKeyboardBuilder()
    for i, (label, _) in enumerate(SHABLON_XABARLAR):
        builder.button(text=label, callback_data=f"shablonsend_{t_id}_{order_id}_{i}")
    builder.button(text="❌ Yopish", callback_data="shablon_close")
    builder.adjust(1)
    await call.message.answer(f"*Shablon xabarlar* (Order #{order_id})\nMijozga yuboriladigan xabarni tanlang:", reply_markup=builder.as_markup(), parse_mode="Markdown")

@dp.callback_query(F.data == "shablon_close")
async def shablon_close(call: types.CallbackQuery):
    await call.message.delete()

@dp.callback_query(F.data.startswith("shablonsend_"))
async def shablon_send(call: types.CallbackQuery):
    if get_admin_level(call.from_user.id) not in [1, 2, 3]: return
    parts = call.data.split("_")
    t_id = int(parts[1])
    order_id = parts[2]
    idx = int(parts[3])
    label, xabar = SHABLON_XABARLAR[idx]

    if idx == 2:
        try:
            await bot.send_message(t_id, f"Admindan xabar (Order #{order_id}):\n\n{xabar}\n\nIltimos, to'g'ri ID yoki username ni yuboring:", parse_mode="Markdown")
            set_pending(t_id, "id", order_id)
            await call.message.edit_text(f"✅ Yuborildi: {label}\n⏳ Foydalanuvchi yangi ID ni kiritishi kutilmoqda...")
        except Exception as e:
            logging.warning(f"Shablon xabarini yuborib bo'lmadi: {e}")
            await call.answer("❌ Xabar yuborib bo'lmadi.", show_alert=True)
        return

    if idx == 3:
        try:
            await bot.send_message(t_id, f"Admindan xabar (Order #{order_id}):\n\n{xabar}\n\nIltimos, yangi to'lov chekini rasm sifatida yuboring:", parse_mode="Markdown")
            set_pending(t_id, "chek", order_id)
            await call.message.edit_text(f"✅ Yuborildi: {label}\n⏳ Foydalanuvchi yangi chekni yuborishi kutilmoqda...")
        except Exception as e:
            logging.warning(f"Shablon xabarini yuborib bo'lmadi: {e}")
            await call.answer("❌ Xabar yuborib bo'lmadi.", show_alert=True)
        return

    try:
        await bot.send_message(t_id, f"Admindan xabar (Order #{order_id}):\n\n{xabar}", parse_mode="Markdown")
        await call.message.edit_text(f"✅ Yuborildi: {label}")
    except Exception as e:
        logging.warning(f"Shablon xabarini yuborib bo'lmadi: {e}")
        await call.answer("❌ Xabar yuborib bo'lmadi.", show_alert=True)

@dp.message(F.photo)
async def yangi_chek_qabul(message: types.Message):
    user_id = message.from_user.id
    pending = get_pending(user_id)
    if not pending or pending[0] != "chek":
        return
    order_id = pending[1]
    clear_pending(user_id)
    photo_id = message.photo[-1].file_id
    caption = (
        f"YANGI CHEK (Order #{order_id})\n\n"
        f"TG ID: `{user_id}`\n"
        f"@{message.from_user.username or 'Yashirin'}"
    )
    for adm in await get_all_admins():
        try:
            await bot.send_photo(chat_id=adm, photo=photo_id, caption=caption, parse_mode="Markdown")
        except Exception as e:
            logging.warning(f"Yangi chekni adminga yuborib bo'lmadi ({adm}): {e}")
    await message.answer("✅ Yangi chekingiz adminga yuborildi!")

@dp.message(F.text)
async def yangi_id_qabul(message: types.Message):
    user_id = message.from_user.id
    pending = get_pending(user_id)
    if not pending or pending[0] != "id":
        return
    order_id = pending[1]
    clear_pending(user_id)
    text = (
        f"YANGI ID/USERNAME (Order #{order_id})\n\n"
        f"TG ID: `{user_id}`\n"
        f"@{message.from_user.username or 'Yashirin'}\n"
        f"Yangi ID: `{message.text}`"
    )
    for adm in await get_all_admins():
        try:
            await bot.send_message(chat_id=adm, text=text, parse_mode="Markdown")
        except Exception as e:
            logging.warning(f"Yangi IDni adminga yuborib bo'lmadi ({adm}): {e}")
    await message.answer("✅ Yangi IDingiz adminga yuborildi!")

async def check_inactive_users():
    while True:
        await asyncio.sleep(86400)
        seven_days_ago = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        cursor.execute("SELECT id FROM users WHERE last_seen < ? AND status = 'active' AND notified_inactive IS NULL", (seven_days_ago,))
        inactive = cursor.fetchall()
        for u in inactive:
            try:
                await bot.send_message(u[0], "Salom! Sizni sog'indik.\n\nYangi tariflar va promokodlar qo'shildi!")
                cursor.execute("UPDATE users SET notified_inactive = 'yes' WHERE id = ?", (u[0],))
                conn.commit()
            except Exception as e:
                logging.warning(f"Faol bo'lmagan foydalanuvchiga xabar yuborib bo'lmadi ({u[0]}): {e}")

async def main():
    if not TOKEN:
        print("❌ TELEGRAM_BOT_TOKEN topilmadi!")
        return
    asyncio.create_task(check_inactive_users())
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
