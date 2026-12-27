FROM python:3.13-slim AS dns
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev
COPY server/torrent/dns.c /
RUN gcc -shared -fPIC -O2 -Wall -Wextra -Werror -o /huisbios-dns.so /dns.c -ldl -lresolv

FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# unrar is not free software in Debian's sense, so it is in a separate part of their archive
RUN sed -i "s/^Components: main$/Components: main non-free/" /etc/apt/sources.list.d/debian.sources && apt-get update && apt-get install -y --no-install-recommends iproute2 iptables nftables wireguard-tools 7zip unrar && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --from=dns /huisbios-dns.so /usr/local/lib/
COPY server server
COPY web web
RUN mkdir /config /downloads && chown 99:100 /config /downloads && chmod 700 /config && chmod 775 /downloads
# Without the torrent lines in the compose file everything runs as this user.
# With them, only server/torrent/boot.py keeps rights; the rest still runs as 99 and 101.
USER 99:100
VOLUME /config
EXPOSE 8700 8701
ARG VERSION=unknown
ENV HUISBIOS_VERSION=$VERSION
ARG COMMIT=unknown
ENV HUISBIOS_COMMIT=$COMMIT
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s CMD ["python", "-c", "import os,urllib.request as u; [u.urlopen(f'http://127.0.0.1:{os.environ.get(k, d)}/healthz', timeout=4) for k, d in (('OWNER_PORT', 8700), ('FRIENDS_PORT', 8701))]"]
CMD ["python", "-m", "server.torrent.boot"]
