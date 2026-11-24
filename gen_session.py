# Запусти ЛОКАЛЬНО один раз: python gen_session.py
# Введи api_id, api_hash, номер и код из Telegram. Получишь строку для переменной SESSION_STRING.
from telethon.sync import TelegramClient
from telethon.sessions import StringSession

api_id = int(input("api_id: "))
api_hash = input("api_hash: ").strip()

with TelegramClient(StringSession(), api_id, api_hash) as c:
    print("\nSESSION_STRING (никому не показывай):\n")
    print(c.session.save())
