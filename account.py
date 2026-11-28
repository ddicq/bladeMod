"""
bladeMod — управление профилем подключённого аккаунта (Business Bot API).

Нужны права бота в «Автоматизации чатов»: менять имя, био и фото профиля.
Вызываем Bot API напрямую — это надёжнее, чем зависеть от версии библиотеки.
"""

import json

import requests


def api(token, method, data=None, files=None):
    r = requests.post(f'https://api.telegram.org/bot{token}/{method}', data=data, files=files, timeout=30)
    j = r.json()
    if not j.get('ok'):
        raise RuntimeError(j.get('description', f'HTTP {r.status_code}'))
    return j['result']


def set_name(token, conn_id, first_name, last_name=''):
    return api(token, 'setBusinessAccountName', {
        'business_connection_id': conn_id,
        'first_name': (first_name or '')[:64],
        'last_name': (last_name or '')[:64],
    })


def set_bio(token, conn_id, bio):
    return api(token, 'setBusinessAccountBio', {
        'business_connection_id': conn_id,
        'bio': (bio or '')[:140],
    })


def set_photo(token, conn_id, photo_bytes):
    return api(token, 'setBusinessAccountProfilePhoto', {
        'business_connection_id': conn_id,
        'photo': json.dumps({'type': 'static', 'photo': 'attach://pic'}),
    }, files={'pic': ('photo.jpg', photo_bytes)})


def remove_photo(token, conn_id):
    return api(token, 'removeBusinessAccountProfilePhoto', {'business_connection_id': conn_id})
