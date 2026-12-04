import os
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
