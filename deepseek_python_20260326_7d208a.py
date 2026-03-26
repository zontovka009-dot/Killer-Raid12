import asyncio
import logging
import os
from datetime import datetime, timedelta
from collections import defaultdict
from typing import Optional

from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.types import ChatMemberUpdated, ChatPermissions, BotCommand
from aiogram.enums import ChatType

# --- Конфигурация ---
BOT_TOKEN = os.environ.get('BOT_TOKEN', "8387931402:AAF6j-tpSMfi5pgE6zXhd7ZXZ5r1t6ANZew")
RAID_TIMEOUT = 10
RAID_JOINS_LIMIT = 3
SPAM_LIMIT = 5
SPAM_WINDOW = 60
MUTE_DURATION = 300

# Хранилище для отслеживания времени входа пользователей
user_join_tracker = defaultdict(list)  # {chat_id: [(user_id, timestamp), ...]}
raid_tracker = defaultdict(list)
spam_tracker = defaultdict(lambda: defaultdict(list))

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


# --- Вспомогательная функция для проверки администратора ---
async def is_user_admin(chat_id: int, user_id: int) -> bool:
    """Проверяет, является ли пользователь администратором"""
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return member.status in ["creator", "administrator"]
    except Exception as e:
        logging.error(f"Ошибка проверки прав: {e}")
        return False


# --- Функция для получения новых участников за период ---
async def get_recent_joiners(chat_id: int, minutes: int) -> list:
    """Получает список пользователей, присоединившихся за последние N минут"""
    cutoff_time = datetime.now() - timedelta(minutes=minutes)
    recent_users = []
    
    # Используем user_join_tracker для отслеживания входов
    if chat_id in user_join_tracker:
        for user_id, join_time in user_join_tracker[chat_id]:
            if join_time >= cutoff_time:
                # Проверяем, не администратор ли
                if not await is_user_admin(chat_id, user_id):
                    recent_users.append(user_id)
    
    return recent_users


# --- Защита от рейда ---
@dp.chat_member()
async def anti_raid_handler(event: ChatMemberUpdated):
    """Автоматическая защита от рейда: банит новых участников при массовом входе"""
    if event.new_chat_member.status == "member" and event.old_chat_member.status in ["left", "kicked"]:
        chat_id = event.chat.id
        user = event.new_chat_member.user
        current_time = datetime.now()
        
        # Проверяем, не администратор ли пользователь
        if await is_user_admin(chat_id, user.id):
            return
        
        # Сохраняем время входа пользователя
        user_join_tracker[chat_id].append((user.id, current_time))
        
        # Очищаем старые записи (старше 1 часа, чтобы не накапливать)
        hour_ago = current_time - timedelta(hours=1)
        user_join_tracker[chat_id] = [(uid, ts) for uid, ts in user_join_tracker[chat_id] if ts > hour_ago]
        
        raid_tracker[chat_id].append((user.id, current_time))
        
        threshold = current_time - timedelta(seconds=RAID_TIMEOUT)
        raid_tracker[chat_id] = [(uid, ts) for uid, ts in raid_tracker[chat_id] if ts > threshold]
        
        if len(raid_tracker[chat_id]) >= RAID_JOINS_LIMIT:
            logging.warning(f"🚨 Обнаружен рейд в чате {chat_id}! Количество входов: {len(raid_tracker[chat_id])}")
            
            banned_count = 0
            for uid, timestamp in raid_tracker[chat_id]:
                try:
                    await bot.ban_chat_member(chat_id, uid)
                    await bot.unban_chat_member(chat_id, uid)
                    banned_count += 1
                    logging.info(f"Забанен участник {uid} при рейде")
                except Exception as e:
                    logging.error(f"Не удалось забанить {uid}: {e}")
            
            try:
                await bot.send_message(
                    chat_id, 
                    f"🛡️ **Raid Killer** обнаружил рейд!\n"
                    f"Заблокировано участников: {banned_count}\n"
                    f"Время: {current_time.strftime('%H:%M:%S')}",
                    parse_mode="Markdown"
                )
            except:
                pass
            
            raid_tracker[chat_id].clear()


# --- Антиспам на гифки и стикеры ---
@dp.message(lambda message: (message.sticker or message.animation) and message.chat.type != ChatType.PRIVATE)
async def anti_spam_media(message: types.Message):
    """Отслеживает стикеры и GIF, выдает мут при превышении лимита"""
    user_id = message.from_user.id
    chat_id = message.chat.id
    current_time = datetime.now()
    
    # Проверяем, не администратор ли пользователь
    if await is_user_admin(chat_id, user_id):
        return
    
    timestamps = spam_tracker[chat_id][user_id]
    
    threshold = current_time - timedelta(seconds=SPAM_WINDOW)
    spam_tracker[chat_id][user_id] = [ts for ts in timestamps if ts > threshold]
    
    spam_tracker[chat_id][user_id].append(current_time)
    
    if len(spam_tracker[chat_id][user_id]) >= SPAM_LIMIT:
        permissions = ChatPermissions(can_send_messages=False)
        try:
            until_date = datetime.now() + timedelta(seconds=MUTE_DURATION)
            await bot.restrict_chat_member(chat_id, user_id, permissions, until_date=until_date)
            
            await message.reply(
                f"🚫 Пользователь {message.from_user.full_name} получил мут на 5 минут за спам (стикеры/GIF).\n"
                f"Количество нарушений: {SPAM_LIMIT} за {SPAM_WINDOW} сек."
            )
            
            spam_tracker[chat_id][user_id] = []
            
            logging.info(f"Выдан мут пользователю {user_id} в чате {chat_id} за спам стикерами/GIF")
        except Exception as e:
            logging.error(f"Ошибка при выдаче мута: {e}")


# --- Команда ручной чистки новеньких ---
@dp.message(Command("cleanup"))
async def cleanup_new_members(message: types.Message):
    """Чистка новеньких за указанный период. Использование: /cleanup 10 (минут)"""
    chat_id = message.chat.id
    user_id = message.from_user.id
    
    if message.chat.type == ChatType.PRIVATE:
        await message.reply("❌ Эта команда работает только в группах.")
        return
    
    # Проверка прав администратора
    if not await is_user_admin(chat_id, user_id):
        await message.reply("❌ Эта команда доступна только администраторам группы.")
        return
    
    # Проверка прав бота
    bot_member = await bot.get_chat_member(chat_id, bot.id)
    if bot_member.status not in ["creator", "administrator"]:
        await message.reply("❌ Бот не является администратором! Пожалуйста, выдайте права администратора.")
        return
    
    args = message.text.split()
    if len(args) != 2 or not args[1].isdigit():
        await message.reply(
            "⚠️ **Использование:** `/cleanup <минуты>`\n"
            "**Пример:** `/cleanup 15` (удалит зашедших за последние 15 минут)\n"
            "**Диапазон:** от 5 до 60 минут",
            parse_mode="Markdown"
        )
        return
    
    minutes = int(args[1])
    if minutes < 5 or minutes > 60:
        await message.reply("⏳ Период должен быть от 5 до 60 минут.")
        return
    
    status_msg = await message.reply(f"🧹 Начинаю чистку новичков за последние {minutes} минут...")
    
    try:
        # Получаем список недавних участников из трекера
        recent_joiners = await get_recent_joiners(chat_id, minutes)
        
        if not recent_joiners:
            await status_msg.edit_text(f"✅ За последние {minutes} минут не найдено новых участников для удаления.")
            return
        
        removed_count = 0
        failed_count = 0
        
        for uid in recent_joiners:
            try:
                await bot.ban_chat_member(chat_id, uid)
                await bot.unban_chat_member(chat_id, uid)
                removed_count += 1
                
                # Обновляем статус каждые 5 удалений
                if removed_count % 5 == 0:
                    await status_msg.edit_text(
                        f"🧹 Чистка новичков за последние {minutes} минут...\n"
                        f"✅ Удалено: {removed_count}\n"
                        f"❌ Ошибок: {failed_count}"
                    )
            except Exception as e:
                failed_count += 1
                logging.error(f"Не удалось удалить {uid}: {e}")
        
        # Очищаем трекер от удаленных пользователей
        cutoff_time = datetime.now() - timedelta(minutes=minutes)
        user_join_tracker[chat_id] = [
            (uid, ts) for uid, ts in user_join_tracker[chat_id] 
            if ts < cutoff_time or uid not in recent_joiners
        ]
        
        result_text = (
            f"✅ **Чистка завершена!**\n\n"
            f"📊 **Статистика:**\n"
            f"• ✅ Удалено участников: {removed_count}\n"
            f"• ❌ Не удалось удалить: {failed_count}\n"
            f"• 📅 Период: последние {minutes} минут\n"
            f"• ⏰ Время: {cutoff_time.strftime('%H:%M:%S')} - {datetime.now().strftime('%H:%M:%S')}"
        )
        await status_msg.edit_text(result_text, parse_mode="Markdown")
        
    except Exception as e:
        error_text = f"❌ Ошибка при выполнении чистки: {str(e)}\n\nПопробуйте использовать меньший период или проверьте права бота."
        await status_msg.edit_text(error_text)
        logging.error(f"Cleanup error: {e}")


# --- Команда для просмотра недавних входов ---
@dp.message(Command("recent"))
async def show_recent_joins(message: types.Message):
    """Показывает последних зашедших участников (только для админов)"""
    chat_id = message.chat.id
    user_id = message.from_user.id
    
    if message.chat.type == ChatType.PRIVATE:
        await message.reply("❌ Эта команда работает только в группах.")
        return
    
    if not await is_user_admin(chat_id, user_id):
        await message.reply("❌ Эта команда доступна только администраторам.")
        return
    
    if chat_id not in user_join_tracker or not user_join_tracker[chat_id]:
        await message.reply("📊 Нет данных о недавних входах.")
        return
    
    # Показываем последние 10 входов
    recent = user_join_tracker[chat_id][-10:]
    text = "📊 **Последние входы в чат:**\n\n"
    
    for uid, ts in reversed(recent):
        try:
            user = await bot.get_chat(uid)
            name = user.full_name if hasattr(user, 'full_name') else f"User {uid}"
            time_str = ts.strftime("%H:%M:%S")
            text += f"• {name} — {time_str}\n"
        except:
            text += f"• User {uid} — {ts.strftime('%H:%M:%S')}\n"
    
    await message.reply(text, parse_mode="Markdown")


# --- Команда /start и /help ---
@dp.message(Command("start", "help"))
async def send_help(message: types.Message):
    """Отправляет список возможностей бота"""
    help_text = (
        "🛡️ **Raid Killer Bot** — профессиональная защита от рейдов и спама\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "👥 **Автозащита от рейда:**\n"
        "• Автоматически банит новых участников\n"
        "• Срабатывает: 3+ человек за 10 секунд\n"
        "• Не трогает существующих участников\n\n"
        "🖼️ **Антиспам (GIF/Стикеры):**\n"
        "• Отслеживает гифки и стикеры\n"
        "• 5 сообщений за 60 секунд = мут на 5 минут\n"
        "• Автоматическое ограничение прав\n\n"
        "🧹 **Ручная чистка (для админов):**\n"
        "• `/cleanup [5-60]` — удаляет новичков\n"
        "• Пример: `/cleanup 15` (за 15 минут)\n"
        "• `/recent` — показать последние входы\n\n"
        "⚙️ **Требования к боту:**\n"
        "• Бот должен быть администратором\n"
        "• Права: ban users, restrict members\n"
        "• Добавьте бота в группу и выдайте права\n\n"
        "📊 **Статистика работы:**\n"
        "• Все действия логируются\n"
        "• Уведомления о рейдах в чат\n"
        "• Защита работает 24/7\n\n"
        "💡 **Совет:** Бот не трогает администраторов, так что вы можете спокойно пользоваться чатом."
    )
    
    if message.chat.type != ChatType.PRIVATE:
        await message.reply("📩 **Инструкция отправлена в личные сообщения!**", parse_mode="Markdown")
    
    try:
        await message.answer(help_text, parse_mode="Markdown")
    except:
        await message.answer(help_text)


# --- Команда для проверки статуса бота ---
@dp.message(Command("status"))
async def show_status(message: types.Message):
    """Показывает текущий статус защиты"""
    if message.chat.type == ChatType.PRIVATE:
        await message.reply("🔍 Бот работает и готов к защите ваших групп!\n\nДобавьте бота в группу и выдайте права администратора.")
        return
    
    chat_id = message.chat.id
    
    try:
        bot_member = await bot.get_chat_member(chat_id, bot.id)
        if bot_member.status not in ["creator", "administrator"]:
            await message.reply("⚠️ **Бот не является администратором!**\n\nПожалуйста, выдайте права администратора для корректной работы защиты.", parse_mode="Markdown")
            return
        
        bot_info = await bot.get_me()
        
        # Получаем права бота
        permissions = []
        if bot_member.can_ban_members:
            permissions.append("✅ Бан участников")
        if bot_member.can_restrict_members:
            permissions.append("✅ Ограничение участников")
        
        status_text = (
            "🛡️ **Raid Killer - Статус защиты**\n\n"
            f"✅ **Бот в группе:** {message.chat.title}\n"
            f"✅ **Статус бота:** {bot_member.status}\n"
            f"🤖 **Имя бота:** {bot_info.full_name}\n\n"
            "**Права бота:**\n" + "\n".join(permissions) + "\n\n"
            "**Активные защиты:**\n"
            "• Анти-рейд: 🟢 активен (3/10 сек)\n"
            "• Анти-спам GIF/стикеры: 🟢 активен (5/60 сек)\n"
            "• Ручная чистка: 🟢 доступна\n\n"
            f"**Статистика трекеров:**\n"
            f"• Отслеживается входов: {len(user_join_tracker.get(chat_id, []))}\n"
            f"• Активных спам-трекеров: {sum(len(users) for users in spam_tracker[chat_id].values())}\n\n"
            "🔧 **Команды:**\n"
            "• /help — список всех команд\n"
            "• /cleanup [мин] — чистка новичков\n"
            "• /recent — показать последние входы\n"
            "• /status — этот статус"
        )
        await message.reply(status_text, parse_mode="Markdown")
        
    except Exception as e:
        await message.reply(f"❌ Ошибка проверки статуса: {str(e)}\n\nУбедитесь, что бот добавлен в группу и имеет права администратора.")
        logging.error(f"Status check error: {e}")


# --- Установка команд в меню бота ---
async def set_commands():
    """Устанавливает команды для меню бота"""
    commands = [
        BotCommand(command="start", description="Показать информацию о боте"),
        BotCommand(command="help", description="Помощь и список команд"),
        BotCommand(command="status", description="Статус защиты в группе"),
        BotCommand(command="cleanup", description="Чистка новеньких (админ)"),
        BotCommand(command="recent", description="Последние входы (админ)"),
    ]
    await bot.set_my_commands(commands)
    logging.info("Команды бота установлены")


# --- Обработка добавления бота в группу ---
@dp.my_chat_member()
async def on_bot_added(event: ChatMemberUpdated):
    """Приветствие при добавлении бота в группу"""
    if event.new_chat_member.status == "member" and event.old_chat_member.status in ["left", "kicked"]:
        chat_id = event.chat.id
        chat_title = event.chat.title or "Группа"
        
        welcome_text = (
            f"🛡️ **Raid Killer** активирован в группе **{chat_title}**!\n\n"
            f"✅ **Защита включена:**\n"
            f"• Анти-рейд: 3+ входа за 10 сек → автоматический бан\n"
            f"• Анти-спам: 5 GIF/стикеров за 60 сек → мут на 5 мин\n"
            f"• Ручная чистка: /cleanup [минуты]\n"
            f"• Просмотр входов: /recent\n\n"
            f"📝 **Важно:** Убедитесь, что у бота есть права на бан и ограничение участников!"
        )
        
        try:
            await bot.send_message(chat_id, welcome_text, parse_mode="Markdown")
            logging.info(f"Бот добавлен в группу {chat_title} ({chat_id})")
        except Exception as e:
            logging.error(f"Не удалось отправить приветствие в {chat_id}: {e}")


# --- Запуск бота ---
async def main():
    """Главная функция запуска бота"""
    await set_commands()
    
    logging.info("🚀 Бот Raid Killer запущен и готов к работе!")
    bot_info = await bot.get_me()
    logging.info(f"🤖 Имя бота: {bot_info.full_name}")
    logging.info(f"🆔 ID бота: {bot_info.id}")
    
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())