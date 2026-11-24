"""
bladeMod — мультипользовательский режим через Telegram Business.

Любой человек (с Telegram Premium) подключает бота в
Настройки → Telegram для бизнеса → Чат-боты — и получает savemod:
уведомления об удалённых и изменённых сообщениях собеседников.
Бот НЕ получает доступ к аккаунту, паролям или кодам входа.
"""

import html
import re
import sqlite3
import threading
import time

from telebot import types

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


def setup(bot, db_path, is_userbot_owner=lambda uid: False):
    db = sqlite3.connect(db_path, check_same_thread=False)
    lock = threading.Lock()
    state = {'username': None, 'inserts': 0}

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
        notify_deleted INTEGER DEFAULT 1, notify_edited INTEGER DEFAULT 1,
        deleted_count INTEGER DEFAULT 0, edited_count INTEGER DEFAULT 0,
        joined INTEGER)''')
    q('''CREATE TABLE IF NOT EXISTS bm_connections (
        connection_id TEXT PRIMARY KEY, user_id INTEGER, user_chat_id INTEGER, is_enabled INTEGER)''')
    for col in ('can_reply', 'can_delete'):
        try:
            q(f'ALTER TABLE bm_connections ADD COLUMN {col} INTEGER DEFAULT 1')
        except sqlite3.OperationalError:
            pass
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

    def user_settings(user_id):
        return q('SELECT notify_deleted, notify_edited FROM bm_users WHERE user_id=?', (user_id,), 'one') or (1, 1)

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

    def cleanup():
        state['inserts'] += 1
        if state['inserts'] % 200 == 0:
            q('DELETE FROM bm_messages WHERE date < ?', (int(time.time()) - CACHE_DAYS * 86400,))

    def resend_media(chat_id, kind, file_id):
        try:
            getattr(bot, f'send_{kind}')(chat_id, file_id)
        except Exception as e:
            print(f"Resend media error: {e}")

    # ───────────── интерфейс бота ─────────────
    def btn(text, data=None, style=None, **kw):
        """Кнопка с цветом (Bot API 9.4: primary — синяя, success — зелёная, danger — красная)."""
        if style:
            try:
                return types.InlineKeyboardButton(text, callback_data=data, style=style, **kw)
            except TypeError:  # старая версия библиотеки — без цвета
                pass
        return types.InlineKeyboardButton(text, callback_data=data, **kw)

    def main_kb():
        kb = types.InlineKeyboardMarkup()
        kb.row(btn('🔌  Подключить бота', 'm:connect', 'primary'))
        kb.row(btn('⚙️ Настройки', 'm:settings'), btn('📊 Статистика', 'm:stats'))
        kb.row(btn('⌨️ Команды', 'm:cmds'), btn('❓ Помощь', 'm:help'))
        return kb

    def back_kb():
        kb = types.InlineKeyboardMarkup()
        kb.row(btn('⬅️ Назад', 'm:home'))
        return kb

    def connect_kb():
        kb = types.InlineKeyboardMarkup()
        try:
            kb.row(btn('📋  Скопировать @' + bot_username(), None, 'primary',
                       copy_text=types.CopyTextButton(text='@' + bot_username())))
        except Exception as e:
            print(f"copy_text button error: {e}")
        kb.row(btn('⬅️ Назад', 'm:home'))
        return kb

    def settings_kb(user_id):
        nd, ne = user_settings(user_id)
        kb = types.InlineKeyboardMarkup()
        kb.row(btn(('✅ ' if nd else '⛔️ ') + 'Удалённые сообщения', 's:del', 'success' if nd else 'danger'))
        kb.row(btn(('✅ ' if ne else '⛔️ ') + 'Изменённые сообщения', 's:edit', 'success' if ne else 'danger'))
        kb.row(btn('⬅️ Назад', 'm:home'))
        return kb

    def is_connected(user_id):
        row = q('SELECT 1 FROM bm_connections WHERE user_id=? AND is_enabled=1', (user_id,), 'one')
        return bool(row)

    def home_text(user_id):
        status = '🟢 подключён' if is_connected(user_id) else '⚪️ не подключён'
        return (
            f"🗡 <b>bladeMod</b> — твой бесплатный savemod\n{ui.LINE}\n"
            "Я запоминаю сообщения собеседников и присылаю их сюда, "
            "если человек <b>удалил</b> или <b>изменил</b> сообщение.\n\n"
            f"📡 Статус: <b>{status}</b>\n\n"
            "Выбери раздел 👇"
        )

    def connect_text():
        return (
            f"🔌 <b>Как подключить</b>\n{ui.LINE}\n"
            "1️⃣ Открой <b>Настройки</b> Telegram\n"
            "2️⃣ <b>Аккаунт</b> → <b>Автоматизация чатов</b>\n"
            "    <i>(или Telegram для бизнеса → Чат-боты)</i>\n"
            f"3️⃣ Вставь <code>@{bot_username()}</code> и выбери чаты\n"
            "4️⃣ Включи права: <b>отвечать</b> и <b>удалять</b> сообщения\n"
            "5️⃣ Нажми <b>Start</b> в этом боте, чтобы я мог писать тебе\n\n"
            "🆓 Premium не нужен — с мая 2026 это доступно всем. Нет пункта в настройках — обнови Telegram.\n"
            "🔒 Я не вижу пароль и коды входа — только чаты, которые ты сам выбрал."
        )

    def stats_text(user_id):
        row = q('SELECT deleted_count, edited_count, joined FROM bm_users WHERE user_id=?', (user_id,), 'one')
        dc, ec, joined = row if row else (0, 0, None)
        cached = q('''SELECT COUNT(*) FROM bm_messages WHERE connection_id IN
                      (SELECT connection_id FROM bm_connections WHERE user_id=?)''', (user_id,), 'one')[0]
        since = ui.fmt_time(joined) if joined else '—'
        return (
            f"📊 <b>Статистика</b>\n{ui.LINE}\n"
            f"🗑 Поймано удалённых: <b>{dc}</b>\n"
            f"✏️ Поймано изменённых: <b>{ec}</b>\n"
            f"💾 Сообщений в памяти: <b>{cached}</b>\n"
            f"📅 С нами с: <b>{since}</b>"
        )

    def help_text():
        return (
            f"❓ <b>Помощь</b>\n{ui.LINE}\n"
            "🗑 Собеседник удалил сообщение — пришлю текст и медиа\n"
            "✏️ Собеседник изменил сообщение — покажу «было / стало»\n"
            "⌨️ Команды <code>.type</code>, <code>.spam</code>, <code>.mute</code>, <code>.info</code> "
            "работают прямо в твоих чатах\n"
            "⚙️ В настройках можно выключить любой тип уведомлений\n\n"
            "ℹ️ Сообщения хранятся 7 дней. То, что было до подключения, я не вижу.\n"
            "⏱ Бот может писать от твоего имени только в чатах, где собеседник писал за последние 24 часа "
            "(правило Telegram).\n\n"
            "Команды бота: /start · /settings · /stats"
        )

    def cmds_text():
        return ui.HELP_OWNER + "\n\n💡 Пиши команды в любом подключённом чате. Для <code>.mute</code> нужно право «удалять сообщения»."

    def show(call, text, kb):
        try:
            bot.edit_message_text(text, call.message.chat.id, call.message.message_id,
                                  parse_mode='HTML', reply_markup=kb, disable_web_page_preview=True)
        except Exception as e:
            if 'not modified' not in str(e):
                print(f"Edit menu error: {e}")
        try:
            bot.answer_callback_query(call.id)
        except Exception:
            pass

    @bot.message_handler(commands=['start', 'menu'], chat_types=['private'])
    def cmd_start(m):
        ensure_user(m.from_user.id, m.chat.id)
        safe_send(m.chat.id, home_text(m.from_user.id), reply_markup=main_kb())

    @bot.message_handler(commands=['help'], chat_types=['private'])
    def cmd_help(m):
        safe_send(m.chat.id, help_text(), reply_markup=back_kb())

    @bot.message_handler(commands=['stats'], chat_types=['private'])
    def cmd_stats(m):
        ensure_user(m.from_user.id, m.chat.id)
        safe_send(m.chat.id, stats_text(m.from_user.id), reply_markup=back_kb())

    @bot.message_handler(commands=['settings'], chat_types=['private'])
    def cmd_settings(m):
        ensure_user(m.from_user.id, m.chat.id)
        safe_send(m.chat.id, f"⚙️ <b>Настройки</b>\n{ui.LINE}\nЧто присылать?", reply_markup=settings_kb(m.from_user.id))

    @bot.callback_query_handler(func=lambda c: c.data and c.data[:2] in ('m:', 's:'))
    def on_callback(c):
        uid = c.from_user.id
        ensure_user(uid, c.message.chat.id)
        d = c.data
        if d == 'm:home':
            show(c, home_text(uid), main_kb())
        elif d == 'm:connect':
            show(c, connect_text(), connect_kb())
        elif d == 'm:cmds':
            show(c, cmds_text(), back_kb())
        elif d == 'm:stats':
            show(c, stats_text(uid), back_kb())
        elif d == 'm:help':
            show(c, help_text(), back_kb())
        elif d == 'm:settings':
            show(c, f"⚙️ <b>Настройки</b>\n{ui.LINE}\nЧто присылать?", settings_kb(uid))
        elif d in ('s:del', 's:edit'):
            col = 'notify_deleted' if d == 's:del' else 'notify_edited'
            q(f'UPDATE bm_users SET {col} = 1 - {col} WHERE user_id=?', (uid,))
            show(c, f"⚙️ <b>Настройки</b>\n{ui.LINE}\nЧто присылать?", settings_kb(uid))

    # ───────────── Business-события ─────────────
    @bot.business_connection_handler(func=lambda c: True)
    def on_connection(c):
        user_id, chat_id, enabled = save_connection(c)
        if enabled:
            can_reply, can_delete = rights_of(c)
            mark = lambda v: '✅' if v else '❌'
            hint = '' if (can_reply and can_delete) else (
                "\n\n⚠️ Включи недостающие права: Настройки → Аккаунт → Автоматизация чатов.")
            safe_send(chat_id,
                      f"✅ <b>bladeMod подключён!</b>\n{ui.LINE}\n"
                      "Теперь я слежу за выбранными чатами и сохраняю удалённые и изменённые сообщения "
                      "собеседников.\n\n"
                      f"✍️ Отвечать от твоего имени: {mark(can_reply)}\n"
                      f"🗑 Удалять сообщения: {mark(can_delete)}"
                      f"{hint}\n\n⌨️ Команды — кнопка ниже",
                      reply_markup=main_kb())
        else:
            safe_send(chat_id, "🔌 <b>bladeMod отключён.</b>\nПодключить снова — Настройки → Аккаунт → Автоматизация чатов.")

    # ───────────── команды в чатах (.type .spam .mute .info .help) ─────────────
    CMD_RE = re.compile(r'^\.(help|info|mute|unmute|type|spam)(?:\s+(.*))?$', re.S | re.I)

    def b_delete(conn_id, msg_id):
        try:
            bot.delete_business_messages(conn_id, [msg_id])
            return True
        except Exception as e:
            print(f"Business delete error: {e}")
            return False

    def b_send(conn_id, chat_id, text, **kw):
        return bot.send_message(chat_id, text, business_connection_id=conn_id, **kw)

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
                if not target:
                    return usage('.info (в ответ на сообщение)')
                b_delete(cid, m.message_id)
                full = f"{target.first_name or ''} {target.last_name or ''}".strip() or 'Неизвестно'
                uname = f"@{target.username}" if target.username else 'Нет'
                b_send(cid, chat,
                       f"<blockquote>Metadata:\n├ 👤 ID: <b>{target.id}</b>\n"
                       f"├ ✈️ Username: <b>{uname}</b>\n└ 👁 Full Name: <b>{html.escape(full)}</b></blockquote>",
                       parse_mode='HTML')

            elif cmd in ('mute', 'unmute'):
                if not target:
                    return usage(f'.{cmd} (в ответ на сообщение)')
                if target.id == owner_id:
                    return usage(f'.{cmd} (в ответ на сообщение собеседника)')
                b_delete(cid, m.message_id)
                if cmd == 'mute':
                    q('INSERT OR IGNORE INTO bm_muted VALUES (?, ?)', (owner_id, target.id))
                    b_send(cid, chat, '🔕 Помолчи.')
                else:
                    q('DELETE FROM bm_muted WHERE owner_id=? AND user_id=?', (owner_id, target.id))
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
                    count = min(int(parts[0]), 20)
                except (ValueError, IndexError):
                    return usage('.spam [кол-во] [текст или реплай]')
                text = parts[1].strip() if len(parts) > 1 else ''
                if not text and reply:
                    text = reply.text or reply.caption or ''
                if not text:
                    return usage('.spam [кол-во] [текст или реплай]')
                b_delete(cid, m.message_id)
                for _ in range(count):
                    b_send(cid, chat, text)
                    time.sleep(0.3)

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
            if mt and not is_userbot_owner(owner_id):
                threading.Thread(target=run_command, args=(m, info, mt.group(1).lower(), mt.group(2)),
                                 daemon=True).start()
            return
        if q('SELECT 1 FROM bm_muted WHERE owner_id=? AND user_id=?', (owner_id, m.from_user.id), 'one'):
            b_delete(m.business_connection_id, m.message_id)
            return  # заглушённый собеседник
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
        if not m.from_user or m.from_user.id == owner_id:
            return
        row = q('SELECT text, kind FROM bm_messages WHERE connection_id=? AND chat_id=? AND msg_id=?',
                (m.business_connection_id, m.chat.id, m.message_id), 'one')
        new_text = m.text or m.caption or ''
        kind, file_id = extract(m)
        sid, uname, name = sender_of(m)
        if row and row[0] != new_text and user_settings(owner_id)[1]:
            safe_send(chat_id, ui.card_edited(ui.user_link(sid, uname, name), row[0], new_text, kind, m.edit_date))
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
        notify = user_settings(owner_id)[0]
        for msg_id in d.message_ids:
            row = q('''SELECT sender_id, sender_username, sender_name, kind, text, file_id, date
                       FROM bm_messages WHERE connection_id=? AND chat_id=? AND msg_id=?''',
                    (d.business_connection_id, d.chat.id, msg_id), 'one')
            if not row:
                continue
            sid, uname, name, kind, text, file_id, ts = row
            if notify:
                safe_send(chat_id, ui.card_deleted(ui.user_link(sid, uname, name), text, kind, ts))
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
