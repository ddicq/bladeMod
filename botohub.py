"""
bladeMod — клиент BotoHub (https://botohub.me/integration).

Используется метод /get-tasks-extended: список спонсоров, закреплённых за пользователем,
с признаком выполнения по каждому. Доступ открывается, когда completed=true или skip=true.
Ключ берётся из переменной окружения BOTOHUB_TOKEN (в коде его нет).
"""

import os

import requests

URL = 'https://botohub.me/get-tasks-extended'
TOKEN = os.environ.get('BOTOHUB_TOKEN', '')
MAX_SPONSORS = int(os.environ.get('BOTOHUB_MAX_OP', '3'))


def enabled():
    return bool(TOKEN)


def check(user_id):
    """
    Возвращает (статус, задания):
      'ok'      — все задания выполнены (или спонсоров нет) — доступ можно открыть;
      'pending' — есть невыполненные задания; задания = [{'url', 'completed'}, ...];
      'error'   — BotoHub недоступен / ошибка ключа (пользователя не блокируем).
    """
    if not TOKEN:
        print("BOTOHUB_TOKEN не задан — проверка заданий отключена")
        return 'ok', []
    try:
        r = requests.post(
            URL,
            headers={'Auth': TOKEN, 'Content-Type': 'application/json'},
            json={'chat_id': int(user_id), 'max_op': MAX_SPONSORS},
            timeout=10,
        )
        if r.status_code != 200:
            print(f"BotoHub HTTP {r.status_code}: {r.text[:200]}")
            return 'error', []
        data = r.json()
    except Exception as e:
        print(f"BotoHub error: {e}")
        return 'error', []

    tasks = data.get('tasks') or []
    if data.get('completed') or data.get('skip') or not tasks:
        return 'ok', tasks
    return 'pending', tasks
