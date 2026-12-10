FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt requirements-dev.txt ./
# dev requirements too, so `make test` can run inside the same image
RUN pip install -r requirements-dev.txt

COPY . .

EXPOSE 8000

# migrate, make sure the admin token and demo key exist, then serve
CMD ["sh", "-c", "alembic upgrade head && python -m scripts.seed && uvicorn app.asgi:app --host 0.0.0.0 --port 8000"]
