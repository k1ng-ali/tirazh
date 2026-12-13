"""Подсказки о формате поста (text / rich) для ИИ."""

from app.enums.post_format import FormatPreferenceEnum as P
from app.enums.post_format import PostFormatEnum as F
from app.services.format_hints import format_hints, structure_signs


def test_short_post_has_no_signs():
    assert structure_signs("<b>Релиз 1.2</b>\nВышла новая версия.") == []
    assert format_hints(F.text, P.auto, "Короткий пост") == []


def test_list_lines_detected():
    text = "Что нового:\n1. Видео\n2. Медиа\n3. Rich\n"
    assert structure_signs(text) == ["a list of 3 items"]
    bullets = "Итоги:\n• раз\n• два\n<b>•</b> три"
    assert structure_signs(bullets) == ["a list of 3 items"]
    emoji = "✅ раз\n✅ два\n✅ три"
    assert structure_signs(emoji) == ["a list of 3 items"]


def test_two_items_are_not_a_list():
    assert structure_signs("- раз\n- два") == []


def test_long_text_and_rich_tags():
    assert structure_signs("а" * 1001) == ["over 1000 characters"]
    assert structure_signs("<h2>Гайд</h2>текст") == ["headings, lists or tables in the markup"]


def test_auto_suggests_rich_for_structured_text():
    [hint] = format_hints(F.text, P.auto, "1. a\n2. b\n3. c")
    assert 'format="rich"' in hint and "a list of 3 items" in hint


def test_channel_preference_wins():
    [hint] = format_hints(F.text, P.rich, "Короткий пост")
    assert "prefers rich" in hint
    assert format_hints(F.text, P.text, "1. a\n2. b\n3. c") == []
    [hint] = format_hints(F.rich, P.text, "<p>x</p>")
    assert "prefers plain text" in hint
    assert format_hints(F.rich, P.auto, "<p>x</p>") == []
    assert format_hints(F.rich, P.rich, "<p>x</p>") == []
