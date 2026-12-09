FROM portal.works.prod.sbt:8998/sbt_dev/dapp/base/python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

ARG HTTP_PROXY=http://osc.prod.sbt:3210
ARG HTTPS_PROXY=http://osc.prod.sbt:3210

# Корневой CA (PEM). Расширение обязательно .crt, иначе update-ca-certificates его пропустит.
COPY certs/works-chain.crt /usr/local/share/ca-certificates/works-chain.crt
RUN update-ca-certificates

# httpx / requests / pip используют системный бандл вместо certifi
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    PIP_CERT=/etc/ssl/certs/ca-certificates.crt

WORKDIR /app

COPY requirements.txt .

RUN --mount=type=secret,id=netrc,target=/root/.netrc \
    pip install --no-cache-dir \
        --trusted-host osc.prod.sbt --trusted-host pypi.org --trusted-host files.pythonhosted.org \
        --disable-pip-version-check --timeout 250 \
        -r requirements.txt
COPY app ./app

EXPOSE 8000

CMD ["sh", "-c", "uvicorn app.main:app --host ${APP_HOST:-0.0.0.0} --port ${APP_PORT:-8000}"]