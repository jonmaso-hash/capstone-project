# syntax=docker/dockerfile:1

# ---- Builder stage: install Python dependencies ----
FROM python:3.14-slim AS builder

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
# CPU-only PyTorch, installed before the rest of requirements.txt.
# torch from the default index on Linux pulls NVIDIA CUDA packages -- several
# gigabytes this image can never use, since production runs on CPU instances.
# The version is read from requirements.txt so the two cannot drift, and
# 2.12.0+cpu satisfies the torch==2.12.0 pin (PEP 440 ignores the +cpu local
# label), so the requirements install below leaves it in place.
RUN TORCH_VERSION="$(grep -iE '^torch==' requirements.txt | head -1 | cut -d= -f3 | tr -d '[:space:]')" \
    && test -n "$TORCH_VERSION" \
    && pip install --no-cache-dir --user \
        --index-url https://download.pytorch.org/whl/cpu \
        "torch==${TORCH_VERSION}"
RUN pip install --no-cache-dir --user -r requirements.txt

# ---- Final stage: runtime image ----
FROM python:3.14-slim

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/bash appuser

COPY --from=builder /root/.local /home/appuser/.local
COPY . .

RUN chown -R appuser:appuser /app \
    && chmod +x docker-entrypoint.sh
USER appuser

ENV PATH=/home/appuser/.local/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=config.settings

# The release this image was built from (full git SHA): docker build --build-arg RELEASE_SHA=<sha> ...
# Web and workers run the same image, so they report the same release; IC Memo checkout stays closed until
# every live worker reports the web's release (zelda_api/ic_memo_readiness.py). Empty keeps it closed.
ARG RELEASE_SHA=""
ENV RELEASE_SHA=${RELEASE_SHA}

EXPOSE 8000

# collectstatic needs real secrets (SECRET_KEY etc.) that only exist at
# container runtime, not at `docker build` time — see docker-entrypoint.sh.
ENTRYPOINT ["./docker-entrypoint.sh"]
# Bind, worker count and timeouts come from gunicorn.conf.py, which reads the
# environment (PORT, WEB_CONCURRENCY, GUNICORN_TIMEOUT, ...). Flags here would
# override that file, so none are passed.
CMD ["gunicorn", "config.wsgi:application", "--config", "gunicorn.conf.py"]
