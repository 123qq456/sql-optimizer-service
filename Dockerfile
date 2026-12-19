# Linux base: pyhive/sasl deps (Hive/Spark) install cleanly here
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /srv/sql-optimizer

# build deps for pymssql/sasl wheels fallback, then runtime cleanup
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc g++ unixodbc-dev freetds-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-hive.txt ./
RUN pip install -r requirements.txt -r requirements-hive.txt \
    || pip install -r requirements.txt

COPY app/ app/
COPY config/ config/
COPY data/ data/

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
