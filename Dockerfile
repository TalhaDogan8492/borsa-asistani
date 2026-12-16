# syntax=docker/dockerfile:1
# Borsa Asistanı imajı. Bot ve web paneli aynı imajdan, farklı komutla çalışır
# (bkz. docker-compose.yml). Veri, log ve yedekler /data altındadır.

ARG PYTHON_IMAGE=python:3.13-slim-trixie

FROM ghcr.io/astral-sh/uv:0.11.9 AS uv

# --- derleme: bağımlılıklar ve paket bir sanal ortama kurulur -------------------------
FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src

# Önce yalnızca bağımlılıklar: kod değişince bu katman önbellekten gelir
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project

COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

# --- çalışma imajı: derleme araçları ve kaynak kod olmadan -------------------------------
FROM ${PYTHON_IMAGE}

# LightGBM (tahmin modelleri) OpenMP çalışma kütüphanesine ihtiyaç duyar
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 1000 borsa \
    && useradd --uid 1000 --gid borsa --create-home --shell /usr/sbin/nologin borsa \
    && mkdir /data && chown borsa:borsa /data

COPY --from=build /app/.venv /app/.venv

ARG BORSA_REVISION=""
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Europe/Istanbul \
    BORSA_DATA_DIR=/data \
    BORSA_REVISION=${BORSA_REVISION}

WORKDIR /app
USER borsa
EXPOSE 8000
CMD ["borsa", "--help"]
