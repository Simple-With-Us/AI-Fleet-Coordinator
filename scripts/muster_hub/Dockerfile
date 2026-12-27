FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MUSTER_HUB_BIND=0.0.0.0 \
    MUSTER_HUB_PORT=8080 \
    MUSTER_HUB_DB=/data/muster-hub.sqlite3

WORKDIR /app

COPY scripts/muster_hub /app/scripts/muster_hub
RUN touch /app/scripts/__init__.py && chmod -R a=rX /app/scripts

USER 65532:65532

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2).read()"]

ENTRYPOINT ["python3", "-I", "-u", "-B", "/app/scripts/muster_hub/__main__.py"]
CMD ["serve"]
