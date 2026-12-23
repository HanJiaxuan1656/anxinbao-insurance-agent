FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY scripts ./scripts

EXPOSE 8001

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=6 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/health', timeout=5)"]

# 默认单 Worker 运行（限流器、冷却开关与短 TTL 目录缓存当前为进程内状态，连接上限由 DB_POOL_SIZE/DB_MAX_OVERFLOW/DB_COORDINATION_POOL_SIZE/DB_CHECKPOINT_POOL_MAX_SIZE 控制）
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001", "--workers", "1"]
