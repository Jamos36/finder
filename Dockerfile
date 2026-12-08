# Comms Triage MVP — single container, port 8020
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/app/var \
    POLICY_DIR=/app/policies

WORKDIR /app

RUN groupadd --system app && useradd --system --gid app --home-dir /app --no-create-home app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# web/, data/ and policies/ may be empty (empty policy repository is a supported state).
# Copying the parent directories with a trailing slash works even when they contain no files.
COPY app/ ./app/
COPY web/ ./web/
COPY data/ ./data/
COPY policies/ ./policies/

RUN mkdir -p /app/var && chown -R app:app /app/var

USER app

EXPOSE 8020
VOLUME ["/app/var"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8020/api/health', timeout=4).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8020"]
