"""
bladeMod — savemod-бот для всех (только личные чаты).

Человек подключает бота в Настройки → Аккаунт → Автоматизация чатов (Telegram Business) —
бот видит удалённые и изменённые сообщения выбранных личных чатов.
Бот НЕ получает доступ к аккаунту, паролям или кодам входа.

Доступ: раз в ACCESS_DAYS дней нужно выполнить задания спонсоров BotoHub.
"""

import html
import io
import os
import re
import sqlite3
import threading
import time

from telebot import types

import account
import botohub
import rich_api
import ui

ALLOWED_UPDATES = [
    'message',
    'callback_query',
    'business_connection',
    'business_message',
    'edited_business_message',
    'deleted_business_messages',
]

MEDIA_TYPES = ['photo', 'video', 'document', 'audio', 'voice', 'video_note', 'sticker', 'animation']
ALL_CONTENT = ['text'] + MEDIA_TYPES
CACHE_DAYS = 7
ACCESS_DAYS = int(os.environ.get('ACCESS_DAYS', '4'))  # раз в сколько дней нужно проходить задания BotoHub
ADMIN_IDS = {int(x) for x in os.environ.get('ADMIN_IDS', '').replace(' ', '').split(',') if x.isdigit()}


def setup(bot, db_path):
    db = sqlite3.connect(db_path, check_same_thread=False)
    lock = threading.Lock()
    state = {'username': None, 'inserts': 0, 'lock_notice': {}, 'saved': set()}

    # ───────────── база ─────────────
    def q(sql, args=(), fetch=None):
        with lock:
            cur = db.execute(sql, args)
            res = None
            if fetch == 'one':
                res = cur.fetchone()
            elif fetch == 'all':
                res = cur.fetchall()
            db.commit()
            return res

    q('''CREATE TABLE IF NOT EXISTS bm_users (
        user_id INTEGER PRIMARY KEY, chat_id INTEGER,
        notify_deleted INTEGER DEFAULT 1, notify_edited INTEGER DEFAULT 1, notify_saved INTEGER DEFAULT 1,
        deleted_count INTEGER DEFAULT 0, edited_count INTEGER DEFAULT 0,
        joined INTEGER)''')
    try:
        q('ALTER TABLE bm_users ADD COLUMN notify_saved INTEGER DEFAULT 1')
    except sqlite3.OperationalError:
        pass
    q('''CREATE TABLE IF NOT EXISTS bm_access (user_id INTEGER PRIMARY KEY, verified_until INTEGER)''')
    q('''CREATE TABLE IF NOT EXISTS bm_connections (
        connection_id TEXT PRIMARY KEY, user_id INTEGER, user_chat_id INTEGER, is_enabled INTEGER)''')
    for col in ('can_reply', 'can_delete'):
        try:
            q(f'ALTER TABLE bm_connections ADD COLUMN {col} INTEGER DEFAULT 1')
        except sqlite3.OperationalError:
            pass
    q('''CREATE TABLE IF NOT EXISTS bm_profile_backup (
        user_id INTEGER PRIMARY KEY, first_name TEXT, last_name TEXT, bio TEXT, photo BLOB, photo_count INTEGER)''')
    q('''CREATE TABLE IF NOT EXISTS bm_muted (owner_id INTEGER, user_id INTEGER, PRIMARY KEY (owner_id, user_id))''')
    q('''CREATE TABLE IF NOT EXISTS bm_messages (
        connection_id TEXT, chat_id INTEGER, msg_id INTEGER,
        sender_id INTEGER, sender_username TEXT, sender_name TEXT,
        kind TEXT, text TEXT, file_id TEXT, date INTEGER,
        PRIMARY KEY (connection_id, chat_id, msg_id))''')

    # ───────────── помощники ─────────────
    def bot_username():
        if not state['username']:
            try:
                state['username'] = bot.get_me().username
            except Exception as e:
                print(f"get_me error: {e}")
        return state['username'] or 'бот'

    def ensure_user(user_id, chat_id):
        q('INSERT OR IGNORE INTO bm_users (user_id, chat_id, joined) VALUES (?, ?, ?)',
          (user_id, chat_id, int(time.time())))
        q('UPDATE bm_users SET chat_id=? WHERE user_id=?', (chat_id, user_id))

    def rights_of(c):
        r = getattr(c, 'rights', None)
        if r is not None:
            return (1 if getattr(r, 'can_reply', False) else 0,
                    1 if getattr(r, 'can_delete_all_messages', False) else 0)
        return (1 if getattr(c, 'can_reply', True) else 0, 0)

    def save_connection(c):
        user_id = c.user.id
        chat_id = c.user_chat_id
        enabled = 1 if getattr(c, 'is_enabled', True) else 0
        can_reply, can_delete = rights_of(c)
        q('INSERT OR REPLACE INTO bm_connections (connection_id, user_id, user_chat_id, is_enabled, can_reply, can_delete) '
          'VALUES (?, ?, ?, ?, ?, ?)', (c.id, user_id, chat_id, enabled, can_reply, can_delete))
        ensure_user(user_id, chat_id)
        return user_id, chat_id, enabled

    def connection_info(conn_id):
        row = q('SELECT user_id, user_chat_id, is_enabled FROM bm_connections WHERE connection_id=?',
                (conn_id,), 'one')
        if row:
            return row
        try:  # после рестарта база может быть пустой — восстанавливаем у Telegram
            return save_connection(bot.get_business_connection(conn_id))
        except Exception as e:
            print(f"Unknown business connection {conn_id}: {e}")
            return None

    SETTING_COLS = {'del': 'notify_deleted', 'edit': 'notify_edited', 'save': 'notify_saved'}

    def get_settings(user_id):
        row = q('SELECT notify_deleted, notify_edited, notify_saved FROM bm_users WHERE user_id=?',
                (user_id,), 'one') or (1, 1, 1)
        return dict(zip(SETTING_COLS.keys(), row))

    def safe_send(chat_id, text, **kw):
        try:
            return bot.send_message(chat_id, text, parse_mode='HTML', disable_web_page_preview=True, **kw)
        except Exception as e:
            print(f"Send error to {chat_id}: {e}")

    def extract(m):
        kind = m.content_type
        if kind == 'photo':
            return kind, m.photo[-1].file_id
        if kind in MEDIA_TYPES:
            return kind, getattr(m, kind).file_id
        return 'text', None

    def sender_of(m):
        u = m.from_user
        name = f"{u.first_name or ''} {u.last_name or ''}".strip()
        return u.id, u.username or '', name

    def same_text(a, b):
        """Тексты считаются одинаковыми, если различаются только пробелами/переносами."""
        return ' '.join((a or '').split()) == ' '.join((b or '').split())

    def cleanup():
        state['inserts'] += 1
        if state['inserts'] % 200 == 0:
            q('DELETE FROM bm_messages WHERE date < ?', (int(time.time()) - CACHE_DAYS * 86400,))

    def resend_media(chat_id, kind, file_id):
        """Отправляет медиа по file_id; если не вышло — скачивает и загружает заново."""
        try:
            getattr(bot, f'send_{kind}')(chat_id, file_id)
        except Exception as e:
            print(f"Send by file_id failed ({e}), re-uploading")
            try:
                data = bot.download_file(bot.get_file(file_id).file_path)
                getattr(bot, f'send_{kind}')(chat_id, io.BytesIO(data))
            except Exception as e2:
                print(f"Resend media error: {e2}")
                safe_send(chat_id, "⚠️ Не удалось переслать это медиа.")

    # ───────────── доступ: задания BotoHub раз в ACCESS_DAYS дней ─────────────
    def access_until(user_id):
        row = q('SELECT verified_until FROM bm_access WHERE user_id=?', (user_id,), 'one')
        return row[0] if row else 0

    def has_access(user_id):
        return user_id in ADMIN_IDS or access_until(user_id) > time.time()

    def grant(user_id, seconds):
        q('INSERT OR REPLACE INTO bm_access VALUES (?, ?)', (user_id, int(time.time()) + seconds))

    # ───────────── показ экранов: rich (новые кнопки) → запасной обычный вид ─────────────
    rich = rich_api.RichClient(getattr(bot, 'token', ''))
    B = ui.B

    def btn(text, data=None, style=None, **kw):
        """Inline-кнопка с цветом (Bot API 9.4: primary — синяя, success — зелёная, danger — красная)."""
        if style:
            try:
                return types.InlineKeyboardButton(text, callback_data=data, style=style, **kw)
            except TypeError:  # старая версия библиотеки — без цвета
                pass
        return types.InlineKeyboardButton(text, callback_data=data, **kw)

    def kb_from(screen):
        kb = types.InlineKeyboardMarkup()
        for row in screen.rows:
            buttons = []
            for b in row:
                if b.get('url'):
                    buttons.append(types.InlineKeyboardButton(b['text'], url=b['url']))
                elif b.get('copy'):
                    try:
                        buttons.append(btn(b['text'], None, b.get('style'),
                                           copy_text=types.CopyTextButton(text=b['copy'])))
                    except Exception as e:
                        print(f"copy_text button error: {e}")
                else:
                    buttons.append(btn(b['text'], b['data'], b.get('style')))
            if buttons:
                kb.row(*buttons)
        return kb

    def send_screen(chat_id, screen):
        if rich.send(chat_id, ui.render_rich(screen)):
            return
        safe_send(chat_id, ui.render_classic(screen), reply_markup=kb_from(screen))

    def show_screen(call, screen, answer=True):
        """Заменяет сообщение с кнопкой на новый экран (то же сообщение, без дублей)."""
        chat, mid = call.message.chat.id, call.message.message_id
        done = rich.edit(chat, mid, ui.render_rich(screen))
        if not done:
            try:
                bot.edit_message_text(ui.render_classic(screen), chat, mid, parse_mode='HTML',
                                      reply_markup=kb_from(screen), disable_web_page_preview=True)
                done = True
            except Exception as e:
                if 'not modified' in str(e):
                    done = True
                else:
                    print(f"Edit screen error: {e}")
        if not done:  # не получилось отредактировать — заменяем сообщение новым
            try:
                bot.delete_message(chat, mid)
            except Exception:
                pass
            send_screen(chat, screen)
        if answer:
            try:
                bot.answer_callback_query(call.id)
            except Exception:
                pass

    # ───────────── экраны (у каждого сообщения свои кнопки) ─────────────
    def is_connected(user_id):
        return bool(q('SELECT 1 FROM bm_connections WHERE user_id=? AND is_enabled=1', (user_id,), 'one'))

    def home_screen(user_id, extra=None):
        connected = is_connected(user_id)
        lines = ["✦ Я запоминаю сообщения из твоих личных чатов и присылаю их сюда, "
                 "если собеседник <b>удалил</b> или <b>изменил</b> сообщение."]
        lines.append("🟢 <b>Подключён</b> — слежу за выбранными чатами" if connected else
                     "⚪️ <b>Не подключён</b> — подключи бота в «Автоматизации чатов»")
        if extra:
            lines.append(extra)
        rows = []
        if not connected:  # когда уже подключён — кнопки «Подключить» нет
            rows.append([B('🔌  Подключить бота', 'm:connect', style='primary')])
        rows.append([B('⚙️ Настройки', 'm:settings'), B('📊 Статистика', 'm:stats')])
        rows.append([B('⌨️ Команды', 'm:cmds', style='success'), B('💬 Помощь', 'm:help')])
        return ui.Screen('🗡 bladeMod · твой бесплатный savemod', lines, rows=rows)

    def connect_screen():
        uname = '@' + bot_username()
        lines = [
            "❶ Открой <b>Настройки</b> Telegram\n"
            "❷ <b>Аккаунт</b> → <b>Автоматизация чатов</b>\n"
            "     <i>(или Telegram для бизнеса → Чат-боты)</i>\n"
            f"❸ Вставь <code>{uname}</code> и выбери чаты\n"
            "❹ Включи права: <b>отвечать</b> и <b>удалять</b> сообщения\n"
            "❺ Нажми <b>Start</b> в этом боте, чтобы я мог писать тебе",
            "🆓 Premium не нужен — с мая 2026 это доступно всем. Нет пункта в настройках — обнови Telegram.",
            "🔒 Я не вижу пароль и коды входа — только чаты, которые ты сам выбрал.",
        ]
        return ui.Screen('🔌 Как подключить', lines, rows=[
            [B('📋  Скопировать ' + uname, style='primary', copy=uname)],
            [B('❮ В меню', 'm:home')],
        ])

    def stats_screen(user_id):
        row = q('SELECT deleted_count, edited_count, joined FROM bm_users WHERE user_id=?', (user_id,), 'one')
        dc, ec, joined = row if row else (0, 0, None)
        cached = q('''SELECT COUNT(*) FROM bm_messages WHERE connection_id IN
                      (SELECT connection_id FROM bm_connections WHERE user_id=?)''', (user_id,), 'one')[0]
        left = max(0, access_until(user_id) - int(time.time()))
        access = '∞' if user_id in ADMIN_IDS else (f"{left // 86400} д {left % 86400 // 3600} ч" if left else 'закрыт')
        since = ui.fmt_time(joined) if joined else '—'
        return ui.Screen('📊 Статистика', table=[
            ('🗑 Удалённых', dc), ('✏️ Изменённых', ec), ('💾 В памяти', cached),
            ('🔓 Доступ ещё', access), ('📅 С нами с', since)],
            rows=[[B('⚙️ Настройки', 's:open')], [B('❮ В меню', 'm:home')]])

    def help_screen():
        lines = [
            "🗑 Собеседник удалил сообщение — пришлю текст и медиа\n"
            "✏️ Собеседник изменил сообщение — покажу «было / стало» (только текст, без форматирования)\n"
            "📥 Ответь любым сообщением на одноразовое или временное фото/видео — пришлю его тебе в личку\n"
            "👤 Слежу только за личными чатами с людьми — не за группами, каналами и ботами",
            "ℹ️ Сообщения хранятся 7 дней. То, что было до подключения, я не вижу.",
            f"🔓 Раз в {ACCESS_DAYS} дн. нужно выполнить задания спонсоров — это бесплатно.",
            "⏱ Писать от твоего имени бот может только в чатах, где собеседник писал за последние 24 часа "
            "(правило Telegram).",
        ]
        return ui.Screen('💬 Помощь', lines, rows=[[B('⌨️ Команды', 'm:cmds', style='success')],
                                                  [B('❮ В меню', 'm:home')]])

    def cmds_screen():
        return ui.Screen('⌨️ Команды в чатах', ["Пиши прямо в любом подключённом чате:"],
                         table=[('.mute/.unmute', 'заглушить/вернуть'), ('.spam N текст', 'до 100 раз'),
                                ('.type текст', 'печать по буквам'), ('.info', 'профиль собеседника'),
                                ('.clone', 'копия профиля'), ('.backclone', 'вернуть свой'),
                                ('.help', 'справка')],
                         table_right=False,
                         note="Команды работают в чате с собеседником, отвечать на сообщение не нужно. "
                              "Для <code>.mute</code> нужно право «удалять сообщения», для <code>.clone</code> — "
                              "права менять имя, био и фото.",
                         rows=[[B('❮ В меню', 'm:home')]])

    def settings_screen(user_id):
        s = get_settings(user_id)

        def tog(label, key):
            on = s[key]
            return B(('🟢 ' if on else '🔴 ') + label, 's:' + key, style='success' if on else 'danger')

        return ui.Screen('⚙️ Настройки', [
            "Что присылать — нажми, чтобы включить или выключить.",
            "📥 <b>Сохранение по ответу</b>: ответь любым сообщением на одноразовое или временное фото/видео — "
            "я пришлю его тебе в личку.",
            "ℹ️ Бот следит только за личными чатами с людьми, выбранными в «Автоматизации чатов»."],
            rows=[[tog('Удалённые', 'del'), tog('Изменённые', 'edit')],
                  [tog('Сохранять по ответу', 'save')],
                  [B('❮ В меню', 'm:home')]])

    def gate_screen(tasks):
        rows = [[B(f"{'✅' if t.get('completed') else '🎯'} Задание {i}", url=t['url'])]
                for i, t in enumerate(tasks, 1)]
        rows.append([B('✅  Проверить', 'g:check', style='success')])
        return ui.Screen('🔒 Нужно выполнить задания', [
            f"Бот бесплатный, но раз в <b>{ACCESS_DAYS} дн.</b> нужно выполнить задания спонсоров: "
            "подпишись и нажми «Проверить».",
            "Доступ откроется сразу после проверки."], rows=rows)

    def welcome_screen(can_reply, can_delete):
        mark = lambda v: '✔' if v else '✘'
        lines = ["✦ Теперь я слежу за выбранными чатами и сохраняю удалённые и изменённые сообщения собеседников."]
        if not (can_reply and can_delete):
            lines.append("⚠️ Включи недостающие права: Настройки → Аккаунт → Автоматизация чатов.")
        return ui.Screen('✅ bladeMod подключён', lines, table=[
            ('Отвечать от имени', mark(can_reply)), ('Удалять сообщения', mark(can_delete))],
            rows=[[B('⌨️ Команды', 'm:cmds', style='success'), B('⚙️ Настройки', 's:open')]])

    def card_kb(username):
        row = [B('🗑 Скрыть', 'x:del')]
        if username:
            row.append(B('👤 Профиль', url=f'https://t.me/{username}'))
        return kb_from(ui.Screen('', rows=[row]))

    def lock_notice(user_id, chat_id):
        """Раз в 12 часов напоминаем, что доступ закрыт (содержимое чатов при этом не показываем)."""
        if time.time() - state['lock_notice'].get(user_id, 0) < 12 * 3600:
            return
        state['lock_notice'][user_id] = time.time()
        send_screen(chat_id, ui.Screen('🔒 Доступ закрыт', [
            "Пока не выполнены задания спонсоров, я не слежу за твоими чатами."],
            rows=[[B('🔓  Открыть задания', 'g:open', style='primary')]]))

    def ensure_access(uid, chat_id, call=None):
        """True — доступ есть. Иначе показывает окно с заданиями BotoHub и возвращает False."""
        if has_access(uid):
            return True
        status, tasks = botohub.check(uid)
        if status == 'ok':
            grant(uid, ACCESS_DAYS * 86400)
            return True
        if status == 'error':
            grant(uid, 3600)  # BotoHub недоступен — не блокируем, перепроверим через час
            return True
        if call:
            show_screen(call, gate_screen(tasks))
        else:
            send_screen(chat_id, gate_screen(tasks))
        return False

    # ───────────── команды и кнопки бота ─────────────
    @bot.message_handler(commands=['start', 'menu'], chat_types=['private'])
    def cmd_start(m):
        ensure_user(m.from_user.id, m.chat.id)
        if ensure_access(m.from_user.id, m.chat.id):
            send_screen(m.chat.id, home_screen(m.from_user.id))

    @bot.message_handler(commands=['help'], chat_types=['private'])
    def cmd_help(m):
        if ensure_access(m.from_user.id, m.chat.id):
            send_screen(m.chat.id, help_screen())

    @bot.message_handler(commands=['stats'], chat_types=['private'])
    def cmd_stats(m):
        ensure_user(m.from_user.id, m.chat.id)
        if ensure_access(m.from_user.id, m.chat.id):
            send_screen(m.chat.id, stats_screen(m.from_user.id))

    @bot.message_handler(commands=['settings'], chat_types=['private'])
    def cmd_settings(m):
        ensure_user(m.from_user.id, m.chat.id)
        if ensure_access(m.from_user.id, m.chat.id):
            send_screen(m.chat.id, settings_screen(m.from_user.id))

    @bot.callback_query_handler(func=lambda c: c.data and c.data[:2] in ('m:', 's:', 'g:', 'x:'))
    def on_callback(c):
        uid = c.from_user.id
        d = c.data
        if d == 'x:del':  # «Скрыть» — убирает это уведомление из чата с ботом
            try:
                bot.delete_message(c.message.chat.id, c.message.message_id)
            except Exception as e:
                print(f"Hide error: {e}")
            try:
                bot.answer_callback_query(c.id)
            except Exception:
                pass
            return
        ensure_user(uid, c.message.chat.id)
        if d == 'g:check':
            status, tasks = botohub.check(uid)
            if status == 'pending':
                show_screen(c, gate_screen(tasks), answer=False)
                try:
                    bot.answer_callback_query(c.id, 'Выполни все задания и нажми «Проверить» ещё раз',
                                              show_alert=True)
                except Exception:
                    pass
                return
            seconds = 3600 if status == 'error' else ACCESS_DAYS * 86400
            grant(uid, seconds)
            show_screen(c, home_screen(uid, f"✅ Доступ открыт до <b>{ui.fmt_time(time.time() + seconds)}</b>"))
            return
        if not ensure_access(uid, c.message.chat.id, c):
            return
        if d in ('m:home', 'g:open'):
            show_screen(c, home_screen(uid))
        elif d == 'm:connect':
            show_screen(c, connect_screen())
        elif d == 'm:cmds':
            show_screen(c, cmds_screen())
        elif d == 'm:stats':
            show_screen(c, stats_screen(uid))
        elif d == 'm:help':
            show_screen(c, help_screen())
        elif d in ('m:settings', 's:open'):
            show_screen(c, settings_screen(uid))
        elif d[2:] in SETTING_COLS:
            col = SETTING_COLS[d[2:]]
            q(f'UPDATE bm_users SET {col} = 1 - {col} WHERE user_id=?', (uid,))
            show_screen(c, settings_screen(uid))

    # ───────────── Business-события ─────────────
    @bot.business_connection_handler(func=lambda c: True)
    def on_connection(c):
        user_id, chat_id, enabled = save_connection(c)
        if enabled:
            if not ensure_access(user_id, chat_id):
                return  # покажет окно с заданиями
            can_reply, can_delete = rights_of(c)
            send_screen(chat_id, welcome_screen(can_reply, can_delete))
        else:
            safe_send(chat_id, "🔌 <b>bladeMod отключён.</b>\nПодключить снова — Настройки → Аккаунт → Автоматизация чатов.")

    # ───────────── команды в чатах (.type .spam .mute .info .clone .help) ─────────────
    CMD_RE = re.compile(r'^\.(help|info|mute|unmute|type|spam|clone|backclone)(?:\s+(.*))?$', re.S | re.I)

    def b_delete(conn_id, msg_id):
        try:
            bot.delete_business_messages(conn_id, [msg_id])
            return True
        except Exception as e:
            print(f"Business delete error: {e}")
            return False

    def b_send(conn_id, chat_id, text, **kw):
        return bot.send_message(chat_id, text, business_connection_id=conn_id, **kw)

    def b_send_retry(conn_id, chat_id, text):
        """Отправка с ожиданием, если Telegram просит подождать (flood limit)."""
        for _ in range(6):
            try:
                return b_send(conn_id, chat_id, text)
            except Exception as e:
                wait = re.search(r'retry after (\d+)', str(e), re.I)
                if not wait:
                    raise
                time.sleep(int(wait.group(1)) + 1)
        raise RuntimeError('Telegram ограничил частоту отправки')

    # ── профиль: .clone / .backclone ──
    def fetch_profile(user_id, chat_obj=None):
        """Имя, био и фото пользователя — всё, что Telegram позволяет боту увидеть."""
        first = last = bio = None
        try:
            ch = bot.get_chat(user_id)
            first, last, bio = ch.first_name, ch.last_name, getattr(ch, 'bio', None)
        except Exception as e:
            print(f"get_chat({user_id}) error: {e}")
        if not first and chat_obj is not None:
            first, last = chat_obj.first_name, chat_obj.last_name
        photo, count = None, 0
        try:
            ph = bot.get_user_profile_photos(user_id, limit=1)
            count = ph.total_count or 0
            if count and ph.photos:
                photo = bot.download_file(bot.get_file(ph.photos[0][-1].file_id).file_path)
        except Exception as e:
            print(f"profile photo({user_id}) error: {e}")
        return {'first': first, 'last': last or '', 'bio': bio, 'photo': photo, 'count': count}

    def missing_rights(cid):
        """Каких прав на изменение профиля не хватает боту."""
        out = []
        try:
            r = getattr(bot.get_business_connection(cid), 'rights', None)
            if r is not None:
                for attr, label in (('can_edit_name', 'имя'), ('can_edit_bio', 'био'),
                                    ('can_edit_profile_photo', 'фото профиля')):
                    if not getattr(r, attr, False):
                        out.append(label)
        except Exception as e:
            print(f"rights check error: {e}")
        return out

    def run_steps(steps, label, fn):
        try:
            fn()
            steps.append(f"✅ {label}")
            return True
        except Exception as e:
            steps.append(f"⚠️ {label}: {html.escape(str(e))[:90]}")
            return False

    def do_clone(m, owner_id, notice_chat, cid):
        miss = missing_rights(cid)
        if miss:
            return safe_send(notice_chat, "⚠️ Для <code>.clone</code> включи в «Автоматизации чатов» права: <b>"
                             + ', '.join(miss) + "</b>.")
        target = fetch_profile(m.chat.id, m.chat)
        if not target['first']:
            return safe_send(notice_chat, "⚠️ Не удалось получить профиль собеседника.")
        row = q('SELECT first_name, last_name, bio, photo, photo_count FROM bm_profile_backup WHERE user_id=?',
                (owner_id,), 'one')
        if not row:  # резервная копия своего профиля — только если её ещё нет (повторный .clone её не затирает)
            own = fetch_profile(owner_id)
            if not own['first']:
                return safe_send(notice_chat, "⚠️ Не вижу твой профиль для резервной копии. "
                                 "Открой бота, нажми Start и повтори.")
            q('INSERT OR REPLACE INTO bm_profile_backup VALUES (?, ?, ?, ?, ?, ?)',
              (owner_id, own['first'], own['last'], own['bio'], own['photo'], own['count']))
            row = (own['first'], own['last'], own['bio'], own['photo'], own['count'])
            caption = (f"💾 <b>Резервная копия твоего профиля</b>\nИмя: {html.escape((own['first'] + ' ' + own['last']).strip())}\n"
                       f"Био: {html.escape(own['bio']) if own['bio'] else '—'}\n\n"
                       "Если бот перезапустится, верни профиль вручную по этой копии. "
                       "Автоматически — командой <code>.backclone</code>.")
            try:
                if own['photo']:
                    bot.send_photo(notice_chat, io.BytesIO(own['photo']), caption=caption, parse_mode='HTML')
                else:
                    safe_send(notice_chat, caption)
            except Exception as e:
                print(f"backup message error: {e}")
                safe_send(notice_chat, caption)
        _, _, own_bio, own_photo, own_count = row
        tok, steps = bot.token, []
        run_steps(steps, 'Имя', lambda: account.set_name(tok, cid, target['first'], target['last']))
        if target['bio'] is None:
            steps.append('➖ Био: скрыто или недоступно')
        elif own_bio is None:
            steps.append('➖ Био: не вижу твоё, чтобы вернуть — пропущено')
        else:
            run_steps(steps, 'Био', lambda: account.set_bio(tok, cid, target['bio']))
        if not target['photo']:
            steps.append('➖ Фото: у собеседника нет или скрыто')
        elif own_count and not own_photo:
            steps.append('➖ Фото: не смог сохранить твоё — пропущено')
        else:
            run_steps(steps, 'Фото', lambda: account.set_photo(tok, cid, target['photo']))
        safe_send(notice_chat, "🎭 <b>Профиль скопирован</b>\n" + ui.LINE + "\n" + "\n".join(steps)
                  + "\n\n↩️ Вернуть своё — <code>.backclone</code>")

    def do_backclone(owner_id, notice_chat, cid):
        row = q('SELECT first_name, last_name, bio, photo, photo_count FROM bm_profile_backup WHERE user_id=?',
                (owner_id,), 'one')
        if not row:
            return safe_send(notice_chat, "ℹ️ Нет сохранённого профиля. Если бот перезапускался, верни профиль "
                             "вручную по резервной копии, которую я присылал сюда при <code>.clone</code>.")
        miss = missing_rights(cid)
        if miss:
            return safe_send(notice_chat, "⚠️ Для <code>.backclone</code> включи в «Автоматизации чатов» права: <b>"
                             + ', '.join(miss) + "</b>.")
        first, last, bio, photo, count = row
        tok, steps = bot.token, []
        name_ok = run_steps(steps, 'Имя', lambda: account.set_name(tok, cid, first, last))
        if bio is not None:
            run_steps(steps, 'Био', lambda: account.set_bio(tok, cid, bio))
        if photo:
            run_steps(steps, 'Фото', lambda: account.set_photo(tok, cid, photo))
        elif count == 0:
            run_steps(steps, 'Фото', lambda: account.remove_photo(tok, cid))  # своего фото не было
        else:
            steps.append('➖ Фото: оригинал не сохранился — верни вручную')
        if name_ok:
            q('DELETE FROM bm_profile_backup WHERE user_id=?', (owner_id,))
        safe_send(notice_chat, "↩️ <b>Профиль возвращён</b>\n" + ui.LINE + "\n" + "\n".join(steps))

    def save_replied_media(m, info):
        """Владелец ответил на медиа собеседника (в т.ч. одноразовое/временное) — шлём его в личку бота."""
        owner_id, notice_chat, _ = info
        r = m.reply_to_message
        sender = r.from_user
        if sender and sender.id == owner_id:
            return  # свои медиа не пересылаем
        kind, file_id = extract(r)
        if not file_id or not get_settings(owner_id)['save']:
            return
        key = (m.business_connection_id, m.chat.id, r.message_id)
        if key in state['saved']:
            return  # это медиа уже сохраняли
        if len(state['saved']) > 2000:
            state['saved'].clear()
        state['saved'].add(key)
        if sender:
            sid, uname, name = sender_of(r)
        else:
            sid, uname = m.chat.id, m.chat.username or ''
            name = f"{m.chat.first_name or ''} {m.chat.last_name or ''}".strip()
        safe_send(notice_chat, ui.card_saved(ui.user_link(sid, uname, name), r.caption or '', kind, r.date),
                  reply_markup=card_kb(uname))
        resend_media(notice_chat, kind, file_id)

    def run_command(m, info, cmd, arg):
        owner_id, notice_chat, _ = info
        cid = m.business_connection_id
        chat = m.chat.id
        reply = m.reply_to_message
        target = reply.from_user if reply and reply.from_user else None

        def usage(text):
            safe_send(notice_chat, f"💬 Использование: <code>{text}</code>")

        try:
            if cmd == 'help':
                b_delete(cid, m.message_id)
                name = (arg or '').strip().lstrip('.').lower()
                b_send(cid, chat, ui.HELP_CMD.get(name, ui.HELP_OWNER), parse_mode='HTML')

            elif cmd == 'info':
                who = target or m.chat  # без ответа — собеседник этого чата
                b_delete(cid, m.message_id)
                full = f"{who.first_name or ''} {who.last_name or ''}".strip() or 'Неизвестно'
                uname = f"@{who.username}" if who.username else 'Нет'
                b_send(cid, chat,
                       f"<blockquote>Metadata:\n├ 👤 ID: <b>{who.id}</b>\n"
                       f"├ ✈️ Username: <b>{uname}</b>\n└ 👁 Full Name: <b>{html.escape(full)}</b></blockquote>",
                       parse_mode='HTML')

            elif cmd in ('mute', 'unmute'):
                partner = chat  # собеседник этого чата — отвечать на сообщение не нужно
                if partner == owner_id:
                    return usage(f'.{cmd} (в чате с собеседником)')
                b_delete(cid, m.message_id)
                if cmd == 'mute':
                    q('INSERT OR IGNORE INTO bm_muted VALUES (?, ?)', (owner_id, partner))
                    b_send(cid, chat, '🔕 Помолчи.')
                else:
                    q('DELETE FROM bm_muted WHERE owner_id=? AND user_id=?', (owner_id, partner))
                    b_send(cid, chat, '🔔 Говори.')
                row = q('SELECT can_delete FROM bm_connections WHERE connection_id=?', (cid,), 'one')
                if cmd == 'mute' and row and not row[0]:
                    safe_send(notice_chat, "⚠️ Для <code>.mute</code> нужно право «удалять сообщения» — "
                                           "включи его в Настройки → Аккаунт → Автоматизация чатов.")

            elif cmd == 'type':
                text = (arg or '').strip()
                if not text:
                    return usage('.type [текст]')
                b_delete(cid, m.message_id)
                sent = b_send(cid, chat, '.')
                typed = ''
                for ch in text:
                    typed += ch
                    try:
                        bot.edit_message_text(typed, chat, sent.message_id, business_connection_id=cid)
                    except Exception as e:
                        if 'not modified' not in str(e):
                            print(f"Type edit error: {e}")
                    time.sleep(0.5)

            elif cmd == 'spam':
                parts = (arg or '').split(' ', 1)
                try:
                    count = max(1, min(int(parts[0]), 100))
                except (ValueError, IndexError):
                    return usage('.spam [кол-во] [текст или реплай]')
                text = parts[1].strip() if len(parts) > 1 else ''
                if not text and reply:
                    text = reply.text or reply.caption or ''
                if not text:
                    return usage('.spam [кол-во] [текст или реплай]')
                b_delete(cid, m.message_id)
                for _ in range(count):
                    b_send_retry(cid, chat, text)
                    time.sleep(0.35)

            elif cmd == 'clone':
                b_delete(cid, m.message_id)
                do_clone(m, owner_id, notice_chat, cid)

            elif cmd == 'backclone':
                b_delete(cid, m.message_id)
                do_backclone(owner_id, notice_chat, cid)

        except Exception as e:
            print(f"Command .{cmd} error: {e}")
            safe_send(notice_chat,
                      f"⚠️ Команда <code>.{cmd}</code> не сработала: <code>{html.escape(str(e))[:200]}</code>\n\n"
                      "Проверь права бота (отвечать, удалять) в Настройки → Аккаунт → Автоматизация чатов. "
                      "Писать можно только в чатах, где собеседник писал за последние 24 часа.")

    @bot.business_message_handler(func=lambda m: True, content_types=ALL_CONTENT)
    def on_business_message(m):
        info = connection_info(m.business_connection_id)
        if not info:
            return
        owner_id = info[0]
        if not m.from_user:
            return
        if m.from_user.id == owner_id:  # свои сообщения не сохраняем, но ловим команды
            mt = CMD_RE.match((m.text or '').strip())
            if mt and not has_access(owner_id):
                lock_notice(owner_id, info[1])
            elif mt:
                threading.Thread(target=run_command, args=(m, info, mt.group(1).lower(), mt.group(2)),
                                 daemon=True).start()
            elif m.reply_to_message and getattr(m.reply_to_message, 'content_type', None) in MEDIA_TYPES:
                if has_access(owner_id):
                    threading.Thread(target=save_replied_media, args=(m, info), daemon=True).start()
                else:
                    lock_notice(owner_id, info[1])
            return
        if m.from_user.id != m.chat.id:
            return  # не собеседник (сообщения самого бота, службы и т.п.) — не отслеживаем
        if q('SELECT 1 FROM bm_muted WHERE owner_id=? AND user_id=?', (owner_id, m.from_user.id), 'one'):
            b_delete(m.business_connection_id, m.message_id)
            return  # заглушённый собеседник
        if getattr(m.from_user, 'is_bot', False):
            return  # сообщения ботов не отслеживаем
        if not has_access(owner_id):
            return lock_notice(owner_id, info[1])  # доступ закрыт — ничего не сохраняем
        kind, file_id = extract(m)
        sid, uname, name = sender_of(m)
        q('INSERT OR REPLACE INTO bm_messages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
          (m.business_connection_id, m.chat.id, m.message_id, sid, uname, name, kind,
           m.text or m.caption or '', file_id, m.date or int(time.time())))
        cleanup()

    @bot.edited_business_message_handler(func=lambda m: True, content_types=ALL_CONTENT)
    def on_business_edit(m):
        info = connection_info(m.business_connection_id)
        if not info:
            return
        owner_id, chat_id, _ = info
        if not m.from_user or m.from_user.id != m.chat.id:
            return  # только сообщения собеседника: свои и сообщения бота (.type/.spam) игнорируем
        if getattr(m.from_user, 'is_bot', False):
            return  # сообщения ботов не отслеживаем
        if not has_access(owner_id):
            return lock_notice(owner_id, chat_id)
        s = get_settings(owner_id)
        row = q('SELECT text, kind FROM bm_messages WHERE connection_id=? AND chat_id=? AND msg_id=?',
                (m.business_connection_id, m.chat.id, m.message_id), 'one')
        new_text = m.text or m.caption or ''
        kind, file_id = extract(m)
        sid, uname, name = sender_of(m)
        if row and not same_text(row[0], new_text) and s['edit']:
            safe_send(chat_id, ui.card_edited(ui.user_link(sid, uname, name), row[0], new_text, kind, m.edit_date),
                      reply_markup=card_kb(uname))
            q('UPDATE bm_users SET edited_count = edited_count + 1 WHERE user_id=?', (owner_id,))
        q('INSERT OR REPLACE INTO bm_messages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
          (m.business_connection_id, m.chat.id, m.message_id, sid, uname, name, kind, new_text, file_id,
           m.date or int(time.time())))

    @bot.deleted_business_messages_handler(func=lambda d: True)
    def on_business_delete(d):
        info = connection_info(d.business_connection_id)
        if not info:
            return
        owner_id, chat_id, _ = info
        if not has_access(owner_id):
            return lock_notice(owner_id, chat_id)
        notify = get_settings(owner_id)['del']
        for msg_id in d.message_ids:
            row = q('''SELECT sender_id, sender_username, sender_name, kind, text, file_id, date
                       FROM bm_messages WHERE connection_id=? AND chat_id=? AND msg_id=?''',
                    (d.business_connection_id, d.chat.id, msg_id), 'one')
            if not row:
                continue
            sid, uname, name, kind, text, file_id, ts = row
            if notify:
                safe_send(chat_id, ui.card_deleted(ui.user_link(sid, uname, name), text, kind, ts),
                          reply_markup=card_kb(uname))
                if file_id:
                    resend_media(chat_id, kind, file_id)
                q('UPDATE bm_users SET deleted_count = deleted_count + 1 WHERE user_id=?', (owner_id,))
            q('DELETE FROM bm_messages WHERE connection_id=? AND chat_id=? AND msg_id=?',
              (d.business_connection_id, d.chat.id, msg_id))

    # ───────────── меню команд ─────────────
    try:
        bot.set_my_commands([
            types.BotCommand('start', '🗡 Главное меню'),
            types.BotCommand('settings', '⚙️ Настройки'),
            types.BotCommand('stats', '📊 Статистика'),
            types.BotCommand('help', '❓ Помощь'),
        ])
    except Exception as e:
        print(f"set_my_commands error: {e}")
