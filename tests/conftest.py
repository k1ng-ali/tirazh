import os
import socket
import sys
import time
from pathlib import Path

# Настройкам нужны DB_* при импорте. Если .env нет (CI, чистый клон), подставляем
# заглушки: unit-тестам БД не нужна, а тесты с БД сами пропустятся.
# Если .env есть, ничего не трогаем: переменные окружения перекрыли бы .env.
if not (Path(__file__).resolve().parents[1] / ".env").exists():
    os.environ.setdefault("DB_HOST", "localhost")
    os.environ.setdefault("DB_PORT", "5450")
    os.environ.setdefault("DB_USER", "tgpub")
    os.environ.setdefault("DB_PASSWORD", "tgpub")
    os.environ.setdefault("DB_NAME", "tgpub")


# ─── Windows: WinError 10013 при создании event loop ──────────────────────────
# Event loop на Windows создаёт socketpair через локальный TCP-сокет. На машине
# разработки Windows периодически на короткое время запрещает создавать сокеты
# (PermissionError 10013) — вероятно, фаервол/антивирус/песочница. К коду
# приложения это не относится; в Linux-контейнерах проблемы нет. Повторяем с паузой.
if sys.platform == "win32":
    _original_socketpair = socket.socketpair

    def _socketpair_with_retry(*args, **kwargs):
        for attempt in range(12):
            try:
                return _original_socketpair(*args, **kwargs)
            except PermissionError:
                time.sleep(0.05 * (attempt + 1))
        return _original_socketpair(*args, **kwargs)

    socket.socketpair = _socketpair_with_retry
