"""A news server with SSL and generated uploads, some of them damaged on purpose. Test data only."""
import random
import socket
import ssl
import subprocess
import threading
import zlib
from pathlib import Path
from xml.sax.saxutils import escape

import sabctools

PART = 100_000


def certificate(folder: Path, name="localhost") -> Path:
    run = lambda *a: subprocess.run(a, cwd=folder, check=True, capture_output=True)
    run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.crt", "-subj", "/CN=Test CA", "-days", "2",
        "-addext", "keyUsage=critical,keyCertSign", "-addext", "basicConstraints=critical,CA:TRUE")
    run("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", "n.key", "-out", "n.csr", "-subj", "/CN=" + name)
    (folder / "ext").write_text(f"subjectAltName=DNS:{name}\nauthorityKeyIdentifier=keyid\n")
    run("openssl", "x509", "-req", "-in", "n.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial", "-out", "n.crt", "-days", "2", "-extfile", "ext")
    return folder / "ca.crt"


class News:
    def __init__(self, folder: Path, port: int, login=("reader", "secret"), secure=True, most=50):
        self.articles: dict[str, bytes] = {}
        self.login, self.most, self.now, self.asked = login, most, 0, []
        self.delay = self.search = 0.0         # for a part that is there, and for one that isn't
        self.trap = ""         # the server hangs up when it is asked for this one
        self.linger, self.refused, self.opened = 0.0, 0, 0      # how long a closed connection still counts
        self.ctx = None
        if secure:
            self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.ctx.load_cert_chain(folder / "n.crt", folder / "n.key")
        self.s = socket.create_server(("127.0.0.1", port), backlog=100)
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            c, _ = self.s.accept()
            threading.Thread(target=self.talk, args=(c,), daemon=True).start()

    def talk(self, c):
        said = welcome = False
        try:
            c = self.ctx.wrap_socket(c, server_side=True) if self.ctx else c
            self.now += 1
            self.opened += 1
            if self.now > self.most:
                self.refused += 1
                return c.sendall(b"502 Maximum connections reached\r\n")
            welcome = True
            c.sendall(b"200 Welcome\r\n")
            user, ok = "", False
            for line in c.makefile("rb"):
                word, _, rest = line.decode().strip().partition(" ")
                if word == "QUIT":
                    said = True
                    return
                if word == "AUTHINFO":
                    if rest.startswith("USER "):
                        user = rest[5:]
                        c.sendall(b"381 Password\r\n")
                    else:
                        ok = (user, rest[5:]) == self.login
                        c.sendall(b"281 OK\r\n" if ok else b"481 Wrong\r\n")
                elif not ok:
                    c.sendall(b"480 Log in\r\n")
                else:
                    mid = rest.strip("<>")
                    self.asked.append((word, mid))
                    if mid == self.trap:
                        return
                    body = self.articles.get(mid)
                    if body is None:
                        threading.Event().wait(self.search)
                        c.sendall(b"430 No such article\r\n")
                    elif word == "STAT":
                        c.sendall(f"223 0 <{mid}>\r\n".encode())
                    else:
                        threading.Event().wait(self.delay)
                        c.sendall(b"222 0 <" + mid.encode() + b">\r\n" + body + b".\r\n")
        except (OSError, UnicodeDecodeError):
            pass
        finally:
            c.close()
            if welcome and not said:
                threading.Event().wait(self.linger)
            self.now -= 1


def post(servers: list[News], files: list[Path], *, missing=(), damaged=(), subjects=True, password="", names=None) -> bytes:
    """Uploads files and returns the NZB. missing and damaged: (file name, part number from 1)."""
    out = ['<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE nzb PUBLIC "-//newzBin//DTD NZB 1.1//EN" "http://www.newzbin.com/DTD/nzb/nzb-1.1.dtd">\n<nzb xmlns="http://www.newzbin.com/DTD/2003/nzb"><head>',
           f'<meta type="password">{escape(password)}</meta>' if password else "", "</head>"]
    for n, f in enumerate(files):
        data = f.read_bytes()
        name = (names or {}).get(f.name, f.name)
        total = max(1, -(-len(data) // PART))
        subject = f'[{n + 1}/{len(files)}] - "{name}" yEnc (1/{total})' if subjects else f"{random.randbytes(12).hex()} yEnc"
        out.append(f'<file poster="test" date="1" subject="{escape(subject, {chr(34): "&quot;"})}"><groups><group>alt.test</group></groups><segments>')
        for i in range(total):
            piece = data[i * PART:(i + 1) * PART]
            mid = f"{random.randbytes(10).hex()}@test"
            encoded, crc = sabctools.yenc_encode(piece)
            assert crc == zlib.crc32(piece)
            if (f.name, i + 1) in damaged:
                encoded = encoded[:5000] + bytes([encoded[5000] ^ 1 or 65]) + encoded[5001:]
            body = (f"=ybegin part={i + 1} total={total} line=128 size={len(data)} name={name}\r\n=ypart begin={i * PART + 1} end={i * PART + len(piece)}\r\n".encode()
                    + encoded + f"\r\n=yend size={len(piece)} part={i + 1} pcrc32={crc:08x}\r\n".encode())
            out.append(f'<segment bytes="{len(body)}" number="{i + 1}">{mid}</segment>')
            if (f.name, i + 1) not in missing:
                servers[0].articles[mid] = body
            for spare in servers[1:]:
                spare.articles[mid] = body
        out.append("</segments></file>")
    return ("".join(out) + "</nzb>").encode()
