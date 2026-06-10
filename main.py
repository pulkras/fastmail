import asyncio
import uuid
import logging
import re
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from redis.asyncio import Redis
import aiohttp
from bot_token import TOKEN, SESSION, BASE_URL, PASSWORD
MAX_EMAILS_PER_USER = 10

redis_client = Redis(host='localhost', port=6379, db=0, decode_responses=True)
storage = RedisStorage(redis=redis_client)

logging.basicConfig(level=logging.INFO)
bot = Bot(token=TOKEN, session=SESSION)
dp = Dispatcher(storage=storage)

# === Класс для работы с почтой ===
class TempMail:
    def __init__(self):
        self.session = None

    async def init_session(self):
        self.session = aiohttp.ClientSession()

    async def close(self):
        if self.session and not self.session.closed:
            await self.session.close()

    async def create_email(self):
        try:
            async with self.session.get(f"{BASE_URL}/domains") as resp:
                if resp.status != 200: return None
                domains = (await resp.json()).get('hydra:member', [])
            
            domain = next((d['domain'] for d in domains if d.get('isActive')), None)
            if not domain: return None

            username = f"user_{uuid.uuid4().hex[:8]}"
            email = f"{username}@{domain}"
            password = PASSWORD

            async with self.session.post(f"{BASE_URL}/accounts", 
                                         json={"address": email, "password": password}) as resp:
                if resp.status == 201:
                    return email, password
                return None
        except Exception as e:
            logging.error(f"Ошибка создания почты: {e}")
            return None

    async def get_token(self, email, password):
        try:
            async with self.session.post(f"{BASE_URL}/token", 
                                         json={"address": email, "password": password}) as resp:
                if resp.status == 200:
                    return (await resp.json()).get("token")
                return None
        except Exception as e:
            logging.error(f"Ошибка получения токена: {e}")
            return None

    async def check_inbox(self, token):
        try:
            headers = {"Authorization": f"Bearer {token}"}
            async with self.session.get(f"{BASE_URL}/messages", headers=headers) as resp:
                if resp.status == 200:
                    return (await resp.json()).get("hydra:member", [])
                return []
        except Exception as e:
            logging.error(f"Ошибка проверки ящика: {e}")
            return []

    async def get_message_body(self, token, msg_id):
        try:
            headers = {"Authorization": f"Bearer {token}"}
            async with self.session.get(f"{BASE_URL}/messages/{msg_id}", headers=headers) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get('text') or data.get('html') or "Пустое тело"
                return "Не удалось загрузить"
        except Exception:
            return "Ошибка загрузки"

    async def delete_account(self, token):
        try:
            headers = {"Authorization": f"Bearer {token}"}
            await self.session.delete(f"{BASE_URL}/accounts/me", headers=headers)
        except Exception:
            pass

mail_client = TempMail()

# === Вспомогательные функции ===
async def get_user_emails(state: FSMContext) -> list:
    data = await state.get_data()
    return data.get("emails", [])

async def add_user_email(state: FSMContext, email_data: dict):
    data = await state.get_data()
    emails = data.get("emails", [])
    emails.append(email_data)
    await state.update_data(emails=emails)

async def remove_user_email(state: FSMContext, email_address: str):
    data = await state.get_data()
    emails = data.get("emails", [])
    emails = [acc for acc in emails if acc["address"] != email_address]
    await state.update_data(emails=emails)

# === Хэндлеры бота ===

@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Привет! Я бот для создания временной почты.\n\n"
        f"Вы можете создать до {MAX_EMAILS_PER_USER} почтовых ящиков одновременно!\n"
        "Используй команды:\n"
        "/new — создать новый временный email\n"
        "/info — показать все активные почты и управлять ими\n"
        "/support — обратить в нашу поддержку за помощью" 
    )

@dp.message(Command("new"))
async def cmd_new(message: types.Message, state: FSMContext):
    emails = await get_user_emails(state)
    
    if len(emails) >= MAX_EMAILS_PER_USER:
        await message.answer(f"Вы достигли лимита в {MAX_EMAILS_PER_USER} почт. Удалите старые через /info.")
        return

    await message.answer("⏳ Создаю новый email...")
    
    result = await mail_client.create_email()
    if not result:
        await message.answer("Не удалось создать почту. Попробуйте позже.")
        return
    
    email, password = result
    token = await mail_client.get_token(email, password)
    
    if not token:
        await message.answer("Ошибка авторизации.")
        return

    await add_user_email(state, {
        "address": email,
        "password": password,
        "token": token
    })
    
    await message.answer(
        f"<b>Email создан!</b>\n\n"
        f"<code>{email}</code>\n"
        f"Используй /info, чтобы проверить входящие или удалить его.",
        parse_mode="HTML"
    )

@dp.message(Command("info"))
async def cmd_info(message: types.Message, state: FSMContext):
    emails = await get_user_emails(state)
    
    if not emails:
        await message.answer("У вас пока нет активных почт. Используйте /new")
        return

    text = f"<b>Ваши активные почты ({len(emails)}/{MAX_EMAILS_PER_USER}):</b>\n\n"
    
    inline_keyboard = []
    for acc in emails:
        email_addr = acc["address"]
        text += f"<code>{email_addr}</code>\n"
        
        # Каждая кнопка в отдельном ряду (список внутри списка)
        inline_keyboard.append([
            InlineKeyboardButton(
                text=f"Управление: {email_addr}", 
                callback_data=f"manage_email:{email_addr}"
            )
        ])

    keyboard = InlineKeyboardMarkup(inline_keyboard=inline_keyboard)
    await message.answer(text, reply_markup=keyboard, parse_mode="HTML")

@dp.message(Command("support"))
async def cmd_info(message: types.Message, state: FSMContext):
    await message.answer(text="По всем вопросам и для получения помощи обращайтесь:\n@qwem_support")
# === Callback Query Handlers ===

@dp.callback_query(F.data.startswith("manage_email:"))
async def handle_manage_email(callback: CallbackQuery, state: FSMContext):
    target_email = callback.data.split("manage_email:", 1)[1]
    emails = await get_user_emails(state)
    account = next((acc for acc in emails if acc["address"] == target_email), None)
    
    if not account:
        await callback.answer("⚠️ Эта почта уже была удалена.", show_alert=True)
        await callback.message.delete()
        return

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Проверить ящик", callback_data=f"check_specific:{target_email}")],
        [InlineKeyboardButton(text="Удалить эту почту", callback_data=f"delete_specific:{target_email}")],
        [InlineKeyboardButton(text="Назад к списку", callback_data="go_back_to_info")]
    ])
    
    await callback.message.edit_text(
        f"<b>Управление почтой:</b>\n\n"
        f"<code>{target_email}</code>\n",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await callback.answer()

@dp.callback_query(F.data == "go_back_to_info")
async def go_back(callback: CallbackQuery, state: FSMContext):
    emails = await get_user_emails(state)
    text = f"<b>Ваши активные почты ({len(emails)}/{MAX_EMAILS_PER_USER}):</b>\n\n"
    
    inline_keyboard = []
    for acc in emails:
        text += f"<code>{acc['address']}</code>\n"
        inline_keyboard.append([
            InlineKeyboardButton(text=f"Управление: {acc['address']}", callback_data=f"manage_email:{acc['address']}")
        ])

    keyboard = InlineKeyboardMarkup(inline_keyboard=inline_keyboard)
    await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data.startswith("check_specific:"))
async def check_specific_email(callback: CallbackQuery, state: FSMContext):
    target_email = callback.data.split("check_specific:", 1)[1]
    emails = await get_user_emails(state)
    account = next((acc for acc in emails if acc["address"] == target_email), None)
    
    if not account:
        await callback.answer("Почта не найдена.", show_alert=True)
        return

    await callback.message.edit_text(f"Проверяю ящик {target_email}...", reply_markup=None)
    
    messages = await mail_client.check_inbox(account["token"])
    
    if not messages:
        await callback.message.answer("В этом ящике пока нет писем.")
    else:
        await callback.message.answer(f"В ящике {len(messages)} писем. Показываю последние:")
        for msg in messages[:3]:
            subject = msg.get('subject', 'Без темы') or 'Без темы'
            body = await mail_client.get_message_body(account["token"], msg['id'])
            clean_body = re.sub(r'<[^>]+>', '', body)[:500]
            
            await callback.message.answer(
                f"<b>Тема:</b> {subject}\n\n"
                f"<b>Текст:</b>\n{clean_body}...",
                parse_mode="HTML"
            )
    
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Назад к управлению", callback_data=f"manage_email:{target_email}")]
    ])
    await callback.message.answer("Проверка завершена.", reply_markup=kb)
    await callback.answer()

@dp.callback_query(F.data.startswith("delete_specific:"))
async def delete_specific_email(callback: CallbackQuery, state: FSMContext):
    target_email = callback.data.split("delete_specific:", 1)[1]
    emails = await get_user_emails(state)
    account = next((acc for acc in emails if acc["address"] == target_email), None)
    
    if not account:
        await callback.answer("Почта уже удалена.", show_alert=True)
        return

    await mail_client.delete_account(account["token"])
    await remove_user_email(state, target_email)
    
    await callback.message.edit_text(f"Почта <code>{target_email}</code> успешно удалена.", parse_mode="HTML")
    await callback.answer("Почта удалена")

# === Запуск ===
async def main():
    await mail_client.init_session()
    try:
        await dp.start_polling(bot)
    finally:
        await mail_client.close()
        await bot.session.close()
        await redis_client.close()

if __name__ == "__main__":
    asyncio.run(main())
