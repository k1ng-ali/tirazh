import pytest

from app.core.errors import InvalidInputError
from app.telegram.formatting import TEXT_LIMIT, MediaSpec, sanitize_html, utf16_len, validate_post_content


def test_allowed_tags_kept():
    html = "<b>b</b> <i>i</i> <u>u</u> <s>s</s> <tg-spoiler>x</tg-spoiler> <blockquote>q</blockquote>"
    assert sanitize_html(html).html == html


def test_synonyms_and_special_tags_kept():
    html = (
        '<strong>a</strong><em>b</em><span class="tg-spoiler">c</span>'
        '<pre><code class="language-python">x</code></pre><blockquote expandable>q</blockquote>'
    )
    assert sanitize_html(html).html == html


def test_text_is_escaped_and_entities_preserved():
    result = sanitize_html("5 < 6 &amp; 7 > 3")
    assert result.html == "5 &lt; 6 &amp; 7 &gt; 3"
    assert result.length == len("5 < 6 & 7 > 3")


def test_unknown_tags_stripped_with_warning():
    result = sanitize_html("<p>one</p><p>two</p><h1>t</h1><img src=x>")
    assert result.html == "one\ntwo\nt"
    assert "<p>" in result.warnings[0] and "<img>" in result.warnings[0]


def test_br_becomes_newline_without_warning():
    result = sanitize_html("a<br>b<br/>c")
    assert result.html == "a\nb\nc"
    assert result.warnings == []


def test_link_with_bad_scheme_removed_text_kept():
    result = sanitize_html('<a href="javascript:alert(1)">click</a> <a href="https://x.io?a=1&b=2">ok</a>')
    assert result.html == 'click <a href="https://x.io?a=1&amp;b=2">ok</a>'
    assert any("links" in warning for warning in result.warnings)


def test_code_language_only_inside_pre():
    assert sanitize_html('<code class="language-js">x</code>').html == "<code>x</code>"


@pytest.mark.parametrize("html", ["<b>open", "<b><i>x</b></i>", "text</b>"])
def test_broken_markup_is_error(html):
    with pytest.raises(InvalidInputError) as exc:
        sanitize_html(html)
    assert "Broken HTML" in exc.value.message
    assert exc.value.hint


def test_length_counts_visible_text_in_utf16():
    # Эмодзи вне BMP — 2 единицы UTF-16, как считает Telegram
    assert sanitize_html("<b>😀</b>").length == 2
    assert utf16_len("abc") == 3


def test_validate_rejects_too_long_text():
    with pytest.raises(InvalidInputError) as exc:
        validate_post_content("a" * (TEXT_LIMIT + 1), None)
    assert str(TEXT_LIMIT) in exc.value.message


def test_validate_limit_ignores_markup():
    text = "<b>" + "a" * TEXT_LIMIT + "</b>"
    assert validate_post_content(text, None).length == TEXT_LIMIT


def test_validate_empty_post_without_image():
    with pytest.raises(InvalidInputError):
        validate_post_content("  <b> </b> ", None)


PHOTO = MediaSpec(kind="photo", url="https://example.com/a.png")


def test_validate_image_only_post_ok():
    assert validate_post_content("", PHOTO).length == 0


def test_validate_bad_image_url():
    with pytest.raises(InvalidInputError):
        validate_post_content("text", MediaSpec(kind="photo", url="file:///etc/passwd"))


def test_validate_long_caption_warns():
    result = validate_post_content("a" * 1500, PHOTO)
    assert any("1024" in warning for warning in result.warnings)


@pytest.mark.parametrize(
    "media",
    [
        MediaSpec(kind="video", url="https://example.com/a.mp4"),
        MediaSpec(kind="video"),
        # Фото из загрузки: URL нет, превью ссылки невозможно
        MediaSpec(kind="photo"),
    ],
)
def test_validate_long_caption_rejected_for_video_and_uploads(media):
    with pytest.raises(InvalidInputError) as exc:
        validate_post_content("a" * 1025, media)
    assert "1024" in exc.value.message


def test_validate_video_caption_at_limit_ok():
    assert validate_post_content("a" * 1024, MediaSpec(kind="video")).warnings == []
