"""
bladeMod — Telegram userbot
"""

import asyncio
import os
import sys
import sqlite3
from datetime import datetime
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.tl import types
from telethon.tl.types import PeerUser
import telebot
from threading import Thread
from http.server import BaseHTTPRequestHandler, HTTPServer
api_id = int(os.environ['API_ID'])  # my.telegram.org
api_hash = os.environ['API_HASH']  # my.telegram.org
token = os.environ['BOT_TOKEN']  # токен бота (@BotFather)
SESSION_STRING = os.environ.get('SESSION_STRING', '')  # строка сессии (см. gen_session.py)
DB_PATH = os.environ.get('DB_PATH', 'bladeMod.db')

client = TelegramClient(StringSession(SESSION_STRING) if SESSION_STRING else 'bladeMod', api_id, api_hash)
bot = telebot.TeleBot(token)


@bot.message_handler(commands=['start'])
def start_command(message):
    """Приветствие для пользователей Bot API бота."""
    bot.reply_to(
        message,
        "🗡 <b>bladeMod</b>\n\n"
        "Бот уведомлений для вашего Telegram userbot.\n\n"
        "Управление выполняется с подключённого личного аккаунта Telegram, "
        "а не командами этому боту. Напишите <code>.help</code> "
        "со своего подключённого аккаунта, чтобы увидеть список команд.",
        parse_mode='HTML'
    )

conn = sqlite3.connect(DB_PATH, check_same_thread=False)
cursor = conn.cursor()
cursor.execute('''CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, msg_id INTEGER, user_id INTEGER, chat_id INTEGER, text TEXT, date TEXT)''')
cursor.execute('''CREATE TABLE IF NOT EXISTS muted_users (user_id INTEGER PRIMARY KEY)''')
conn.commit()

stored_messages = {}
owner_id = None
muted_users = set()



async def get_user_info(user_id):
    try:
        user = await client.get_entity(user_id)
        username = user.username if user.username else ""
        name = f"{user.first_name or ''} {user.last_name or ''}".strip()
        return username, name, user
    except:
        return "", "Неизвестный пользователь", None


def send_bot_message_sync(text):
    try:
        bot.send_message(owner_id, text, parse_mode='HTML', disable_web_page_preview=True)
    except Exception as e:
        print(f"Bot send error: {e}")


async def send_bot_message(text):
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, send_bot_message_sync, text)


async def check_is_owner(event):
    return event.message.sender_id == owner_id


async def process_deleted_message(chat_id, user_id, msg_id):
    if user_id == owner_id:
        return
    cursor.execute('SELECT text FROM messages WHERE msg_id=? AND user_id=? AND chat_id=?', (msg_id, user_id, chat_id))
    row = cursor.fetchone()
    if row:
        original_text = row[0]
        username, name, user = await get_user_info(user_id)
        if username:
            link = f"https://t.me/{username}"
        else:
            link = f"tg://user?id={user_id}"
        message_text = f"🗑 Это сообщение было удалено\n\n<blockquote><a href=\"{link}\">{name}</a>\n{original_text}</blockquote>"
        await send_bot_message(message_text)
    cursor.execute('DELETE FROM messages WHERE msg_id=? AND user_id=? AND chat_id=?', (msg_id, user_id, chat_id))
    conn.commit()


async def process_edited_message(event):
    if event.message.out:
        return
    cursor.execute('SELECT text FROM messages WHERE msg_id=? AND user_id=? AND chat_id=?', (event.message.id, event.message.peer_id.user_id, event.message.chat_id))
    row = cursor.fetchone()
    if row:
        old_text = row[0]
        new_text = event.message.text or event.message.message or ""
        if new_text != old_text:
            username, name, user = await get_user_info(event.message.peer_id.user_id)
            if username:
                link = f"https://t.me/{username}"
            else:
                link = f"tg://user?id={event.message.peer_id.user_id}"
            message_text = f"🔏 <a href=\"{link}\">{name}</a> изменил сообщение.\n\nСтарый текст:\n<blockquote>{old_text}</blockquote>\nНовый текст:\n<blockquote>{new_text}</blockquote>"
            await send_bot_message(message_text)
            cursor.execute('UPDATE messages SET text=? WHERE msg_id=? AND user_id=? AND chat_id=?', (new_text, event.message.id, event.message.peer_id.user_id, event.message.chat_id))
            conn.commit()


@client.on(events.Raw(types.UpdateDeleteMessages))
async def raw_deleted_handler(event):
    try:
        for msg_id in event.messages:
            for (chat_id, stored_msg_id), text in list(stored_messages.items()):
                if stored_msg_id == msg_id:
                    cursor.execute('SELECT user_id FROM messages WHERE msg_id=? AND chat_id=?', (msg_id, chat_id))
                    row = cursor.fetchone()
                    if row:
                        user_id = row[0]
                        if user_id != owner_id:
                            username, name, user = await get_user_info(user_id)
                            if username:
                                link = f"https://t.me/{username}"
                            else:
                                link = f"tg://user?id={user_id}"
                            message_text = f"🗑 Это сообщение было удалено\n\n<blockquote><a href=\"{link}\">{name}</a>\n{text}</blockquote>"
                            await send_bot_message(message_text)
                        cursor.execute('DELETE FROM messages WHERE msg_id=? AND chat_id=?', (msg_id, chat_id))
                        conn.commit()
                        stored_messages.pop((chat_id, stored_msg_id), None)
                        break
    except Exception as e:
        print(f"Raw delete error: {e}")


@client.on(events.Raw(types.UpdateEditMessage))
async def raw_edit_handler(event):
    try:
        if hasattr(event, 'message'):
            msg = event.message
            if hasattr(msg, 'peer_id') and isinstance(msg.peer_id, PeerUser):
                peer = msg.peer_id
                cursor.execute('SELECT user_id FROM messages WHERE msg_id=? AND chat_id=?', (msg.id, peer.user_id))
                row = cursor.fetchone()
                if row:
                    user_id = row[0]
                    if user_id != owner_id:
                        old_text = stored_messages.get((peer.user_id, msg.id), '')
                        new_text = msg.text or msg.message or ''
                        if new_text and new_text != old_text:
                            username, name, user = await get_user_info(user_id)
                            if username:
                                link = f"https://t.me/{username}"
                            else:
                                link = f"tg://user?id={user_id}"
                            message_text = f"🔏 <a href=\"{link}\">{name}</a> изменил сообщение.\n\nСтарый текст:\n<blockquote>{old_text}</blockquote>\nНовый текст:\n<blockquote>{new_text}</blockquote>"
                            await send_bot_message(message_text)
                            cursor.execute('UPDATE messages SET text=? WHERE msg_id=? AND chat_id=?', (new_text, msg.id, peer.user_id))
                            conn.commit()
                            stored_messages[(peer.user_id, msg.id)] = new_text
    except Exception as e:
        print(f"Raw edit error: {e}")


@client.on(events.NewMessage(outgoing=True, pattern=r'^\.mute$'))
async def mute_handler(event):
    if not await check_is_owner(event):
        return
    try:
        reply_msg = await event.get_reply_message()
        if reply_msg and hasattr(reply_msg, 'sender_id') and reply_msg.sender_id:
            user_id = reply_msg.sender_id
            cursor.execute('SELECT user_id FROM muted_users WHERE user_id=?', (user_id,))
            if cursor.fetchone():
                await event.delete()
                return
            cursor.execute('INSERT OR IGNORE INTO muted_users (user_id) VALUES (?)', (user_id,))
            conn.commit()
            global muted_users
            muted_users.add(user_id)
            await event.edit('🔕 Помолчи.')
            print(f"Muted user {user_id}")
        else:
            await event.edit('💬 Использование: .mute (в ответ на сообщение)')
    except Exception as e:
        print(f"Mute error: {e}")
        await event.edit('💬 Использование: .mute (в ответ на сообщение)')


@client.on(events.NewMessage(outgoing=True, pattern=r'^\.unmute$'))
async def unmute_handler(event):
    if not await check_is_owner(event):
        return
    try:
        reply_msg = await event.get_reply_message()
        if reply_msg and hasattr(reply_msg, 'sender_id') and reply_msg.sender_id:
            user_id = reply_msg.sender_id
            cursor.execute('SELECT user_id FROM muted_users WHERE user_id=?', (user_id,))
            if not cursor.fetchone():
                await event.delete()
                return
            cursor.execute('DELETE FROM muted_users WHERE user_id=?', (user_id,))
            conn.commit()
            global muted_users
            muted_users.discard(user_id)
            await event.edit('🔔 Говори.')
            print(f"Unmuted user {user_id}")
        else:
            await event.edit('💬 Использование: .unmute (в ответ на сообщение)')
    except Exception as e:
        print(f"Unmute error: {e}")
        await event.edit('💬 Использование: .unmute (в ответ на сообщение)')


@client.on(events.NewMessage(incoming=True))
async def incoming_message_handler(event):
    if isinstance(event.message.peer_id, PeerUser) and not event.message.out:
        try:
            sender_id = event.message.sender_id
            if not sender_id:
                return
            
            cursor.execute('SELECT user_id FROM muted_users WHERE user_id=?', (sender_id,))
            if cursor.fetchone():
                await event.delete()
                print(f"Deleted message from muted user {sender_id}")
                return
                
            text = event.message.text or event.message.message or ""
            cursor.execute('INSERT OR REPLACE INTO messages (msg_id, user_id, chat_id, text, date) VALUES (?, ?, ?, ?, ?)',
                          (event.message.id, sender_id, event.message.chat_id, text, datetime.now().isoformat()))
            conn.commit()
            stored_messages[(event.message.chat_id, event.message.id)] = text
        except Exception as e:
            print(f"Store error: {e}")


@client.on(events.NewMessage(outgoing=True, pattern=r'^\.type '))
async def type_handler(event):
    if not await check_is_owner(event):
        return
    try:
        text = event.message.text[6:]
        if not text:
            await event.edit('💬 Использование: .type [текст]')
            return
        await event.edit(".")
        typed = ""
        for char in text:
            typed += char
            try:
                await event.edit(typed)
            except:
                pass
            await asyncio.sleep(0.5)
    except Exception as e:
        print(f"Type error: {e}")
        await event.edit('💬 Использование: .type [текст]')


@client.on(events.NewMessage(outgoing=True, pattern=r'^\.spam '))
async def spam_handler(event):
    if not await check_is_owner(event):
        return
    try:
        parts = event.message.text.split(' ', 2)
        if len(parts) < 2:
            await event.edit('💬 Использование: .spam [кол-во] [текст или реплай]')
            return
        
        try:
            count = int(parts[1])
        except ValueError:
            await event.edit('💬 Использование: .spam [кол-во] [текст или реплай]')
            return
            
        if count > 20:
            count = 20
        reply_msg = await event.get_reply_message()
        
        if not reply_msg and len(parts) < 3:
            await event.edit('💬 Использование: .spam [кол-во] [текст или реплай]')
            return
            
        await event.delete()
        
        for i in range(count):
            if reply_msg:
                await client.send_message(event.chat_id, message=reply_msg)
            elif len(parts) > 2:
                await client.send_message(event.chat_id, parts[2])
            await asyncio.sleep(0.3)
    except Exception as e:
        print(f"Spam error: {e}")


@client.on(events.NewMessage(outgoing=True, pattern=r'^\.info$'))
async def info_handler(event):
    if not await check_is_owner(event):
        return
    try:
        reply_msg = await event.get_reply_message()
        if reply_msg and hasattr(reply_msg, 'sender_id') and reply_msg.sender_id:
            user_id = reply_msg.sender_id
            username, name, user = await get_user_info(user_id)
            username_display = f"@{username}" if username else "Нет"
            full_name = name if name else "Неизвестно"
            
            info_text = f"""<blockquote>Metadata:
├ 👤 ID: <b>{user_id}</b>
├ ✈️ Username: <b>{username_display}</b>
└ 👁 Full Name: <b>{full_name}</b></blockquote>"""
            
            await event.edit(info_text, parse_mode='HTML')
        else:
            await event.edit('Ответьте на сообщение!')
    except Exception as e:
        print(f"Info error: {e}")
        await event.edit('Ответьте на сообщение!')


@client.on(events.NewMessage(outgoing=True, pattern=r'^\.help( .*)?$'))
async def help_handler(event):
    if not await check_is_owner(event):
        return
    
    args = event.message.text.split(' ', 1)
    if len(args) > 1:
        command = args[1].strip()
        if command == 'type':
            await event.edit('⚙️ Typer\n\n· .type — Анимация печати текста: .type [text]')
        elif command == 'spam':
            await event.edit('⚙️ Spam\n\n· .spam — Спам сообщений: .spam [кол-во] [текст или реплай]')
        elif command == 'mute':
            await event.edit('⚙️ Mute\n\n· .mute — Заглушить пользователя: .mute (в ответ на сообщение)\n· .unmute — Разглушить пользователя: .unmute (в ответ на сообщение)')
        elif command == 'info':
            await event.edit('⚙️ UserInfo\n\n· .info — Информация о пользователе: .info (в ответ на сообщение)')
        else:
            help_text = """<b>🗡 bladeMod — Команды</b>

<blockquote>▫️ Help: ( .help ) — Справка
▫️ Mute: ( .mute | .unmute ) — Помолчи
▫️ Spam: (.spam ) — Спам
▫️ Typer: ( .type ) — Набор текста
▫️ UserInfo: ( .info )</blockquote>

Справка по определенной команде: <code>.help [команда]</code>"""
            await event.edit(help_text, parse_mode='HTML')
    else:
        help_text = """<b>🗡 bladeMod — Команды</b>

<blockquote>▫️ Help: ( .help ) — Справка
▫️ Mute: ( .mute | .unmute ) — Помолчи
▫️ Spam: (.spam ) — Спам
▫️ Typer: ( .type ) — Набор текста
▫️ UserInfo: ( .info )</blockquote>

Справка по определенной команде: <code>.help [команда]</code>"""
        await event.edit(help_text, parse_mode='HTML')


@client.on(events.NewMessage(outgoing=True))
async def outgoing_message_handler(event):
    if isinstance(event.message.peer_id, PeerUser):
        try:
            text = event.message.text or event.message.message or ""
            sender_id = event.message.sender_id
            if sender_id:
                cursor.execute('INSERT OR REPLACE INTO messages (msg_id, user_id, chat_id, text, date) VALUES (?, ?, ?, ?, ?)',
                              (event.message.id, sender_id, event.message.chat_id, text, datetime.now().isoformat()))
                conn.commit()
                stored_messages[(event.message.chat_id, event.message.id)] = text
        except Exception as e:
            print(f"Store outgoing error: {e}")


@client.on(events.MessageEdited)
async def handler_message_edited(event):
    if isinstance(event.message.peer_id, PeerUser) and not event.message.out:
        await process_edited_message(event)


@client.on(events.MessageDeleted)
async def handler_message_deleted(event):
    if hasattr(event, 'original_update'):
        for msg in event.deleted_ids:
            cursor.execute('SELECT user_id, chat_id FROM messages WHERE msg_id=?', (msg,))
            row = cursor.fetchone()
            if row:
                user_id, chat_id = row
                await process_deleted_message(chat_id, user_id, msg)


async def load_muted_users():
    cursor.execute('SELECT user_id FROM muted_users')
    rows = cursor.fetchall()
    global muted_users
    muted_users = {row[0] for row in rows}


async def get_owner_id():
    me = await client.get_me()
    return me.id


BOT_DESCRIPTION = "bladeMod, твой бесплатный savemod!"


def set_bot_description():
    try:
        bot.set_my_description(BOT_DESCRIPTION)
        bot.set_my_short_description(BOT_DESCRIPTION)
    except Exception as e:
        print(f"Bot description error: {e}")


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'bladeMod is running')

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def run_health_server():
    port = int(os.environ.get('PORT', 10000))
    HTTPServer(('0.0.0.0', port), HealthHandler).serve_forever()


def get_telegram_retry_after(error):
    """Возвращает retry_after из ответа Telegram, если API ограничил запросы."""
    result_json = getattr(error, 'result_json', None)
    if isinstance(result_json, dict):
        parameters = result_json.get('parameters') or {}
        retry_after = parameters.get('retry_after')
        if retry_after is not None:
            try:
                return max(1, int(retry_after))
            except (TypeError, ValueError):
                pass

    # Резервный разбор текста ошибки для разных версий pyTelegramBotAPI.
    import re
    match = re.search(r'retry after (\d+)', str(error), re.IGNORECASE)
    if match:
        return max(1, int(match.group(1)))
    return None


def run_bot():
    import time

    # Описание — необязательная настройка. Не отправляем лишние запросы
    # к Telegram API при каждом перезапуске сервиса.
    if os.environ.get('UPDATE_BOT_DESCRIPTION', '').lower() in ('1', 'true', 'yes'):
        set_bot_description()

    retry_delay = 5
    print("Bot API polling loop started")

    while True:
        try:
            bot.polling(
                none_stop=False,
                interval=1,
                timeout=30,
                long_polling_timeout=20
            )
            retry_delay = 5
        except Exception as e:
            telegram_retry_after = get_telegram_retry_after(e)

            if telegram_retry_after is not None:
                # Telegram сам сообщает, сколько секунд нужно подождать.
                delay = telegram_retry_after + 1
                retry_delay = 5
                print(
                    f"Bot polling rate limited by Telegram (429). "
                    f"Retrying in {delay} seconds: {e}"
                )
            else:
                delay = retry_delay
                retry_delay = min(retry_delay * 2, 60)
                print(
                    f"Bot polling error. Retrying in {delay} seconds: {e}"
                )

            time.sleep(delay)



async def main():
    if os.environ.get('RENDER') and not SESSION_STRING:
        print("SESSION_STRING не задан: на Render нельзя войти по коду. Сгенерируй строку через gen_session.py")
        sys.exit(1)
    Thread(target=run_health_server, daemon=True).start()
    await client.start()
    global owner_id
    owner_id = await get_owner_id()
    await load_muted_users()
    print(f"bladeMod started! User ID: {owner_id}")
    print(f"Muted users loaded: {len(muted_users)}")
    
    bot_thread = Thread(target=run_bot, daemon=True)
    bot_thread.start()
    await client.run_until_disconnected()

if __name__ == '__main__':
    asyncio.run(main())