FROM python:3.15-slim
# curl is the Infisical boot loader's HTTP transport (infisical_env.py):  Infisical's edge
# refuses Python-urllib clients, and the loader verifies its tokens at start.
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*

RUN useradd --uid 10001 --create-home relay && mkdir /data && chown relay:relay /data
WORKDIR /app
COPY scripts/wake-mail-relay/relay.py /app/relay.py
COPY scripts/wake-mail-relay/infisical_env.py /app/infisical_env.py
COPY scripts/wake-mail-relay/test_smtp.py /app/test_smtp.py

USER relay
EXPOSE 8080
VOLUME /data
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import json,os,sys,urllib.request; d=json.load(urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT','8080'), timeout=4)); valid=isinstance(d,dict) and isinstance(d.get('ok'),bool); sys.exit(0 if valid and d['ok'] else (1 if valid else 'health response must contain a boolean ok field'))"
ENTRYPOINT ["python", "/app/infisical_env.py"]
