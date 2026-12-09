FROM python:3.11-slim

WORKDIR /app

# libatomic1: o Node do driver Playwright (desde Node 25) linka contra libatomic.so.1.
# Sem ele, `playwright install-deps` nem chega a rodar no python:3.11-slim.
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    libatomic1 \
    && rm -rf /var/lib/apt/lists/*

# Instala todas as dependências declaradas (incluindo playwright-stealth)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN playwright install-deps chromium

COPY . /app
ENV PYTHONPATH=/app
ENV PYTHONDONTWRITEBYTECODE=1

RUN useradd --create-home --uid 1000 appuser \
    && chown -R appuser:appuser /app
USER appuser

CMD ["python", "src/producer.py"]
