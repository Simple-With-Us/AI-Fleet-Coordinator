FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MUSTER_PUSH_BIND=0.0.0.0 \
    MUSTER_PUSH_PORT=8091

WORKDIR /app

COPY scripts/muster_push /app/scripts/muster_push
RUN touch /app/scripts/__init__.py && chmod -R a=rX /app/scripts

USER 65532:65532

EXPOSE 8091

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8091/healthz', timeout=2).read()"]

ENTRYPOINT ["python3", "-I", "-m", "scripts.muster_push"]
