"""
Проверка и очистка HTML-разметки поста под Telegram (parse_mode=HTML).

- Разрешённые теги остаются, неизвестные вырезаются (текст внутри сохраняется),
  ИИ получает предупреждение.
- Незакрытые и перепутанные теги — ошибка: Telegram такой текст не примет.
- Длина считается по видимому тексту в UTF-16, как считает Telegram.
"""

from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser
from urllib.parse import urlparse

from app.core.errors import InvalidInputError

TEXT_LIMIT = 4096
CAPTION_LIMIT = 1024

# Теги Telegram и их синонимы
SIMPLE_TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "tg-spoiler", "pre"}
# Теги, которые ИИ часто пишет по привычке: вырезаем без закрывающей пары
VOID_TAGS = {"img", "hr", "wbr", "meta", "input", "link"}
# Блочные теги: вырезаем, но после закрытия ставим перенос строки
BLOCK_TAGS = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6"}
LINK_SCHEMES = {"http", "https", "tg"}

ALLOWED_TAGS_HINT = (
    "Use only Telegram HTML: <b>, <i>, <u>, <s>, <a href>, <code>, <pre>, "
    "<blockquote>, <tg-spoiler>. Use plain newlines instead of <p> and <br>."
)


@dataclass
class FormattedText:
    html: str
    # Длина видимого текста в UTF-16 code units
    length: int
    warnings: list[str] = field(default_factory=list)


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


class _Sanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.text_parts: list[str] = []
        # (тег, выведен ли он в результат)
        self.stack: list[tuple[str, bool]] = []
        self.stripped: set[str] = set()
        self.bad_links = 0
        self.errors: list[str] = []

    # ─── Разбор ───────────────────────────────────────────────────────────────

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_map = dict(attrs)
        if tag == "br":
            self._text("\n")
            return
        if tag in VOID_TAGS:
            self.stripped.add(tag)
            return

        rendered = self._render_open(tag, attrs_map)
        if rendered is None:
            if tag != "a":
                self.stripped.add(tag)
            self.stack.append((tag, False))
            return
        self.parts.append(rendered)
        self.stack.append((tag, True))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self._text("\n")
        elif tag not in SIMPLE_TAGS:
            self.stripped.add(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag == "br" or tag in VOID_TAGS:
            return
        if not self.stack or self.stack[-1][0] != tag:
            expected = f"</{self.stack[-1][0]}>" if self.stack else "nothing"
            self.errors.append(f"Unexpected closing tag </{tag}> (expected {expected})")
            return
        _, emitted = self.stack.pop()
        if emitted:
            self.parts.append(f"</{tag}>")
        elif tag in BLOCK_TAGS:
            self._text("\n")

    def handle_data(self, data: str) -> None:
        self._text(data)

    # ─── Вывод ────────────────────────────────────────────────────────────────

    def _text(self, data: str) -> None:
        self.parts.append(escape(data, quote=False))
        self.text_parts.append(data)

    def _render_open(self, tag: str, attrs: dict[str, str | None]) -> str | None:
        """HTML открывающего тега или None, если тег вырезается."""
        if tag in SIMPLE_TAGS:
            return f"<{tag}>"
        if tag == "span" and attrs.get("class") == "tg-spoiler":
            return '<span class="tg-spoiler">'
        if tag == "blockquote":
            return "<blockquote expandable>" if "expandable" in attrs else "<blockquote>"
        if tag == "code":
            language = attrs.get("class") or ""
            inside_pre = bool(self.stack) and self.stack[-1][0] == "pre"
            if inside_pre and language.startswith("language-"):
                return f'<code class="{escape(language)}">'
            return "<code>"
        if tag == "a":
            href = (attrs.get("href") or "").strip()
            if urlparse(href).scheme in LINK_SCHEMES:
                return f'<a href="{escape(href)}">'
            self.bad_links += 1
            return None
        return None


def sanitize_html(text: str) -> FormattedText:
    """Очистка разметки. InvalidInputError — если разметка сломана."""
    parser = _Sanitizer()
    parser.feed(text)
    parser.close()

    errors = list(parser.errors)
    errors += [f"Unclosed tag <{tag}>" for tag, _ in reversed(parser.stack)]
    if errors:
        raise InvalidInputError("Broken HTML markup: " + "; ".join(errors), hint=ALLOWED_TAGS_HINT)

    warnings = []
    if parser.stripped:
        tags = ", ".join(f"<{tag}>" for tag in sorted(parser.stripped))
        warnings.append(f"Removed tags not supported by Telegram: {tags}. {ALLOWED_TAGS_HINT}")
    if parser.bad_links:
        warnings.append("Removed links without http(s):// or tg:// address; their text is kept.")

    visible = "".join(parser.text_parts).strip()
    return FormattedText(html="".join(parser.parts).strip(), length=utf16_len(visible), warnings=warnings)


@dataclass(frozen=True)
class MediaSpec:
    """Что важно для проверки текста: вид медиа и есть ли публичная ссылка."""

    kind: str
    url: str | None = None


def validate_post_content(text: str, media: MediaSpec | None) -> FormattedText:
    """
    Текст и медиа поста против лимитов Telegram (SPEC 1.1 «Картинки», 1.2 «Медиа»).

    - Фото по URL: текст до 1024 — подпись, длиннее — сообщение с большим превью
      картинки.
    - Видео и фото из загрузки: только подпись, до 1024 символов.
    """
    if media is not None and media.url is not None:
        if urlparse(media.url).scheme not in {"http", "https"}:
            raise InvalidInputError(
                "Media url must be an http(s) URL", hint="Pass a direct public link to the file."
            )

    formatted = sanitize_html(text)

    if formatted.length == 0 and media is None:
        raise InvalidInputError("Post is empty", hint="Pass the post text in the text field.")
    if formatted.length > TEXT_LIMIT:
        raise InvalidInputError(
            f"Post text is {formatted.length} characters, Telegram limit is {TEXT_LIMIT}",
            hint="Shorten the post or split it into two posts.",
        )
    if media is None or formatted.length <= CAPTION_LIMIT:
        return formatted

    if media.kind == "photo" and media.url is not None:
        formatted.warnings.append(
            f"Text is longer than {CAPTION_LIMIT} characters, so it can't be a photo caption: "
            "the post will be published as text with a large image preview above it."
        )
        return formatted
    if media.kind == "photo":
        raise InvalidInputError(
            f"Post text is {formatted.length} characters, a photo caption can be at most {CAPTION_LIMIT}",
            hint=f"Shorten the text to {CAPTION_LIMIT} characters. A longer text needs the image as a "
            "public url: then it is shown as a large preview above the text.",
        )
    raise InvalidInputError(
        f"Post text is {formatted.length} characters, a video caption can be at most {CAPTION_LIMIT}",
        hint=f"Shorten the text to {CAPTION_LIMIT} characters, or publish the long text as a separate post.",
    )
