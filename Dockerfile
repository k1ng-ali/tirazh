FROM python:3.12-slim

WORKDIR /app

# Копируем зависимости отдельно (кэш Docker слоёв)
COPY requirements.txt /app/
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1

EXPOSE 8000

# Миграции при старте (см. SPEC: «Миграции БД при старте»)
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
