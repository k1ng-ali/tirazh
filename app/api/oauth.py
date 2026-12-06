"""
Страница входа OAuth (SPEC: вход через Telegram Login).

/oauth/login?request=…      — страница входа: кнопка «Войти через Telegram» (OpenID
                              Connect) или старый виджет, если OIDC не настроен
/oauth/telegram             — возврат из Telegram: ?code=…&state=… (OIDC) или
                              ?request=… с подписанными полями (старый виджет)
/oauth/dev-login            — только DEV_MODE: вход как MCP_DEV_TELEGRAM_ID без виджета
                              (виджет не работает на localhost: домен задаётся в BotFather)

После входа — редирект к MCP-клиенту с кодом авторизации.
"""

from html import escape

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.core.config import settings
from app.core.errors import InvalidInputError
from app.schemas.telegram import TelegramUserIn
from app.services.oauth_service import OAuthProvider
from app.telegram.login_widget import verify_login
from app.telegram.oidc import TelegramOidcClient

router = APIRouter(prefix="/oauth", tags=["OAuth"])

_provider: OAuthProvider | None = None


def init_oauth_routes(provider: OAuthProvider) -> None:
    global _provider
    _provider = provider


def _get_provider() -> OAuthProvider:
    if _provider is None:
        raise RuntimeError("OAuth is not configured")
    return _provider


_oidc: TelegramOidcClient | None = None


def oidc_client() -> TelegramOidcClient | None:
    """Клиент OIDC, если в .env есть TELEGRAM_CLIENT_ID и TELEGRAM_CLIENT_SECRET."""
    global _oidc
    if not (settings.TELEGRAM_CLIENT_ID and settings.TELEGRAM_CLIENT_SECRET):
        return None
    if _oidc is None or _oidc.client_id != settings.TELEGRAM_CLIENT_ID:
        _oidc = TelegramOidcClient(settings.TELEGRAM_CLIENT_ID, settings.TELEGRAM_CLIENT_SECRET)
    return _oidc


def redirect_uri() -> str:
    return f"{settings.PUBLIC_BASE_URL}/oauth/telegram"


def dev_login_enabled() -> bool:
    return settings.DEV_MODE and settings.MCP_DEV_TELEGRAM_ID is not None


_PAGE = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Вход в Tirazh</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; background: #f4f6f8; color: #1c2733;
         display: flex; min-height: 100vh; align-items: center; justify-content: center; margin: 0; }}
  .card {{ background: #fff; border-radius: 16px; padding: 32px 28px; max-width: 380px; width: 100%;
          box-shadow: 0 4px 24px rgba(0,0,0,.08); text-align: center; }}
  h1 {{ font-size: 22px; margin: 0 0 8px; }}
  p {{ color: #5b6b7b; line-height: 1.45; margin: 0 0 20px; }}
  .dev {{ margin-top: 24px; padding-top: 16px; border-top: 1px dashed #d5dde5; }}
  .tg {{ display: inline-block; background: #2aabee; color: #fff; text-decoration: none;
         border-radius: 10px; padding: 12px 22px; font-size: 16px; font-weight: 600; }}
  button {{ background: #2aabee; color: #fff; border: 0; border-radius: 10px; padding: 10px 18px;
           font-size: 15px; cursor: pointer; }}
  .muted {{ font-size: 13px; color: #8a99a8; }}
</style>
</head>
<body><div class="card">{body}</div></body>
</html>"""


def _page(body: str, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(_PAGE.format(body=body), status_code=status_code)


def _error_page(message: str) -> HTMLResponse:
    return _page(
        f"<h1>Не получилось войти</h1><p>{escape(message)}</p>"
        '<p class="muted">Начните подключение заново в вашем ИИ-клиенте.</p>',
        status_code=400,
    )


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: str = ""):
    try:
        client_name = await _get_provider().check_login_request(request)
    except InvalidInputError:
        return _error_page("Ссылка для входа устарела.")

    oidc = oidc_client()
    if oidc is not None:
        # Без автоперехода: пользователь видит, какой клиент просит доступ
        url = oidc.authorize_url(state=request, redirect_uri=redirect_uri())
        widget = f'<a class="tg" href="{escape(url)}">Войти через Telegram</a>'
    elif settings.BOT_USERNAME:
        auth_url = f"{redirect_uri()}?request={request}"
        widget = (
            '<script async src="https://telegram.org/js/telegram-widget.js?22" '
            f'data-telegram-login="{escape(settings.BOT_USERNAME)}" data-size="large" '
            f'data-auth-url="{escape(auth_url)}" data-request-access="write"></script>'
        )
    else:
        widget = '<p class="muted">Вход через Telegram не настроен.</p>'
    dev = ""
    if dev_login_enabled():
        dev = (
            '<div class="dev"><p class="muted">Режим разработки</p>'
            '<form method="post" action="/oauth/dev-login">'
            f'<input type="hidden" name="request" value="{escape(request)}">'
            '<button type="submit">Войти как dev-пользователь</button></form></div>'
        )
    return _page(
        "<h1>Вход в Tirazh</h1>"
        f"<p><b>{escape(client_name)}</b> просит доступ к вашим Telegram-каналам: "
        "создавать черновики и публиковать посты после вашего подтверждения.</p>"
        f"{widget}{dev}"
    )


@router.get("/telegram")
async def telegram_callback(request: Request):
    params = dict(request.query_params)
    if "state" in params:
        token = params["state"]
        oidc = oidc_client()
        if oidc is None or "code" not in params:
            # error=access_denied — пользователь отменил вход в Telegram
            return _error_page("Telegram не подтвердил вход. Попробуйте ещё раз.")
        try:
            # Ссылка ещё жива? Иначе незачем ходить в Telegram
            await _get_provider().check_login_request(token)
        except InvalidInputError:
            return _error_page("Ссылка для входа устарела.")
        try:
            tg_user = await oidc.login(code=params["code"], state=token, redirect_uri=redirect_uri())
        except InvalidInputError:
            return _error_page("Telegram не подтвердил вход. Попробуйте ещё раз.")
    else:
        token = params.pop("request", "")
        try:
            tg_user = verify_login(params, settings.BOT_TOKEN)
        except InvalidInputError:
            return _error_page("Telegram не подтвердил вход. Попробуйте ещё раз.")
    try:
        redirect = await _get_provider().complete_login(token, tg_user)
    except InvalidInputError:
        return _error_page("Ссылка для входа устарела.")
    return RedirectResponse(redirect, status_code=302)


@router.post("/dev-login")
async def dev_login(request: str = Form(...)):
    if not dev_login_enabled():
        return _error_page("Вход без Telegram выключен.")
    try:
        redirect = await _get_provider().complete_login(
            request, TelegramUserIn(telegram_user_id=settings.MCP_DEV_TELEGRAM_ID)
        )
    except InvalidInputError:
        return _error_page("Ссылка для входа устарела.")
    return RedirectResponse(redirect, status_code=302)
