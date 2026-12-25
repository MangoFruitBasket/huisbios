FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server server
COPY web web
# a named volume copies this ownership, so no chown is needed on the server
RUN mkdir /config && chown 99:100 /config && chmod 700 /config
USER 99:100
VOLUME /config
EXPOSE 8700 8701
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s CMD ["python", "-c", "import os,urllib.request as u; [u.urlopen(f'http://127.0.0.1:{os.environ.get(k, d)}/healthz', timeout=4) for k, d in (('OWNER_PORT', 8700), ('FRIENDS_PORT', 8701))]"]
CMD ["python", "-m", "server"]
