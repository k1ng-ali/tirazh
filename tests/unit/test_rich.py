"""Rich Message (SPEC 1.3): проверка Rich HTML, подстановка медиа, отправка, разбор ответа Telegram."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.types import (
    InputMediaPhoto,
    InputMediaVideo,
    Message,
    PhotoSize,
    RichBlockCaption,
    RichBlockCollage,
    RichBlockDetails,
    RichBlockList,
    RichBlockListItem,
    RichBlockParagraph,
    RichBlockPhoto,
    RichBlockSectionHeading,
    RichBlockTable,
    RichBlockTableCell,
    RichBlockVideo,
    RichMessage,
    RichTextBold,
    RichTextUrl,
    Video,
)

from app.core.errors import InvalidInputError
from app.telegram.gateway import RejectedError, SentMessage, TelegramGateway
from app.telegram.renderer import RenderModeEnum, render_post
from app.telegram.rich import (
    MAX_BLOCKS,
    MAX_DEPTH,
    MAX_MEDIA,
    MAX_TABLE_COLUMNS,
    RICH_TEXT_LIMIT,
    RichMediaRef,
    media_file_ids,
    rich_to_html,
    sanitize_rich_html,
    with_media_refs,
)

# ─── Проверка Rich HTML ───────────────────────────────────────────────────────


def test_allowed_tags_and_attributes_kept():
    html = (
        '<h2>Title</h2><p>Hi <b>bold</b> <mark>m</mark> <a href="https://t.me">link</a></p>'
        '<ol start="3"><li>one</li><li><input type="checkbox" checked> done</li></ol>'
        '<table bordered striped><tr><th>a</th><td colspan="2">b</td></tr></table>'
        "<details open><summary>More</summary><p>body</p></details>"
        "<blockquote expandable><p>q</p><cite>Author</cite></blockquote>"
        '<pre><code class="language-python">x = 1</code></pre><hr/><footer>end</footer>'
    )
    result = sanitize_rich_html(html)
    assert result.html == html.replace('<input type="checkbox" checked>', '<input type="checkbox" checked/>')
    assert result.warnings == [] and result.media == []


def test_unknown_tags_stripped_with_warning_and_text_kept():
    result = sanitize_rich_html("<div><p>Hi<br>there</p></div><span>x</span>")
    assert result.html == "<p>Hithere</p>x"
    assert "<br>" in result.warnings[0] and "<div>" in result.warnings[0]


def test_unknown_attributes_dropped_and_bad_links_removed():
    result = sanitize_rich_html(
        '<p style="color:red">a <a href="javascript:alert(1)">x</a> <a href="#top">top</a></p>'
    )
    assert result.html == '<p>a x <a href="#top">top</a></p>'
    assert any("link" in warning for warning in result.warnings)


def test_media_collected_in_order():
    result = sanitize_rich_html(
        '<figure><img src="https://e.com/a.png"/><figcaption>A</figcaption></figure>'
        '<tg-collage><video src="upload:12"></video><img src="upload://7"/></tg-collage>'
        '<p>emoji <img src="tg://emoji?id=5" alt="🔥"/></p>'
    )
    assert result.media == [
        RichMediaRef(kind="photo", url="https://e.com/a.png"),
        RichMediaRef(kind="video", upload_id=12),
        RichMediaRef(kind="photo", upload_id=7),
    ]


def test_media_only_post_is_not_empty():
    assert sanitize_rich_html('<video src="https://e.com/v.mp4"/>').media[0].kind == "video"


@pytest.mark.parametrize(
    ("html", "error"),
    [
        ("<p>open", "Unclosed tag <p>"),
        ("<b><i>x</b></i>", "Unexpected closing tag"),
        ('<img src="ftp://e.com/a.png"/>', "Unsupported media src"),
        ("<img/>", "without src"),
        ('<audio src="https://e.com/a.mp3"></audio>', "<audio> is not supported"),
        ('<tg-button type="callback_data">x</tg-button>', 'use type="url"'),
        ('<tg-button type="url" url="javascript:1">x</tg-button>', "needs url"),
        ("<p> </p>", "Post is empty"),
    ],
)
def test_broken_rich_html_rejected(html, error):
    with pytest.raises(InvalidInputError) as info:
        sanitize_rich_html(html)
    assert error in info.value.message


@pytest.mark.parametrize(
    ("html", "error"),
    [
        ("<p>" + "a" * (RICH_TEXT_LIMIT + 1) + "</p>", str(RICH_TEXT_LIMIT)),
        ("<p>a</p>" * (MAX_BLOCKS + 1), str(MAX_BLOCKS)),
        ("<b>" * (MAX_DEPTH + 1) + "x" + "</b>" * (MAX_DEPTH + 1), str(MAX_DEPTH)),
        ('<img src="https://e.com/a.png"/>' * (MAX_MEDIA + 1), str(MAX_MEDIA)),
        ("<table><tr>" + "<td>x</td>" * (MAX_TABLE_COLUMNS + 1) + "</tr></table>", str(MAX_TABLE_COLUMNS)),
    ],
)
def test_telegram_limits_enforced(html, error):
    with pytest.raises(InvalidInputError) as info:
        sanitize_rich_html(html)
    assert error in info.value.message


def test_limit_exactly_at_max_is_ok():
    assert sanitize_rich_html("<p>" + "a" * RICH_TEXT_LIMIT + "</p>").length == RICH_TEXT_LIMIT
    assert len(sanitize_rich_html('<img src="https://e.com/a.png"/>' * MAX_MEDIA).media) == MAX_MEDIA


def test_with_media_refs_replaces_src_in_order():
    html = sanitize_rich_html(
        '<img src="https://e.com/a.png"/><p><img src="tg://emoji?id=5" alt=""/></p>'
        '<video src="upload:3"></video>'
    ).html
    replaced, ids = with_media_refs(html)
    assert ids == ["m0", "m1"]
    assert '<img src="tg://photo?id=m0"/>' in replaced
    assert '<video src="tg://video?id=m1"></video>' in replaced
    # Кастомный эмодзи не трогаем
    assert 'src="tg://emoji?id=5"' in replaced


# ─── Ответ Telegram → HTML ────────────────────────────────────────────────────


def photo(file_id: str) -> list[PhotoSize]:
    return [
        PhotoSize(file_id=f"{file_id}-small", file_unique_id="s", width=90, height=90),
        PhotoSize(file_id=file_id, file_unique_id="b", width=1280, height=720),
    ]


def video(file_id: str) -> Video:
    return Video(file_id=file_id, file_unique_id="v", width=1280, height=720, duration=5)


RICH = RichMessage(
    blocks=[
        RichBlockSectionHeading(text="Title", size=2),
        RichBlockParagraph(
            text=["Hi ", RichTextBold(text="bold"), " ", RichTextUrl(text="x", url="https://t.me")]
        ),
        RichBlockList(
            items=[
                RichBlockListItem(label="1.", blocks=[RichBlockParagraph(text="one")]),
                RichBlockListItem(label="2.", blocks=[RichBlockParagraph(text="two")]),
            ]
        ),
        RichBlockPhoto(photo=photo("ph-1"), caption=RichBlockCaption(text="cap")),
        RichBlockDetails(
            summary="More",
            blocks=[
                RichBlockCollage(
                    blocks=[RichBlockVideo(video=video("vid-1")), RichBlockPhoto(photo=photo("ph-2"))]
                )
            ],
        ),
        RichBlockTable(
            cells=[
                [
                    RichBlockTableCell(align="left", valign="top", text="a", is_header=True),
                    RichBlockTableCell(align="left", valign="top", text="b"),
                ]
            ]
        ),
    ]
)


def test_rich_to_html_keeps_structure_and_marks_media():
    html = rich_to_html(RICH)
    assert html.startswith('<h2>Title</h2><p>Hi <b>bold</b> <a href="https://t.me">x</a></p>')
    assert "<ol><li>one</li><li>two</li></ol>" in html
    assert "<p>[photo]</p><p>cap</p>" in html
    assert "<details><summary>More</summary><p>[video]</p><p>[photo]</p></details>" in html
    assert "<table><tr><th>a</th><td>b</td></tr></table>" in html


def test_media_file_ids_in_document_order():
    # Самый большой размер фото; вложенные блоки — по порядку
    assert media_file_ids(RICH) == ["ph-1", "vid-1", "ph-2"]


# ─── Отправка и правка ────────────────────────────────────────────────────────


def rich_rendered():
    media = [
        MagicMock(kind="photo", url="https://e.com/a.png", file_id=None),
        MagicMock(kind="video", url=None, file_id="vid-file"),
    ]
    html = '<p>Hi</p><img src="https://e.com/a.png"/><video src="upload:3"></video>'
    return render_post(html, media, "rich")


def test_render_rich_post_uses_file_id_or_url():
    rendered = rich_rendered()
    assert rendered.mode == RenderModeEnum.rich and not rendered.has_media_file
    assert [item.source for item in rendered.rich_media] == ["https://e.com/a.png", "vid-file"]


@pytest.mark.asyncio
async def test_send_rich_message_passes_media_by_reference():
    bot = MagicMock()
    message = MagicMock(spec=Message, message_id=11, photo=None, video=None, rich_message=RICH)
    bot.send_rich_message = AsyncMock(return_value=message)

    sent = await TelegramGateway(bot).send_rendered(1, rich_rendered(), reply_markup="kb")

    kwargs = bot.send_rich_message.await_args.kwargs
    rich = kwargs["rich_message"]
    assert rich.html == '<p>Hi</p><img src="tg://photo?id=m0"/><video src="tg://video?id=m1"></video>'
    assert [item.id for item in rich.media] == ["m0", "m1"]
    assert (
        isinstance(rich.media[0].media, InputMediaPhoto)
        and rich.media[0].media.media == "https://e.com/a.png"
    )
    assert isinstance(rich.media[1].media, InputMediaVideo) and rich.media[1].media.media == "vid-file"
    assert kwargs["reply_markup"] == "kb"
    assert sent == SentMessage(message_id=11, media_file_ids=("ph-1", "vid-1", "ph-2"))


@pytest.mark.asyncio
async def test_rich_without_media_sends_no_media_list():
    bot = MagicMock()
    bot.send_rich_message = AsyncMock(return_value=True)
    await TelegramGateway(bot).send_rendered(1, render_post("<p>Hi</p>", [], "rich"))
    assert bot.send_rich_message.await_args.kwargs["rich_message"].media is None


@pytest.mark.asyncio
async def test_rich_media_count_mismatch_is_rejected_before_sending():
    bot = MagicMock()
    bot.send_rich_message = AsyncMock()
    with pytest.raises(RejectedError):
        await TelegramGateway(bot).send_rendered(
            1, render_post('<img src="https://e.com/a.png"/>', [], "rich")
        )
    bot.send_rich_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_edit_rich_message_uses_edit_message_text():
    bot = MagicMock()
    bot.edit_message_text = AsyncMock(return_value=True)
    await TelegramGateway(bot).edit_rendered(1, 2, rich_rendered(), keep_media=True)
    kwargs = bot.edit_message_text.await_args.kwargs
    assert kwargs["message_id"] == 2 and kwargs["rich_message"].html.startswith("<p>Hi</p>")
