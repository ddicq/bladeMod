"""
bladeMod — «богатые» сообщения Telegram (Bot API 10.3+: таблицы и кнопки внутри текста).

pyTelegramBotAPI пока не умеет sendRichMessage, поэтому вызываем Bot API напрямую.
Если Telegram отклоняет сообщение (или метод недоступен), клиент возвращает None/False —
и бот показывает тот же экран обычным сообщением с inline-кнопками.
Отключить совсем: переменная окружения RICH_UI=0.
"""

import os
import time

import requests

ENABLED = os.environ.get('RICH_UI', '1') != '0'


class RichClient:
    def __init__(self, token):
        self.token = token
        self.fails = 0
        self.disabled_until = 0

    def available(self):
        return ENABLED and bool(self.token) and time.time() >= self.disabled_until

    def _call(self, method, payload):
        r = requests.post(f'https://api.telegram.org/bot{self.token}/{method}', json=payload, timeout=15)
        data = r.json()
        if not data.get('ok'):
            raise RuntimeError(data.get('description', f'HTTP {r.status_code}'))
        return data['result']

    def send(self, chat_id, html):
        """Отправляет rich-сообщение. Возвращает Message (dict) или None, если не вышло."""
        if not self.available():
            return None
        try:
            res = self._call('sendRichMessage', {'chat_id': chat_id, 'rich_message': {'html': html}})
            self.fails = 0
            return res
        except Exception as e:
            self.fails += 1
            text = str(e).lower()
            print(f"sendRichMessage failed ({self.fails}): {e}")
            if 'not found' in text or 'method' in text or self.fails >= 3:
                # метод недоступен или разметка стабильно не проходит — на время переходим на обычный вид
                self.disabled_until = time.time() + 3600
                self.fails = 0
                print("Rich UI отключён на 1 час, используем обычные кнопки")
            return None

    def edit(self, chat_id, message_id, html):
        """Меняет текст сообщения на rich. True — получилось (или текст не изменился)."""
        if not self.available():
            return False
        try:
            self._call('editMessageText', {'chat_id': chat_id, 'message_id': message_id,
                                           'rich_message': {'html': html}})
            return True
        except Exception as e:
            if 'not modified' in str(e).lower():
                return True
            return False
