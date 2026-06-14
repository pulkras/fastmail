import asyncio
import uuid
import logging
import re
import time
import json
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, BotCommand, BotCommandScopeDefault
from redis.asyncio import Redis
import aiohttp
from bot_token import TOKEN, SESSION, BASE_URL, PASSWORD

MAX_EMAILS_PER_USER = 10
EMAIL_LIFETIME_SECONDS = 24 * 10
CHECK_INTERVAL_SECONDS = 15
# Настройка Redis (укажите host/port, если ваш Redis не на localhost)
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

def is_email_expired(email_data: dict) -> bool:
    """Проверяет, старше ли почта 24 часов"""
    created_at = email_data.get("created_at", 0)
    return (time.time() - created_at) > EMAIL_LIFETIME_SECONDS


async def cleanup_user_emails(state: FSMContext) -> tuple[list, list]:
    """
    Удаляет просроченные почты.
    Возвращает кортеж: (актуальный список почт, список адресов удаленных почт)
    """
    data = await state.get_data()
    emails = data.get("emails", [])
    
    actual_emails = []
    expired_emails = []
    
    for acc in emails:
        if is_email_expired(acc):
            expired_emails.append(acc["address"])
            try:
                await mail_client.delete_account(acc.get("token"))
            except Exception:
                pass
        else:
            actual_emails.append(acc)
    
    if expired_emails:
        await state.update_data(emails=actual_emails)
        
    return actual_emails, expired_emails


async def background_cleanup():
    while True:
        try:
            await asyncio.sleep(60 * 5) 
            
            # print("🧹 [ФОН] Запуск фоновой очистки...")
            
            async for key in redis_client.scan_iter(match="fsm:*", count=100):
                try:
                    raw_data = await redis_client.get(key)
                    if not raw_data:
                        continue
                    
                    data = json.loads(raw_data)
                    if not isinstance(data, dict):
                        continue
                        
                    emails = data.get("emails", [])
                    if not emails:
                        continue
                    
                    # === НАДЕЖНОЕ ИЗВЛЕЧЕНИЕ USER_ID ===
                    # Ключ выглядит как "fsm:123456789:123456789:data"
                    # Мы ищем первую часть, состоящую только из цифр
                    key_parts = key.split(":")
                    user_id = None
                    for part in key_parts:
                        if part.isdigit():
                            user_id = int(part)
                            break
                    
                    # print(f"🔍 [ФОН] Ключ: {key} | Извлечен user_id: {user_id}")
                    
                    actual_emails = []
                    expired_emails = []
                    
                    for acc in emails:
                        if is_email_expired(acc):
                            expired_emails.append(acc["address"])
                            try:
                                await mail_client.delete_account(acc.get("token"))
                            except Exception:
                                pass
                        else:
                            actual_emails.append(acc)
                    
                    if expired_emails:
                        logging.info(f"Найдено просроченных: {len(expired_emails)} для user_id: {user_id}")
                        
                        data["emails"] = actual_emails
                        await redis_client.set(key, json.dumps(data))
                        
                        # === ОТПРАВКА УВЕДОМЛЕНИЯ ===
                        if user_id:

                            for exp_email in expired_emails:                                
                                try:
                                    await bot.send_message(user_id, f"Срок действия вашей временной почты <code>{exp_email}</code> истек (24 часа), и она была автоматически удалена.", parse_mode="HTML")
                                except Exception as e:
                                    logging.warning(f"Ошибка отправки: {type(e).__name__} -> {e}")
                        else:
                            logging.warning(f"Пропуск отправки: не удалось определить user_id")
                
                except Exception as e:
                    logging.warning(f"Ошибка обработки ключа {key}: {e}")
                    continue
        
        except Exception as e:
            logging.error(f"Критическая ошибка в цикле очистки: {e}")
async def monitor_new_emails():
    """
    Фоновая задача, которая проверяет все активные почты всех пользователей
    и отправляет новые письма в Telegram.
    """
    while True:
        try:
            await asyncio.sleep(CHECK_INTERVAL_SECONDS)
            
            async for key in redis_client.scan_iter(match="fsm:*", count=100):
                try:
                    # ИСПРАВЛЕНИЕ: используем get
                    raw_data = await redis_client.get(key)
                    if not raw_data:
                        continue
                    
                    try:
                        data = json.loads(raw_data)
                        if not isinstance(data, dict):
                            continue
                    except json.JSONDecodeError:
                        continue
                        
                    emails = data.get("emails", [])
                    # В aiogram 3 user_id хранится в ключе состояния, но проще взять его из самого ключа Redis
                    # Ключ выглядит как fsm:12345:12345:data, где 12345 - это chat_id/user_id
                    key_parts = key.split(":")
                    user_id = int(key_parts[1]) if len(key_parts) >= 2 else None
                    
                    if not emails or not user_id:
                        continue
                    
                    for acc in emails:
                        if is_email_expired(acc):
                            continue
                        
                        new_messages = await get_new_emails_direct(acc)
                        
                        if new_messages:
                            for msg in new_messages:
                                await send_message_to_user_direct(user_id, acc["address"], msg, data)
                            
                            await mark_messages_as_sent_direct(key, acc["address"], [m["id"] for m in new_messages])
                
                except Exception as e:
                    logging.error(f"Ошибка при мониторинге ключа {key}: {e}")
                    continue
        
        except Exception as e:
            logging.error(f"Ошибка в фоновой задаче мониторинга: {e}")


async def get_new_emails_direct(account: dict) -> list:
    """Получает новые письма напрямую"""
    try:
        token = account.get("token")
        sent_messages = account.get("sent_messages", [])
        
        messages = await mail_client.check_inbox(token)
        new_messages = []
        
        for msg in messages:
            msg_id = msg.get("id")
            if msg_id not in sent_messages:
                new_messages.append(msg)
        
        return new_messages
    except Exception as e:
        logging.error(f"Ошибка получения новых писем: {e}")
        return []


async def send_message_to_user_direct(user_id: int, email_address: str, msg: dict, data: dict):
    """Отправляет письмо пользователю напрямую"""
    try:
        sender = msg.get('from', {}).get('address', 'Неизвестно')
        subject = msg.get('subject', 'Без темы') or 'Без темы'
        
        token = None
        emails = data.get("emails", [])
        for acc in emails:
            if acc["address"] == email_address:
                token = acc.get("token")
                break
        
        if not token:
            return
        
        body = await mail_client.get_message_body(token, msg['id'])
        clean_body = re.sub(r'<[^>]+>', '', body)[:1000]
        
        lang = data.get("lang", "ru")
        
        if lang == "ru":
            text = (
                f"📩 <b>Новое письмо на {email_address}</b>\n\n"
                f"📨 <b>От:</b> {sender}\n"
                f"📌 <b>Тема:</b> {subject}\n\n"
                f"📝 <b>Текст:</b>\n{clean_body}"
            )
        else:
            text = (
                f"📩 <b>New email for {email_address}</b>\n\n"
                f"📨 <b>From:</b> {sender}\n"
                f"📌 <b>Subject:</b> {subject}\n\n"
                f"📝 <b>Text:</b>\n{clean_body}"
            )
        
        await bot.send_message(user_id, text, parse_mode="HTML")
        
    except Exception as e:
        logging.error(f"Ошибка отправки письма пользователю {user_id}: {e}")


async def mark_messages_as_sent_direct(redis_key: str, email_address: str, message_ids: list):
    """Помечает письма как отправленные напрямую в Redis"""
    try:
        raw_data = await redis_client.get(redis_key)
        if not raw_data:
            return
        
        data = json.loads(raw_data)
        emails = data.get("emails", [])
        
        for acc in emails:
            if acc["address"] == email_address:
                sent = acc.get("sent_messages", [])
                sent.extend(message_ids)
                acc["sent_messages"] = sent[-100:] # Храним только последние 100 ID
                break
        
        await redis_client.set(redis_key, json.dumps(data))
    except Exception as e:
        logging.error(f"Ошибка маркировки писем: {e}")


COMMANDS = [
    BotCommand(command="new_email", description="Создать новую почту"),
    BotCommand(command="my_emails", description="Список почт"),
    BotCommand(command="language", description="Выбор языка"),
    BotCommand(command="support", description="Наша поддержка"),
]

# === Хэндлеры бота ===

@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await message.answer(
        "Привет! Теперь ты можешь создать свою первую временную почту всего одной командой /new.\n\n"
        "✦ По всем вопросам обращайтесь: @qwem_support\n"
        "✦ Все обновления и новости в нашем канале: @qwem_channel"
    )

@dp.message(Command("new"))
async def cmd_new(message: types.Message, state: FSMContext):
    emails = await get_user_emails(state)
    
    emails, _ = await cleanup_user_emails(state)

    if len(emails) >= MAX_EMAILS_PER_USER:
        await message.answer(f"Вы достигли лимита в {MAX_EMAILS_PER_USER} почт. Удалите старые через /info.")
        return
    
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
        "token": token,
        "created_at": time.time()
    })
    
    await message.answer(
        "Твой почтовый ящик готов и будет функционировать на протяжении 24 часов с момента создания.\n"
        "Можешь использовать его для регистрации на любых сайтах и сервисах. Письма будут приходить прямо в чат.\n\n"
        f"Твой новый почтовый ящик: <code>{email}</code>",
        parse_mode="HTML"
    )

@dp.message(Command("info"))
async def cmd_info(message: types.Message, state: FSMContext):
    emails = await get_user_emails(state)
    
    emails, _ = await cleanup_user_emails(state)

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
        await callback.answer("Эта почта уже была удалена.", show_alert=True)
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
    
    if is_email_expired(account):
        await mail_client.delete_account(account.get("token"))
        await cleanup_user_emails(state)
        await callback.answer("Почта удалена", show_alert=True)
        await callback.message.delete()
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
            clean_body = re.sub(r'<[^>]+>', '', body)[:5000]
            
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

    cleanup_task = asyncio.create_task(background_cleanup())
    monitor_task = asyncio.create_task(monitor_new_emails())

    try:
        await dp.start_polling(bot)
    finally:
        cleanup_task.cancel()
        monitor_task.cancel()
        try:
            await cleanup_task
            await monitor_task
        except asyncio.CancelledError:
            pass
        await mail_client.close()
        await bot.session.close()
        await redis_client.aclose()

if __name__ == "__main__":
    asyncio.run(main())
