"""
bladeMod — savemod-бот для Telegram.
Работает через Автоматизацию чатов (Business) — только личные чаты.
Раз в несколько дней нужно выполнять задания BotoHub (см. botohub.py).
"""

import os
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import telebot

import business

token = os.environ['BOT_TOKEN']  # токен бота (@BotFather)
DB_PATH = os.environ.get('DB_PATH', 'bladeMod.db')
BOT_DESCRIPTION = "bladeMod, твой бесплатный savemod!"

bot = telebot.TeleBot(token)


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


def set_bot_description():
    try:
        bot.set_my_description(BOT_DESCRIPTION)
        bot.set_my_short_description(BOT_DESCRIPTION)
    except Exception as e:
        print(f"Bot description error: {e}")


def main():
    Thread(target=run_health_server, daemon=True).start()  # Render требует открытый порт
    set_bot_description()
    business.setup(bot, DB_PATH)
    print("bladeMod started!")
    while True:
        try:
            bot.infinity_polling(timeout=20, long_polling_timeout=30, allowed_updates=business.ALLOWED_UPDATES)
        except Exception as e:
            print(f"Bot polling error: {e}")
            time.sleep(10)


if __name__ == '__main__':
    main()
