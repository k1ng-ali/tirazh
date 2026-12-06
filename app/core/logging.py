"""
Логирование всех процессов (API, бот, воркер).

- DEV_MODE: обычный текст для терминала;
- прод: одна строка JSON на запись — удобно читать `docker compose logs` и
  разбирать jq/любым сборщиком логов;
- ALERT_CHAT_ID задан: записи уровня ERROR и выше дублируются в Telegram (личка
  или служебный чат). Отправка в отдельном потоке, не чаще раза в
  ALERT_MIN_INTERVAL_SECONDS: остальное копится и уходит одним сообщением.
"""

import json
import logging
import queue
import threading
import time
import traceback
import urllib.parse
import urllib.request
from datetime import UTC, datetime

from app.core.config import settings

# Атрибуты LogRecord, которые не являются extra-полями
_RESERVED = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime", "taskName", "color_message"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        # extra={"post_id": ...} попадает в JSON отдельными полями
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


class TelegramAlertHandler(logging.Handler):
    """ERROR+ → сообщение в Telegram через Bot API (без aiogram: работает из любого потока)."""

    MAX_TEXT = 3500

    def __init__(self, bot_token: str, chat_id: str, service: str, min_interval: float = 60.0):
        super().__init__(level=logging.ERROR)
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.service = service
        self.min_interval = min_interval
        self._queue: queue.SimpleQueue[str] = queue.SimpleQueue()
        threading.Thread(target=self._run, name="telegram-alerts", daemon=True).start()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = f"{record.levelname} {record.name}: {record.getMessage()}"
            if record.exc_info:
                text += "\n" + "".join(traceback.format_exception(*record.exc_info)[-3:])
            self._queue.put(text)
        except Exception:  # логирование не должно ронять приложение
            self.handleError(record)

    def _run(self) -> None:
        while True:
            batch = [self._queue.get()]
            # Собираем всё, что пришло за интервал, — одно сообщение вместо лавины
            deadline = time.monotonic() + self.min_interval
            while (left := deadline - time.monotonic()) > 0:
                try:
                    batch.append(self._queue.get(timeout=left))
                except queue.Empty:
                    break
            self._send(batch)

    def _send(self, batch: list[str]) -> None:
        header = f"🚨 Tirazh / {self.service}"
        if len(batch) > 1:
            header += f" — {len(batch)} ошибок"
        text = (header + "\n\n" + "\n\n".join(batch))[: self.MAX_TEXT]
        data = urllib.parse.urlencode({"chat_id": self.chat_id, "text": text}).encode()
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        try:
            urllib.request.urlopen(url, data=data, timeout=10).close()
        except Exception:
            # Telegram недоступен — ошибка уже есть в обычном логе
            pass


def setup_logging(service: str) -> None:
    """Вызывается один раз при старте процесса: service — api / bot / worker."""
    handler = logging.StreamHandler()
    if settings.DEV_MODE:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    else:
        handler.setFormatter(JsonFormatter())

    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(settings.LOG_LEVEL)

    if settings.ALERT_CHAT_ID and settings.BOT_TOKEN:
        root.addHandler(
            TelegramAlertHandler(
                settings.BOT_TOKEN,
                settings.ALERT_CHAT_ID,
                service,
                min_interval=settings.ALERT_MIN_INTERVAL_SECONDS,
            )
        )

    # Логи uvicorn — тем же форматом через root
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).handlers[:] = []
        logging.getLogger(name).propagate = True
    # Каждый запрос httpx/aiogram в INFO — шум
    logging.getLogger("httpx").setLevel(logging.WARNING)
