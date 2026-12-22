# Debian sürümü sabit: slim etiketi yeni Debian sürümüne geçince postgresql-client (pg_dump) majörü ve sistem
# kütüphaneleri sessizce değişir. Pi'deki imaj 2026-12 itibarıyla trixie (Debian 13, pg_dump 17); yükseltme docs/ops.md.
FROM python:3.11-slim-trixie

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq-dev gcc postgresql-client curl unzip && \
    curl -fsSL https://rclone.org/install.sh | bash && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt

COPY . .

EXPOSE 8000

CMD ["uvicorn", "src.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
