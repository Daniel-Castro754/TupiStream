FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/

RUN mkdir -p data

# Proxies reversos (Railway, Render, nginx) terminam TLS e mandam
# X-Forwarded-Proto/Host. O uvicorn só confia nesses cabeçalhos vindos de
# FORWARDED_ALLOW_IPS; ajuste para o IP/rede do proxy ou "*" quando a
# plataforma não permitir fixar. Com BASE_URL definida, os links gerados já
# usam a URL pública sem depender disso.
ENV FORWARDED_ALLOW_IPS=127.0.0.1

EXPOSE 8000

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips=\"${FORWARDED_ALLOW_IPS}\""]
