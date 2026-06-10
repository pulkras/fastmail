import asyncio
import uuid
import logging
import re
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, BotCommand, BotCommandScopeDefault
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.fsm.storage.memory import MemoryStorage
import aiohttp

from bot_token import TOKEN, SESSION, BASE_URL, PASSWORD

logging.basicConfig(level=logging.INFO)
bot = Bot(token=TOKEN, session=SESSION)
storage = MemoryStorage()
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

COMMANDS = [
    BotCommand(command="start", description="Запустить бота"),
    BotCommand(command="new", description="Создать новую почту"),
    BotCommand(command="info", description="Моя почта"),
    BotCommand(command="check", description="Проверить входящие"),
    BotCommand(command="delete", description="Удалить почту"),
    BotCommand(command="language", description="Выбор языка"),
    BotCommand(command="support", description="Наша поддержка"),
]

# === Хэндлеры бота ===

@dp.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await bot.set_my_commands(COMMANDS, scope=BotCommandScopeDefault())
    await message.answer("Привет! Это тестовый бот. чтобы выполнить команды, открой меню")

@dp.message(Command("new"))
async def cmd_new(message: types.Message, state: FSMContext):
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

    await state.update_data(email=email, password=password, token=token)
    
    await message.answer(
        f"<b>Email создан!</b>\n\n"
        f"<code>{email}</code>\n"
        f"Используй /check, чтобы проверить входящие письма.",
        parse_mode="HTML"
    )

@dp.message(Command("check"))
async def cmd_check(message: Message, state: FSMContext):
    data = await state.get_data()
    token = data.get("token")
    
    if not token:
        await message.answer("Сначала создайте почту командой /new")
        return
    
    await message.answer("Проверяю ящик...")
    messages = await mail_client.check_inbox(token)
    
    if not messages:
        await message.answer("Писем пока нет. Попробуйте позже.")
        return
    
    await message.answer(f"Получено писем: {len(messages)}\n\nПоказываю последние...")
    
    for msg in messages[:3]:
        sender = msg.get('from', {}).get('address', 'Неизвестно')
        subject = msg.get('subject', 'Без темы') or 'Без темы'
        
        body = await mail_client.get_message_body(token, msg['id'])
        clean_body = re.sub(r'<[^>]+>', '', body)[:500]
        
        await message.answer(
            f"📌 <b>Тема:</b> {subject}\n\n"
            f"📝 <b>Текст:</b>\n{clean_body}...",
            parse_mode="HTML"
        )

@dp.message(Command("delete"))
async def cmd_delete(message: Message, state: FSMContext):
    data = await state.get_data()
    token = data.get("token")
    email = data.get("email")
    
    if token:
        await mail_client.delete_account(token)
        await state.clear()
        await message.answer(f"Почта <code>{email}</code> успешно удалена.", parse_mode="HTML")
    else:
        await message.answer("У вас нет активной почты для удаления.")

@dp.message(Command("info"))
async def cmd_info(message: Message, state: FSMContext):
    data = await state.get_data()
    email = data.get("email")
    if email:
        await message.answer(f"Ваш текущий email:\n<code>{email}</code>", parse_mode="HTML")
    else:
        await message.answer("У вас пока нет активного email. Используйте /new")


@dp.message(Command("support"))
async def cmd_info(message: types.Message, state: FSMContext):
    await message.answer("По всем вопросам и для получения помощи обращайтесь:\n@pulkras")

# === Запуск ===
async def main():
    await mail_client.init_session()
    
    try:
        await dp.start_polling(bot)
    finally:
        await mail_client.close()
        await bot.session.close()

if __name__ == "__main__":
    asyncio.run(main())
