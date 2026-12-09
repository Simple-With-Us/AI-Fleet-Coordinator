FROM python:3.15-slim
RUN useradd --uid 10001 --create-home relay && mkdir /data && chown relay:relay /data
WORKDIR /app
COPY scripts/echo-mail-relay/relay.py /app/relay.py
COPY scripts/echo-mail-relay/infisical_env.py /app/infisical_env.py
COPY scripts/echo-mail-relay/test_smtp.py /app/test_smtp.py

USER relay
EXPOSE 8080
VOLUME /data
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import json,os,sys,urllib.request; d=json.load(urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT','8080'), timeout=4)); sys.exit(0 if d.get('ok') else 1)"
ENTRYPOINT ["python", "/app/infisical_env.py"]
