"""
Подсказки ИИ о формате поста (text / rich) — в warnings create_draft и update_draft.

ИИ по привычке пишет всё в format="text". Warnings он читает, поэтому здесь
подсказываем rich, когда пост на него похож, и напоминаем предпочтение канала
(profile.preferred_format). Это только подсказки: пост сохраняется как есть.
"""

import re

from app.enums.post_format import FormatPreferenceEnum as P
from app.enums.post_format import PostFormatEnum as F

# Длиннее этого обычный пост читается тяжело — в rich появятся заголовки и блоки
LONG_TEXT = 1000
# Сколько строк-пунктов делают пост «списком»
LIST_LINES = 3

_TAG = re.compile(r"<[^>]+>")
_LIST_LINE = re.compile(r"^\s*(?:\d{1,2}[.)]|[-•*—–▪●✅✔☑❌➖➡👉🔹🔸▫]️?)\s+\S")
# Разметка, которой в Telegram HTML нет: ИИ хотел структуру
_RICH_TAGS = re.compile(r"<\s*(?:h[1-6]|li|table|details|figure|hr)\b", re.IGNORECASE)

RICH_HOW = (
    'Switch with update_draft(post_id, format="rich", text=<Rich HTML>); '
    "the format parameter of create_draft lists the Rich HTML tags."
)


def structure_signs(text: str) -> list[str]:
    """Почему пост похож на rich: длинный, список, заголовки/таблицы. Пусто — обычный пост."""
    signs = []
    if _RICH_TAGS.search(text):
        signs.append("headings, lists or tables in the markup")
    plain = _TAG.sub("", text)
    list_lines = sum(1 for line in plain.splitlines() if _LIST_LINE.match(line))
    if list_lines >= LIST_LINES:
        signs.append(f"a list of {list_lines} items")
    if len(plain.strip()) > LONG_TEXT:
        signs.append(f"over {LONG_TEXT} characters")
    return signs


def format_hints(post_format: F, preferred: P, text: str) -> list[str]:
    """Warnings о формате для ИИ."""
    if post_format == F.rich:
        if preferred == P.text:
            return [
                "This channel prefers plain text posts (preferred_format=text in the channel profile). "
                'Use format="text" unless the user asked for a rich post.'
            ]
        return []

    if preferred == P.rich:
        return [
            "This channel prefers rich posts (preferred_format=rich in the channel profile). "
            f"Use rich unless the user asked for a plain post. {RICH_HOW}"
        ]
    if preferred == P.auto:
        signs = structure_signs(text)
        if signs:
            return [
                f"This post looks structured ({', '.join(signs)}): it would read better as "
                f'format="rich" with headings, lists and collapsible blocks. {RICH_HOW}'
            ]
    return []
