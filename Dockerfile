FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY tenant_operator/ tenant_operator/

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin kopf
USER 10001

ENTRYPOINT ["kopf", "run", "--standalone", "--all-namespaces", "-m", "tenant_operator.main"]