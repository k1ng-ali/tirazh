"""
Rich Message (SPEC 1.3): проверка Rich HTML, подстановка медиа и обратное
превращение rich-сообщения из Telegram в HTML.

Rich HTML — свой диалект Telegram (поле InputRichMessage.html): заголовки,
абзацы, списки, таблицы, <details>, цитаты, фото и видео, коллажи, кнопки.

- sanitize_rich_html: разрешённые теги и атрибуты остаются, неизвестные теги
  вырезаются (текст сохраняется) с предупреждением; сломанная разметка и
  превышение лимитов Telegram — InvalidInputError. Медиа (<img>, <video>)
  собираются по порядку: src — публичный URL или upload:N (загрузка автора).
- with_media_refs: src медиа → tg://photo?id=mN / tg://video?id=mN по порядку —
  сами файлы передаются в InputRichMessage.media.
- rich_to_html / media_file_ids: rich-сообщение из Telegram → HTML (для
  get_recent_posts) и file_id его фото и видео по порядку.
"""

import re
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser
from urllib.parse import urlparse

from app.core.errors import InvalidInputError
from app.enums.media import MediaKindEnum

# ─── Лимиты Telegram (Bot API, «Rich Message Limits») ─────────────────────────

RICH_TEXT_LIMIT = 32768
MAX_BLOCKS = 500
MAX_DEPTH = 16
MAX_MEDIA = 50
MAX_TABLE_COLUMNS = 20

RICH_TAGS_HINT = (
    "Use Rich HTML: <h1>-<h6>, <p>, <b>, <i>, <u>, <s>, <code>, <mark>, <a href>, <ul>/<ol>/<li>, "
    "<blockquote>, <aside>, <pre>, <hr/>, <table>/<tr>/<th>/<td>, <details>/<summary>, "
    '<figure><img src="..."/><figcaption>, <video src="..."></video>, <tg-collage>, <footer>.'
)
MEDIA_SRC_HINT = (
    "Media src must be a direct public https:// link or upload:N for a file the user sent to "
    "the bot (see list_uploads)."
)

# ─── Теги и атрибуты ──────────────────────────────────────────────────────────

# Тег → разрешённые атрибуты (порядок — порядок вывода)
TAG_ATTRS: dict[str, tuple[str, ...]] = {
    # строчные
    "b": (),
    "strong": (),
    "i": (),
    "em": (),
    "u": (),
    "ins": (),
    "s": (),
    "strike": (),
    "del": (),
    "code": ("class",),
    "mark": (),
    "sub": (),
    "sup": (),
    "tg-spoiler": (),
    "tg-reference": ("name",),
    "tg-emoji": ("emoji-id",),
    "tg-time": ("unix", "format"),
    "tg-math": (),
    "cite": (),
    "a": ("href", "name"),
    # блочные
    "h1": (),
    "h2": (),
    "h3": (),
    "h4": (),
    "h5": (),
    "h6": (),
    "p": (),
    "pre": (),
    "footer": (),
    "ul": (),
    "ol": ("start", "type", "reversed"),
    "li": ("value", "type"),
    "blockquote": ("expandable",),
    "aside": (),
    "table": ("bordered", "striped", "compact"),
    "caption": (),
    "tr": (),
    "th": ("colspan", "rowspan", "align", "valign"),
    "td": ("colspan", "rowspan", "align", "valign"),
    "details": ("open",),
    "summary": (),
    "figure": (),
    "figcaption": (),
    "tg-collage": (),
    "tg-slideshow": (),
    "tg-math-block": (),
    "tg-button-row": ("align",),
    "tg-button": ("type", "style", "url"),
    "video": ("src", "tg-spoiler"),
    # без закрывающего тега
    "img": ("src", "alt", "tg-spoiler"),
    "hr": (),
    "input": ("type", "checked"),
    "tg-map": ("lat", "long", "zoom"),
}
VOID_TAGS = {"img", "hr", "input", "tg-map"}
# Атрибуты без значения: <blockquote expandable>, <details open>
BOOLEAN_ATTRS = {"expandable", "reversed", "bordered", "striped", "compact", "open", "checked", "tg-spoiler"}
# Что считается блоком для лимита в 500 (строки таблиц и пункты списков — тоже)
BLOCK_TAGS = {
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "p",
    "pre",
    "footer",
    "hr",
    "li",
    "blockquote",
    "aside",
    "tr",
    "details",
    "img",
    "video",
    "tg-map",
    "tg-collage",
    "tg-slideshow",
    "tg-math-block",
    "tg-button-row",
}
# Telegram их понимает, но в посты сервиса пока не берём
UNSUPPORTED_MEDIA = {"audio", "tg-document"}
# Служебные теги, которые ИИ пишет по привычке: вырезаются без пары и без текста
DROPPED_VOID = {"br", "wbr", "meta", "link", "source"}
LINK_SCHEMES = {"http", "https", "tg", "mailto", "tel"}

_UPLOAD_SRC = re.compile(r"^upload:(?://)?(\d+)$")
_MEDIA_TAG = re.compile(r'<(img|video) src="([^"]*)"')


@dataclass(frozen=True)
class RichMediaRef:
    """Медиа из HTML: публичный URL или загрузка автора."""

    kind: str
    url: str | None = None
    upload_id: int | None = None


@dataclass
class RichFormatted:
    html: str
    # Видимый текст в символах — так Telegram считает лимит 32 768
    length: int
    media: list[RichMediaRef] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def is_media_src(tag: str, src: str) -> bool:
    """<img src="tg://emoji?id=..."> — кастомный эмодзи, а не фото."""
    return not (tag == "img" and src.startswith("tg://emoji"))


class _RichSanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.text_parts: list[str] = []
        # (тег, выведен ли он в результат)
        self.stack: list[tuple[str, bool]] = []
        self.max_depth = 0
        self.blocks = 0
        self.columns = 0
        self.media: list[RichMediaRef] = []
        self.stripped: set[str] = set()
        self.bad_links = 0
        self.errors: list[str] = []

    # ─── Разбор ───────────────────────────────────────────────────────────────

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in DROPPED_VOID:
            self.stripped.add(tag)
            return
        if tag in UNSUPPORTED_MEDIA:
            self.errors.append(f"<{tag}> is not supported yet, only photos (<img>) and videos (<video>)")
            self.stack.append((tag, False))
            return
        if tag not in TAG_ATTRS:
            self.stripped.add(tag)
            self.stack.append((tag, False))
            return

        attrs_map = {name: value for name, value in attrs}
        rendered = self._render_open(tag, attrs_map)
        if rendered is None:
            # Ссылку без адреса выводим как текст
            if tag not in VOID_TAGS:
                self.stack.append((tag, False))
            return

        self.parts.append(rendered)
        if tag in BLOCK_TAGS:
            self.blocks += 1
        if tag == "tr":
            self.columns = 0
        if tag in {"td", "th"}:
            self.columns += _int(attrs_map.get("colspan"), default=1)
            if self.columns > MAX_TABLE_COLUMNS:
                self.errors.append(f"A table row has more than {MAX_TABLE_COLUMNS} columns")
        if tag not in VOID_TAGS:
            self.stack.append((tag, True))
            self.max_depth = max(self.max_depth, sum(1 for _, emitted in self.stack if emitted))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag in VOID_TAGS or tag in DROPPED_VOID:
            return
        if tag in TAG_ATTRS:
            # <video src="..."/>, <a name="x"/> — сразу закрываем
            self.handle_endtag(tag)
        else:
            # Неизвестный или неподдерживаемый тег без содержимого
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID_TAGS or tag in DROPPED_VOID:
            return
        if not self.stack or self.stack[-1][0] != tag:
            expected = f"</{self.stack[-1][0]}>" if self.stack else "nothing"
            self.errors.append(f"Unexpected closing tag </{tag}> (expected {expected})")
            return
        _, emitted = self.stack.pop()
        if emitted:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        self.parts.append(escape(data, quote=False))
        self.text_parts.append(data)

    # ─── Вывод ────────────────────────────────────────────────────────────────

    def _render_open(self, tag: str, attrs: dict[str, str | None]) -> str | None:
        if tag == "a":
            href = (attrs.get("href") or "").strip()
            if href and not _is_allowed_link(href):
                self.bad_links += 1
                attrs = {**attrs, "href": None}
            if not attrs.get("href") and not attrs.get("name"):
                return None
        if tag == "code" and not (attrs.get("class") or "").startswith("language-"):
            attrs = {**attrs, "class": None}
        if tag in {"img", "video"}:
            self._media(tag, (attrs.get("src") or "").strip())
        if tag == "tg-button":
            self._button(attrs)

        rendered = [tag]
        for name in TAG_ATTRS[tag]:
            if name not in attrs:
                continue
            value = attrs[name]
            if name in BOOLEAN_ATTRS:
                rendered.append(name)
            elif value is not None:
                rendered.append(f'{name}="{escape(value.strip(), quote=True)}"')
        close = "/" if tag in VOID_TAGS else ""
        return f"<{' '.join(rendered)}{close}>"

    def _media(self, tag: str, src: str) -> None:
        if not src:
            self.errors.append(f"<{tag}> without src")
            return
        if not is_media_src(tag, src):
            return
        kind = MediaKindEnum.photo.value if tag == "img" else MediaKindEnum.video.value
        upload = _UPLOAD_SRC.match(src)
        if upload:
            self.media.append(RichMediaRef(kind=kind, upload_id=int(upload.group(1))))
        elif urlparse(src).scheme in {"http", "https"}:
            self.media.append(RichMediaRef(kind=kind, url=src))
        else:
            self.errors.append(f"Unsupported media src {src[:80]!r}")

    def _button(self, attrs: dict[str, str | None]) -> None:
        if (attrs.get("type") or "url") != "url":
            self.errors.append(
                f'<tg-button type="{attrs.get("type")}"> does not work in channels, use type="url"'
            )
        elif urlparse((attrs.get("url") or "").strip()).scheme not in {"http", "https", "tg"}:
            self.errors.append("<tg-button> needs url with an http(s):// address")


def _int(value: str | None, default: int) -> int:
    try:
        return max(int(value), 1) if value is not None else default
    except ValueError:
        return default


def _is_allowed_link(href: str) -> bool:
    return href.startswith("#") or urlparse(href).scheme in LINK_SCHEMES


def sanitize_rich_html(text: str) -> RichFormatted:
    """Проверка Rich HTML против правил и лимитов Telegram. InvalidInputError — если нельзя отправить."""
    parser = _RichSanitizer()
    parser.feed(text)
    parser.close()

    errors = list(parser.errors)
    errors += [f"Unclosed tag <{tag}>" for tag, _ in reversed(parser.stack)]
    if errors:
        raise InvalidInputError("Broken rich HTML: " + "; ".join(errors), hint=RICH_TAGS_HINT)

    visible = "".join(parser.text_parts).strip()
    length = len(visible)
    if length == 0 and not parser.media:
        raise InvalidInputError("Post is empty", hint="Pass the post text in the text field.")
    limits = [
        (
            length > RICH_TEXT_LIMIT,
            f"Post text is {length} characters, rich message limit is {RICH_TEXT_LIMIT}",
        ),
        (parser.blocks > MAX_BLOCKS, f"Post has {parser.blocks} blocks, rich message limit is {MAX_BLOCKS}"),
        (
            parser.max_depth > MAX_DEPTH,
            f"Tags are nested {parser.max_depth} levels deep, limit is {MAX_DEPTH}",
        ),
        (
            len(parser.media) > MAX_MEDIA,
            f"Post has {len(parser.media)} photos and videos, limit is {MAX_MEDIA}",
        ),
    ]
    for exceeded, message in limits:
        if exceeded:
            raise InvalidInputError(message, hint="Shorten the post or split it into two posts.")

    warnings = []
    if parser.stripped:
        tags = ", ".join(f"<{tag}>" for tag in sorted(parser.stripped))
        warnings.append(f"Removed tags not supported in rich messages: {tags}. {RICH_TAGS_HINT}")
    if parser.bad_links:
        warnings.append("Removed link addresses without http(s)://, tg://, mailto:, tel: or #anchor.")
    return RichFormatted(
        html="".join(parser.parts).strip(), length=length, media=parser.media, warnings=warnings
    )


def with_media_refs(html: str) -> tuple[str, list[str]]:
    """
    src медиа → tg://photo?id=mN / tg://video?id=mN по порядку.
    Возвращает HTML и id ссылок (m0, m1, ...) — по ним в InputRichMessage.media
    передаются файлы.
    """
    ids: list[str] = []

    def replace(match: re.Match) -> str:
        tag, src = match.group(1), match.group(2)
        if not is_media_src(tag, src):
            return match.group(0)
        media_id = f"m{len(ids)}"
        ids.append(media_id)
        kind = "photo" if tag == "img" else "video"
        return f'<{tag} src="tg://{kind}?id={media_id}"'

    return _MEDIA_TAG.sub(replace, html), ids


# ─── Rich-сообщение из Telegram → HTML ────────────────────────────────────────

_INLINE_TAG = {
    "bold": "b",
    "italic": "i",
    "underline": "u",
    "strikethrough": "s",
    "code": "code",
    "marked": "mark",
    "subscript": "sub",
    "superscript": "sup",
    "spoiler": "tg-spoiler",
}


def _kind(obj) -> str:
    """Вид блока или текста: enum aiogram или строка."""
    kind = getattr(obj, "type", None)
    return str(getattr(kind, "value", kind) or "")


def _rich_text(value) -> str:
    """RichTextUnion → строчный HTML. Неизвестные виды — их текстом."""
    if value is None:
        return ""
    if isinstance(value, str):
        return escape(value, quote=False)
    if isinstance(value, list | tuple):
        return "".join(_rich_text(item) for item in value)
    kind = _kind(value)
    if kind in _INLINE_TAG:
        tag = _INLINE_TAG[kind]
        return f"<{tag}>{_rich_text(value.text)}</{tag}>"
    if kind == "url":
        return f'<a href="{escape(value.url, quote=True)}">{_rich_text(value.text)}</a>'
    if kind == "anchor_link":
        return f'<a href="#{escape(value.anchor_name, quote=True)}">{_rich_text(value.text)}</a>'
    if kind == "custom_emoji":
        return escape(value.alternative_text, quote=False)
    if kind == "mathematical_expression":
        return f"<tg-math>{escape(value.expression, quote=False)}</tg-math>"
    if kind == "button":
        return _button_html(value.button)
    return _rich_text(getattr(value, "text", None))


def _button_html(button) -> str:
    if getattr(button, "url", None):
        url = escape(button.url, quote=True)
        return f'<tg-button type="url" url="{url}">{_rich_text(button.text)}</tg-button>'
    return _rich_text(button.text)


def _caption(caption) -> str:
    if caption is None:
        return ""
    credit = f"<cite>{_rich_text(caption.credit)}</cite>" if caption.credit else ""
    return f"<p>{_rich_text(caption.text)}{credit}</p>"


def _blocks(blocks) -> str:
    return "".join(_block(block) for block in blocks or [])


def _block(block) -> str:
    """Один блок → HTML. Плоский разбор по видам; неизвестный блок пропускается."""
    kind = _kind(block)
    if kind == "paragraph":
        return f"<p>{_rich_text(block.text)}</p>"
    if kind == "heading":
        size = min(max(block.size, 1), 6)
        return f"<h{size}>{_rich_text(block.text)}</h{size}>"
    if kind == "pre":
        language = f' class="language-{escape(block.language, quote=True)}"' if block.language else ""
        return f"<pre><code{language}>{_rich_text(block.text)}</code></pre>"
    if kind == "footer":
        return f"<footer>{_rich_text(block.text)}</footer>"
    if kind == "divider":
        return "<hr/>"
    if kind == "mathematical_expression":
        return f"<tg-math-block>{escape(block.expression, quote=False)}</tg-math-block>"
    if kind == "list":
        ordered = any((item.label or "").rstrip(".)").isdigit() for item in block.items)
        tag = "ol" if ordered else "ul"
        items = "".join(f"<li>{_list_item(item)}</li>" for item in block.items)
        return f"<{tag}>{items}</{tag}>"
    if kind in {"blockquote", "expandable_blockquote"}:
        opening = "<blockquote expandable>" if kind == "expandable_blockquote" else "<blockquote>"
        credit = f"<cite>{_rich_text(block.credit)}</cite>" if block.credit else ""
        return f"{opening}{_blocks(block.blocks)}{credit}</blockquote>"
    if kind == "pullquote":
        credit = f"<cite>{_rich_text(block.credit)}</cite>" if block.credit else ""
        return f"<aside>{_rich_text(block.text)}{credit}</aside>"
    if kind == "table":
        rows = "".join("<tr>" + "".join(_cell(cell) for cell in row) + "</tr>" for row in block.cells or [])
        caption = f"<caption>{_rich_text(block.caption)}</caption>" if block.caption else ""
        return f"<table>{caption}{rows}</table>"
    if kind == "details":
        opening = "<details open>" if block.is_open else "<details>"
        return f"{opening}<summary>{_rich_text(block.summary)}</summary>{_blocks(block.blocks)}</details>"
    if kind in {"collage", "slideshow"}:
        return _blocks(block.blocks) + _caption(block.caption)
    if kind == "buttons":
        return "<p>" + "".join(_button_html(button) for button in block.buttons) + "</p>"
    if kind in {"photo", "video", "animation", "audio", "document", "voice_note", "map"}:
        return f"<p>[{kind}]</p>" + _caption(getattr(block, "caption", None))
    if kind == "anchor":
        return f'<a name="{escape(block.name, quote=True)}"></a>'
    return ""


def _list_item(item) -> str:
    checkbox = ""
    if item.has_checkbox:
        checkbox = '<input type="checkbox" checked/>' if item.is_checked else '<input type="checkbox"/>'
    blocks = item.blocks or []
    # Пункт из одного абзаца — без лишнего <p>
    if len(blocks) == 1 and _kind(blocks[0]) == "paragraph":
        return checkbox + _rich_text(blocks[0].text)
    return checkbox + _blocks(blocks)


def _cell(cell) -> str:
    tag = "th" if cell.is_header else "td"
    return f"<{tag}>{_rich_text(cell.text)}</{tag}>"


def rich_to_html(rich_message) -> str:
    """RichMessage из Telegram → Rich HTML (медиа — пометками [photo] / [video])."""
    return _blocks(rich_message.blocks)


def media_file_ids(rich_message) -> list[str]:
    """file_id фото и видео rich-сообщения в порядке появления — как в with_media_refs."""
    found: list[str] = []

    def walk(blocks) -> None:
        for block in blocks or []:
            kind = _kind(block)
            if kind == "photo" and block.photo:
                found.append(block.photo[-1].file_id)
            elif kind == "video":
                found.append(block.video.file_id)
            walk(getattr(block, "blocks", None))
            for item in getattr(block, "items", None) or []:
                walk(item.blocks)

    walk(rich_message.blocks)
    return found
