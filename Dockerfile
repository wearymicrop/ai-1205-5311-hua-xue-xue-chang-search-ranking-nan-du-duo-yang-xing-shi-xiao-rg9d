FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    SKI_RANK_HOST=0.0.0.0 \
    SKI_RANK_PORT=8000 \
    SKI_RANK_DB_PATH=/app/data/ski_resort_rank.db \
    SKI_RANK_POLICY_PATH=/app/configs/ski_rank_policy.json \
    SKI_RANK_SEED_PATH=/app/sample_data/resort_inventory_seed.json

WORKDIR /app

COPY pyproject.toml requirements.txt ./
COPY configs ./configs
COPY src ./src
COPY sample_data ./sample_data
COPY docs ./docs
COPY tests ./tests

RUN mkdir -p /app/data

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"

CMD ["python3", "-m", "ski_resort_rank.server", "--host", "0.0.0.0", "--port", "8000"]
