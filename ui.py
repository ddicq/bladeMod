"""bladeMod — оформление сообщений."""

import os
from datetime import datetime, timezone, timedelta
from html import escape

TZ_OFFSET = int(os.environ.get('TZ_OFFSET', '3'))  # часовой пояс для времени в карточках (по умолчанию МСК)
LINE = '━━━━━━━━━━━━━━'

MEDIA_ICONS = {
    'photo': '🖼 Фото',
    'video': '🎞 Видео',
    'document': '📄 Файл',
    'audio': '🎵 Аудио',
    'voice': '🎙 Голосовое',
    'video_note': '⭕️ Кружок',
    'sticker': '🏷 Стикер',
    'animation': '🎬 GIF',
}


def table(rows, right=True):
    """Таблица в моноширинном блоке: rows = [(название, значение), ...]"""
    rows = [(escape(str(a)), escape(str(b))) for a, b in rows]
    w1 = max(len(a) for a, _ in rows)
    w2 = max(len(b) for _, b in rows)
    top = '┌' + '─' * (w1 + 2) + '┬' + '─' * (w2 + 2) + '┐'
    bottom = '└' + '─' * (w1 + 2) + '┴' + '─' * (w2 + 2) + '┘'
    fit = (lambda s: s.rjust(w2)) if right else (lambda s: s.ljust(w2))
    body_rows = [f'│ {a.ljust(w1)} │ {fit(b)} │' for a, b in rows]
    return '<pre>' + '\n'.join([top] + body_rows + [bottom]) + '</pre>'


def fmt_time(ts=None):
    tz = timezone(timedelta(hours=TZ_OFFSET))
    dt = datetime.fromtimestamp(ts, tz) if ts else datetime.now(tz)
    return dt.strftime('%d.%m %H:%M')


def user_link(user_id, username, name):
    name = escape(name or 'Без имени')
    href = f"https://t.me/{username}" if username else f"tg://user?id={user_id}"
    return f'<a href="{href}">{name}</a>'


def body(text, kind='text'):
    """Текст сообщения в цитате. Для медиа без подписи показываем тип."""
    label = MEDIA_ICONS.get(kind, '')
    text = (text or '').strip()
    if text and label:
        return f"<blockquote>{label}\n{escape(text)}</blockquote>"
    if text:
        return f"<blockquote>{escape(text)}</blockquote>"
    if label:
        return f"<blockquote>{label}</blockquote>"
    return "<blockquote>—</blockquote>"


def card_deleted(user, text, kind='text', ts=None):
    return (
        f"🗑 <b>Сообщение удалено</b>\n{LINE}\n"
        f"👤 {user}\n"
        f"🕒 {fmt_time(ts)}\n\n"
        f"{body(text, kind)}"
    )


def card_edited(user, old_text, new_text, kind='text', ts=None, where=None):
    place = f"{where}\n" if where else ""
    return (
        f"✏️ <b>Сообщение изменено</b>\n{LINE}\n"
        f"{place}"
        f"👤 {user}\n"
        f"🕒 {fmt_time(ts)}\n\n"
        f"🔴 <b>Было</b>\n{body(old_text, kind)}\n"
        f"🟢 <b>Стало</b>\n{body(new_text, kind)}"
    )


def card_saved(user, caption, kind='text', ts=None):
    return (
        f"📥 <b>Сохранено</b>\n{LINE}\n"
        f"👤 {user}\n"
        f"🕒 {fmt_time(ts)}\n\n"
        f"{body(caption, kind)}"
    )


HELP_OWNER = f"""🗡 <b>bladeMod</b> · команды
{LINE}
🔕 <code>.mute</code> / <code>.unmute</code> — заглушить / вернуть голос собеседнику
💣 <code>.spam</code> <i>[кол-во до 100] [текст]</i> — спам
⌨️ <code>.type</code> <i>[текст]</i> — анимация печати
🕵️ <code>.info</code> — данные собеседника
🎭 <code>.clone</code> — скопировать профиль собеседника
↩️ <code>.backclone</code> — вернуть свой профиль
{LINE}
📥 Ответь любым сообщением на одноразовое/временное фото или видео — бот пришлёт его тебе в личку
{LINE}
ℹ️ <code>.help [команда]</code> — подробнее о команде"""

HELP_CMD = {
    'type': "⌨️ <b>Typer</b>\n\n<code>.type [текст]</code> — печатает текст по буквам с анимацией",
    'spam': "💣 <b>Spam</b>\n\n<code>.spam [кол-во] [текст]</code> — повторяет текст (или сообщение, на которое ответил), максимум 100",
    'mute': "🔕 <b>Mute</b>\n\n<code>.mute</code> — заглушить собеседника этого чата\n<code>.unmute</code> — вернуть голос\nОтвечать на сообщение не нужно",
    'info': "🕵️ <b>UserInfo</b>\n\n<code>.info</code> — ID, username и имя собеседника (или автора сообщения, если ответил на него)",
    'clone': "🎭 <b>Clone</b>\n\n<code>.clone</code> — копирует имя, био и фото собеседника в твой профиль. Прежний профиль сохраняется",
    'backclone': "↩️ <b>BackClone</b>\n\n<code>.backclone</code> — возвращает твой прежний профиль, сохранённый перед <code>.clone</code>",
}


# ───────────── экраны: один макет → два вида ─────────────
# 1) «богатое» сообщение Telegram (Bot API 10.3: таблицы + кнопки прямо в тексте)
# 2) обычное сообщение с inline-кнопками (запасной вариант, работает везде)

def B(text, data=None, url=None, style=None, copy=None):
    """Кнопка экрана. style: primary (синяя) / success (зелёная) / danger (красная)."""
    return {'text': text, 'data': data, 'url': url, 'style': style, 'copy': copy}


class Screen:
    def __init__(self, title, lines=(), table=None, table_right=True, note=None, rows=()):
        self.title = title            # заголовок (без HTML)
        self.lines = list(lines)      # абзацы (допустимы <b>, <i>, <code>)
        self.table = table            # [(левая колонка, правая колонка), ...]
        self.table_right = table_right
        self.note = note              # цитата внизу
        self.rows = [list(r) for r in rows]  # ряды кнопок


def render_classic(s):
    blocks = []
    if s.title:
        blocks.append(f"<b>{escape(s.title)}</b>\n{LINE}")
    blocks += s.lines
    if s.table:
        blocks.append(table(s.table, s.table_right))
    if s.note:
        blocks.append(f"<blockquote>{s.note}</blockquote>")
    return "\n\n".join(blocks)


def _rich_button(b):
    style = f' style="{b["style"]}"' if b.get('style') else ''
    text = escape(b['text'], quote=True)
    if b.get('url'):
        return f'<tg-button type="url" url="{escape(b["url"], quote=True)}"{style}>{text}</tg-button>'
    if b.get('data'):
        return f'<tg-button type="callback_data" data="{escape(b["data"], quote=True)}"{style}>{text}</tg-button>'
    return ''  # кнопка копирования есть только в обычном виде


def render_rich(s):
    h = []
    if s.title:
        h.append(f"<p><b>{escape(s.title)}</b></p>")
    for line in s.lines:
        h.append("<p>" + line.replace("\n", "<br>") + "</p>")
    if s.table:
        cells = ''.join(
            f"<tr><td>{escape(str(a))}</td><td><b>{escape(str(v))}</b></td></tr>" for a, v in s.table)
        h.append(f"<table>{cells}</table>")
    if s.note:
        h.append(f"<blockquote>{s.note}</blockquote>")
    for row in s.rows:
        buttons = ''.join(_rich_button(b) for b in row)
        if buttons:
            h.append(f'<tg-button-row align="center">{buttons}</tg-button-row>')
    return ''.join(h)
