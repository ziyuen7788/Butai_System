FROM python:3.12-slim-bookworm AS builder
WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev && rm -rf /var/lib/apt/lists/*
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && pip install --no-cache-dir -r requirements.txt

FROM python:3.12-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    TZ=Asia/Hong_Kong \
    PORT=7860
WORKDIR /app
COPY --from=builder /opt/venv /opt/venv

# Hugging Face Spaces 強制使用 UID 1000 執行容器
RUN groupadd -g 1000 butaibot && useradd -u 1000 -g butaibot -m butaibot

COPY --chown=butaibot:butaibot main.py .
COPY --chown=butaibot:butaibot hf_entrypoint.py .
COPY --chown=butaibot:butaibot core/ ./core/
COPY --chown=butaibot:butaibot schemas/ ./schemas/
COPY --chown=butaibot:butaibot services/ ./services/
COPY --chown=butaibot:butaibot cogs/ ./cogs/

USER butaibot
EXPOSE 7860
CMD ["python", "hf_entrypoint.py"]
