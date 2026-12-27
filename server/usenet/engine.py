"""Downloads, checks, repairs and unpacks.

Every connection is a thread that sends a few requests ahead and writes the decoded
parts straight to their place in the file. Finished jobs are checked with par2, which
asks for repair files only when something is actually damaged.
"""
from __future__ import annotations

import errno
import hashlib
import json
import random
import os
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
import uuid
import zlib
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import sabctools

from .. import disk
from ..diary import note, process, speed, stacks
from . import nzb as nzbfile
from .nzb import safe_name

STUCK = 1800            # seconds in which unpacking does nothing at all
INCOMING = ".huisbios-incoming"
PLACES = {"film": "Movie Downloads", "series": "TV Downloads", "manual": "Manual downloads"}
AHEAD, AHEAD_STAT = 4, 60           # requests under way per connection
SAMPLE = 300                        # parts asked for before downloading; all of them only when one of these is gone
DISGUISED = .15                     # what repair files can make up for at most, when names don't show which those are (NZBGet uses this too)
TROUBLE = 5                         # so many parts gone, and a sample has to show how bad it is
KEEP = 30                           # seconds between saving what was checked, so a hard stop costs little
IDLE = 30                           # seconds before an unused connection is closed
PAR2_MAGIC, RAR_MAGIC = b"PAR2\0PKT", b"Rar!\x1a\x07"
SEVEN, ZIP = b"7z\xbc\xaf\x27\x1c", b"PK\x03\x04"
LEFTOVER = re.compile(r"\.(par2|nzb|sfv|srr|srs)$", re.I)
RAR_PART = re.compile(r"^(.*?)\.(?:part(\d+)\.rar|rar|[r-z]\d\d)$", re.I)
SPLIT = re.compile(r"^(.*)\.(\d{3})$")
KNOWN = re.compile(r"\.(rar|[r-z]\d\d|\d{3}|7z|zip|mkv|mp4|avi|ts|iso|mp3|flac|epub|pdf|nfo|srt|sfv|jpg|png|txt|exe|img|bin)$", re.I)
RANDOM = re.compile(r"^(?:[0-9a-f]{16,}|[A-Za-z0-9]{18,}|[A-Za-z0-9_-]{24,})$")


class Trouble(Exception):
    """Ends a job, in words for the owner."""


FULL = re.compile(r"connections?\b.*(limit|reached|exceeded|maximum|in use)|(too many|max(imum)?|limit)\b.*connections?", re.I)
TRIES = 4               # times a connection may break on the same part
DRAIN = 5               # seconds to wait for answers nobody needs any more, before giving up the connection
CROWDED = 60            # seconds a provider may say that all connections are taken, before it is called a problem


class NoLongerNeeded(Exception):
    """What this connection was still waiting for has been given up."""


class LoginRefused(Exception):
    pass


@dataclass(eq=False)
class Segment:
    file: "Work"
    index: int
    mid: str
    size: int
    level: int = 0                  # which server is next
    tries: int = 0


@dataclass(eq=False)
class Work:
    """One file of a job."""
    job: "Job"
    number: int
    source: nzbfile.File
    state: bytearray = field(default_factory=bytearray)     # per segment: 0 to do, 1 good, 2 missing, 3 damaged
    wanted: bool = False
    writer: sabctools.FileWriter | None = None
    real_name: str = ""
    left: int = 0
    finished: bool = False
    sums: dict[int, tuple[int, int, int]] = field(default_factory=dict)       # per part: where it begins, its length and its checksum
    start: bytes | None = None                                               # MD5 of the first 16 KB, by which par2 knows a file
    seen: dict[str, bytearray] = field(default_factory=dict)                 # per par2 set, for each block read from the disk: 1 right, 2 wrong

    @property
    def path(self) -> Path:
        return self.job.data / f"{self.number:05}.part"


def written(folder: Path) -> int:
    """What is really on the disk, so space that was only reserved doesn't count."""
    total = 0
    for p in folder.rglob("*"):
        try:
            total += p.lstat().st_blocks * 512
        except OSError:
            pass            # moved or removed in the meantime
    return total


def effort(pid: int) -> int:
    """Processor time a program has used. Checking a large file writes nothing, but does work."""
    try:
        parts = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return int(parts[11]) + int(parts[12])
    except (OSError, IndexError, ValueError):
        return 0


class Job:
    def __init__(self, root: Path, id: str, name: str, place: str, source: nzbfile.Nzb, password: str = ""):
        self.id, self.name, self.place, self.password = id, name, place, password or source.password
        self.folder = root / id
        self.data = self.folder / "data"
        self.state, self.message, self.held, self.force = "queued", "", False, False
        self.added, self.ended, self.result = time.time(), 0.0, ""
        self.verdict: dict | None = None
        self.files = [Work(self, n, f, bytearray(len(f.segments))) for n, f in enumerate(source.files)]
        self.pending: dict[int, deque[Segment]] = {}
        self.began, self.had = time.monotonic(), 0
        self.stage = 0                # percentage of the present step, after downloading
        self.changed = True
        self.stat: "Check | None" = None
        self.probe: "Check | None" = None        # the sample during a download in which parts turn out to be gone
        self.probed = False
        self.answers: dict[int, int] = {}       # what the servers said about parts they didn't give
        self.bad = 0                  # missing and damaged parts, since the last look at whether it is still worth it
        # the index tells par2 what to expect; the repair files wait until they are needed
        index = [w for w in self.files if w.source.blocks == 0] or sorted((w for w in self.files if w.source.par2), key=lambda w: w.source.size)[:1]
        for w in self.files:
            w.wanted = not w.source.par2 or w in index
        self.par2_first = index

    @property
    def size(self) -> int:
        return sum(w.source.size for w in self.files if w.wanted)

    @property
    def done(self) -> int:
        return sum(w.source.size if w.finished else sum(s for (_, s), st in zip(w.source.segments, w.state) if st) for w in self.files if w.wanted)

    def want(self, w: Work) -> None:
        w.wanted = True
        todo = [Segment(w, i, mid, size) for i, (mid, size) in enumerate(w.source.segments) if not w.state[i]]
        w.left = len(todo)
        w.finished = not todo
        self.pending.setdefault(0, deque()).extend(todo)

    def fill(self) -> None:
        self.pending = {}
        for w in sorted((w for w in self.files if w.wanted), key=lambda w: w not in self.par2_first):
            self.want(w)

    def save(self) -> None:
        body = {"name": self.name, "place": self.place, "password": self.password, "state": self.state, "message": self.message, "held": self.held,
                "force": self.force, "added": self.added, "ended": self.ended, "result": self.result, "verdict": self.verdict,
                "files": [{"state": w.state.hex(), "wanted": w.wanted, "name": w.real_name} for w in self.files]}
        temp = self.folder / "job.new"
        temp.write_text(json.dumps(body))
        temp.replace(self.folder / "job.json")
        self.changed = False

    @classmethod
    def load(cls, root: Path, id: str) -> "Job":
        body = json.loads((root / id / "job.json").read_text())
        job = cls(root, id, body["name"], body["place"], nzbfile.parse((root / id / "file.nzb").read_bytes()), body["password"])
        for k in ("state", "message", "held", "force", "added", "ended", "result", "verdict"):
            setattr(job, k, body[k])
        for w, f in zip(job.files, body["files"], strict=True):
            w.state, w.wanted, w.real_name = bytearray.fromhex(f["state"]), f["wanted"], f["name"]
        if job.state not in ("done", "failed"):
            job.state = "queued"
            job.fill()
        job.recall_sums()
        return job

    def keep_sums(self, clean: bool = False) -> None:
        """What was checked. After a crash of Huisbios it still counts, because the system finishes writing the files.
        After a power cut it doesn't, unless everything was stopped normally before that."""
        rows = [[w.start.hex() if w.start else "", [[i, *x] for i, x in list(w.sums.items())], {k: v.hex() for k, v in list(w.seen.items())}] for w in self.files]
        temp = self.folder / "sums.new"
        temp.write_text(json.dumps({"boot": boot(), "clean": clean, "files": rows}))
        temp.replace(self.folder / "sums.json")

    def recall_sums(self) -> None:
        path = self.folder / "sums.json"
        try:
            body = json.loads(path.read_text())
            if isinstance(body, list):              # from before, when it was only written on a normal stop
                body = {"clean": True, "files": [[*row, {}] for row in body]}
            if not body["clean"] and (not boot() or body["boot"] != boot()):
                raise ValueError("written before a power cut")
            for w, (start, sums, seen) in zip(self.files, body["files"], strict=True):
                w.start, w.sums = bytes.fromhex(start) or None, {i: (a, b, c) for i, a, b, c in sums if w.state[i] == 1}
                w.seen = {k: bytearray.fromhex(v) for k, v in seen.items()}
            if body["clean"]:
                self.keep_sums()                    # from now on it depends on this start of the computer
        except (OSError, ValueError, TypeError, IndexError, KeyError, AttributeError):
            path.unlink(missing_ok=True)
            for w in self.files:
                w.start, w.sums, w.seen = None, {}, {}


def boot() -> str:
    """Differs after every start of the computer, but not of the container."""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def chance(files: list[nzbfile.File], lost: int, repair_lost: int = 0) -> tuple[str, int]:
    """Can this still become whole, with this much lost? And how much repair data is there?"""
    # the index file of a par2 set holds no repair data
    repair = sum(f.size for f in files if f.par2 and f.blocks != 0) - repair_lost
    # with disguised names the repair files can't be told apart until they are downloaded
    hidden = not any(f.par2 for f in files) and sum(bool(KNOWN.search(f.name)) for f in files) * 2 < len(files)
    if hidden:
        return "complete" if not lost else "broken" if lost > DISGUISED * sum(f.size for f in files) else "unclear", repair
    return "complete" if not lost else "repairable" if repair * .95 >= lost else "broken", repair


class Check:
    """Asks the servers for the parts of an NZB, without downloading any. A sample says enough while nothing is missing."""

    def __init__(self, files: list[nzbfile.File], sample: int = 0):
        self.files = files
        parts = [Segment(f, i, mid, size) for f in files for i, (mid, size) in enumerate(f.segments)]
        self.ahead = AHEAD if sample else AHEAD_STAT           # a sample is about answers coming in soon, not about many
        self.every, self.sample = len(parts), 0 < sample < len(parts)
        if self.sample:
            parts = [parts[i * len(parts) // sample] for i in range(sample)]
        random.shuffle(parts)           # so the first answers already say something about the whole
        self.pending = {0: deque(parts)}
        self.total = self.left = len(self.pending[0])
        self.gone = 0
        self.lost = self.repair_lost = 0
        self.ready = threading.Event()

    def verdict(self) -> dict:
        data = sum(f.size for f in self.files if not f.par2)
        state, repair = chance(self.files, self.lost, self.repair_lost)
        return {"state": state, "parts": self.every, "missing": self.gone, "size": data, "lost": self.lost, "repair": max(repair, 0)}


    def hopeless(self, files: list[nzbfile.File]) -> bool:
        """Is so much of the sample gone that the whole can't be repaired? Judges as soon as the answers are clear enough."""
        n = self.total - self.left
        if n < 30 and self.left:
            return False
        data, repair = sum(f.size for f in files if not f.par2) or 1, sum(f.size for f in files if f.par2 and f.blocks != 0)
        hidden = not any(f.par2 for f in files) and sum(bool(KNOWN.search(f.name)) for f in files) * 2 < len(files)
        part = self.gone / n
        # 2.6 times the usual spread: wrong in fewer than one in a hundred
        return part - 2.6 * (part * (1 - part) / n) ** .5 > (DISGUISED if hidden else repair / data)


class Server:
    def __init__(self, c: dict, level: int):
        self.host, self.port, self.username, self.password, self.connections = c["host"], c["port"], c["username"], c["password"], c["connections"]
        self.level, self.problem, self.retry_at = level, "", 0.0
        self.open = 0
        self.full_since = self.full_until = 0.0         # the provider says there are too many connections

    @staticmethod
    def goodbye(sock: ssl.SSLSocket) -> None:
        """Said properly, so the provider stops counting this one right away."""
        try:
            sock.settimeout(2)
            sock.sendall(b"QUIT\r\n")
        except (OSError, ValueError):
            pass
        sock.close()

    def connect(self) -> ssl.SSLSocket:
        """SSL with a checked certificate, or nothing. There is no unencrypted way in."""
        raw = socket.create_connection((self.host, self.port), 15)
        try:
            s = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise
        try:
            s.settimeout(40)
            code, text = self.line(s)
            if code not in (200, 201):
                raise ConnectionError(text)
            if self.username:
                code, text = self.line(s, "AUTHINFO USER " + self.username)
                if code == 381:
                    code, text = self.line(s, "AUTHINFO PASS " + self.password)
                if FULL.search(text):
                    raise ConnectionError(text)
                if code in (481, 482, 452) or code == 502 and "connect" not in text.lower():
                    raise LoginRefused(text)
                if code != 281:
                    raise ConnectionError(text)
            return s
        except BaseException:
            s.close()
            raise

    @staticmethod
    def line(s, command: str | None = None) -> tuple[int, str]:
        if command is not None:
            if "\r" in command or "\n" in command:
                raise LoginRefused("The login contains a line break.")
            s.sendall(command.encode() + b"\r\n")
        data = b""
        while not data.endswith(b"\r\n"):
            part = s.recv(1)
            if not part or len(data) > 2000:
                raise ConnectionError("The server closed the connection.")
            data += part
        text = data.decode("utf-8", "replace").strip()
        return int(text[:3]) if text[:3].isdigit() else 0, text[:200]

    @staticmethod
    def explain(e: Exception) -> str:
        if isinstance(e, LoginRefused):
            return "The news server rejected the username or password."
        if isinstance(e, ssl.SSLCertVerificationError):
            return "The news server's certificate is not valid for this address, so the connection isn't safe."
        if isinstance(e, ssl.SSLError):
            return "This port doesn't offer SSL. Usenet providers normally use port 563 for it."
        if isinstance(e, socket.gaierror):
            return "The address of the news server can't be found."
        if isinstance(e, TimeoutError):
            return "The news server doesn't answer."
        return f"The connection to the news server failed: {str(e)[:150]}"


class Engine:
    def __init__(self, root: Path, series: Path | None = None, manual: Path | None = None, films: Path | None = None):
        self.root, self.store = root, root / ".huisbios"
        self.homes = {k: p for k, p in (("series", series), ("manual", manual), ("film", films)) if p}      # where these are kept, when that is another disk
        self.store.mkdir(mode=0o770, exist_ok=True)
        for name in PLACES.values():
            (root / name).mkdir(mode=0o775, exist_ok=True)
        self.lock = threading.RLock()
        self.work = threading.Condition(self.lock)
        self.jobs: list[Job] = []
        self.checks: list[Check] = []
        self.servers: list[Server] = []
        self.configured = self.paused = self.stopping = False
        self.limit, self.precheck, self.problem = 0, False, ""
        self.speed, self.counted, self.budget = 0.0, 0, 0.0
        self.busy: Job | None = None           # in repair or unpacking; one at a time
        self.child: subprocess.Popen | None = None
        self.repairer: sabctools.Par2Repairer | None = None
        self.looked: tuple | None = None
        self.mark, self.since = None, 0.0
        order = []
        try:
            order = json.loads((self.store / "order.json").read_text())
        except (OSError, ValueError):
            pass
        found = [p.name for p in self.store.iterdir() if (p / "job.json").exists()]
        for id in sorted(found, key=lambda i: order.index(i) if i in order else 1e9):
            try:
                self.jobs.append(Job.load(self.store, id))
            except (OSError, ValueError, KeyError, nzbfile.BadNzb) as e:
                print(f"Can't reopen NZB job {id}: {e}", flush=True)
        for home in (p / INCOMING for p in self.homes.values()):
            if home.is_dir() and not home.is_symlink():         # left by a crash
                for p in home.iterdir():
                    if p.name not in {j.id for j in self.jobs}:
                        shutil.rmtree(p, ignore_errors=True)
        for target in (self.ticker, self.manager):
            threading.Thread(target=target, daemon=True).start()

    # settings
    def set_servers(self, rows: list[dict]) -> None:
        with self.work:
            self.servers = [Server(c, n) for n, c in enumerate(rows)]
            self.configured, self.problem = True, ""
            for job in self.jobs:
                if job.state in ("queued", "checking", "downloading"):
                    self.reset(job)
            for s in self.servers:
                for _ in range(s.connections):
                    threading.Thread(target=self.connection, args=(s,), daemon=True).start()
            self.work.notify_all()

    def reset(self, job: Job) -> None:
        self.checks = [c for c in self.checks if c is not job.stat and c is not job.probe]
        job.probe, job.probed = None, False
        job.state, job.stat = "queued", None
        job.fill()

    # orders
    def add(self, data: bytes, name: str, place: str, password: str = "") -> str:
        source = nzbfile.parse(data)
        found = re.search(r"\{\{(.+?)\}\}", name)
        name = safe_name(re.sub(r"\{\{.+?\}\}|\.nzb$", "", name, flags=re.I) or source.title or source.files[0].name)
        job = Job(self.store, uuid.uuid4().hex[:12], name, place, source, password or (found[1] if found else ""))
        job.data.mkdir(parents=True, mode=0o770)
        (job.folder / "file.nzb").write_bytes(data)
        job.fill()
        job.save()
        with self.work:
            self.jobs.append(job)
            self.save_order()
            self.work.notify_all()
        note("added", job=job.id, name=job.name, place=place, size=f"{job.size // 1048576}MB", files=len(job.files), repair_files=sum(w.source.par2 for w in job.files), parts=sum(len(w.state) for w in job.files))
        return job.id

    def save_order(self) -> None:
        (self.store / "order.json").write_text(json.dumps([j.id for j in self.jobs]))

    def find(self, id: str) -> Job:
        job = next((j for j in self.jobs if j.id == id), None)
        if not job:
            raise KeyError(id)
        return job

    def act(self, id: str, action: str) -> None:
        with self.work:
            job = self.find(id)
            if action == "pause":
                job.held = True
            elif action == "resume":
                job.held = False
            elif action == "top":
                self.jobs.remove(job)
                self.jobs.insert(0, job)
                self.save_order()
            elif action in ("retry", "force") and job.state == "failed":
                job.force = job.force or action == "force"
                for w in job.files:
                    for i, st in enumerate(w.state):
                        if st != 1:
                            w.state[i] = 0
                    named = job.data / w.real_name if w.real_name else None
                    if named and named.exists() and not all(w.state):
                        named.rename(w.path)            # the new parts go into the same file
                    elif not w.path.exists() and not (named and named.exists()):
                        w.state, w.real_name = bytearray(len(w.state)), ""
                        w.start, w.sums = None, {}
                    w.seen = {}
                job.state, job.message, job.held, job.ended = "queued", "", False, 0.0
                job.probe, job.probed, job.bad = None, False, 0
                job.data.mkdir(parents=True, exist_ok=True)
                job.fill()
            job.changed = True
            self.work.notify_all()

    def remove(self, id: str, files: bool = False) -> None:
        """Takes a job out of the list. Finished files stay where they are, unless files is set."""
        with self.work:
            job = self.find(id)
            self.jobs.remove(job)
            self.save_order()
            job.pending, job.held = {}, True
            self.checks = [c for c in self.checks if c is not job.stat and c is not job.probe]
            if job is self.busy:
                if self.repairer:
                    self.repairer.cancel()
                if self.child:
                    self.child.kill()
        for _ in range(200):
            if job is not self.busy:
                break
            time.sleep(.05)
        for w in job.files:
            if w.writer:
                w.writer.close()
        shutil.rmtree(job.folder, ignore_errors=True)
        self.clear_incoming(job)
        if files and job.result and not job.result.startswith(INCOMING):
            made = self.root / job.result           # a whole path when it's kept on another disk
            homes = [(self.root / PLACES[job.place]).resolve(), *(p.resolve() for k, p in self.homes.items() if k == job.place == "manual")]
            # only its own folder, directly inside the folder for its kind
            if made.name not in ("", ".", "..") and not made.is_symlink() and made.parent.resolve() in homes:
                shutil.rmtree(made, ignore_errors=True)

    def sweep(self) -> list[dict]:
        """Clears what belongs to no job here and wasn't touched for a day. Never what you added yourself and is finished."""
        with self.lock:
            ids, results = {j.id for j in self.jobs}, {(self.root / j.result) for j in self.jobs if j.result}
            found = [p for p in self.store.iterdir() if re.fullmatch(r"[0-9a-f]{8,32}", p.name) and p.name not in ids and self.damaged(p)]
            # not the ordinary folder for films: another downloader may use that for Radarr
            for folder in (self.root / PLACES["series"], *(self.homes[k] / INCOMING for k in ("series", "film") if k in self.homes)):
                if folder.is_dir() and not folder.is_symlink():
                    found += [p for p in folder.iterdir() if p.name not in ids and p not in results]
            found = [p for p in found if not p.is_symlink() and disk.untouched(p)]
        return disk.clear(found)

    def damaged(self, folder: Path) -> bool:
        """Its job really can't be opened. A disk that doesn't answer for a moment is something else."""
        if not folder.is_dir():
            return False
        try:
            Job.load(self.store, folder.name)
        except (FileNotFoundError, ValueError, KeyError, nzbfile.BadNzb):
            return True
        except OSError:
            pass
        return False

    def check(self, data: bytes, wait: float = 170) -> dict:
        c = Check(nzbfile.parse(data).files)
        with self.work:
            if not self.servers:
                raise Trouble("Add your Usenet provider first.")
            self.checks.append(c)
            self.work.notify_all()
        ok = c.ready.wait(wait)
        with self.lock:
            if c in self.checks:
                self.checks.remove(c)
        if not ok:
            raise Trouble(self.problem or "The news server took too long to answer.")
        return c.verdict()

    # what the connections do
    def next(self, level: int, stat: bool | None) -> tuple[Segment, Check | None] | None:
        """The next request for this server. stat keeps one kind of request on a connection at a time."""
        if stat is not False:
            for c in self.checks:
                if c.pending.get(level):
                    return c.pending[level].popleft(), c
        if stat is False and any(c.pending.get(level) for c in self.checks):
            return None             # finish what is under way, because a check goes first
        if stat is not True and not self.paused and not self.problem:
            for job in self.jobs:
                if job.held or job.state not in ("downloading", "repairing"):
                    continue
                if job.pending.get(level):
                    return job.pending[level].popleft(), None
        return None

    def connection(self, server: Server) -> None:
        sock, last = None, 0.0
        while not self.stopping and server in self.servers:
            with self.work:
                if time.monotonic() < server.retry_at or not sock and time.monotonic() < server.full_until:
                    first = None
                else:
                    first = self.next(server.level, None)
                if not first:
                    self.work.wait(1)
            if not first:
                if sock and time.monotonic() - last > IDLE:
                    server.goodbye(sock)
                    sock = None
                    server.open -= 1
                continue
            try:
                if not sock:
                    try:
                        sock = server.connect()
                    except BaseException:
                        with self.work:         # give back what this connection was about to ask
                            (first[1] or first[0].file.job).pending.setdefault(first[0].level, deque()).appendleft(first[0])
                            self.work.notify_all()
                        raise
                    server.open += 1
                    server.problem, server.full_since = "", 0.0
                self.converse(server, sock, first)
                last = time.monotonic()
            except NoLongerNeeded:
                note.seldom("drop", 5, "connection dropped: old answers took too long", open=server.open)
                sock.close()
                sock = None
                server.open -= 1
                if server.open:             # the provider goes on counting this one for a moment, and the others can do the work
                    server.full_until = time.monotonic() + 4
            except (OSError, LoginRefused, ValueError) as e:
                note.seldom(f"connection {type(e).__name__} {str(e)[:40]}", 10, "connection trouble", server=server.level, error=repr(e)[:300], open=server.open, was_open=bool(sock), allowed=server.connections)
                if broke := bool(sock):
                    sock.close()
                    sock = None
                    server.open -= 1
                if server in self.servers:
                    with self.work:
                        # one connection too many is normal; trouble is when none are left
                        now = time.monotonic()
                        if full := bool(FULL.search(str(e))):        # often still counting ones that were just closed
                            server.full_since = server.full_since or now
                            server.full_until = now + 4
                        if not server.open and full:
                            if now - server.full_since > CROWDED:
                                server.problem = "Your provider says all connections are in use. Is another program using the same account? Otherwise choose fewer connections."
                        elif not server.open:
                            server.problem = server.explain(e)
                            server.retry_at = time.monotonic() + (120 if isinstance(e, LoginRefused) else 2 if broke else 10)       # it did let us in, so there is less to wait for
                            if server.level:
                                self.skip(server.level)
                time.sleep(3)
        if sock:
            server.goodbye(sock)

    def skip(self, level: int) -> None:
        """A spare server that can't be reached must not hold everything up."""
        for owner in [*self.checks, *self.jobs]:
            for seg in list(owner.pending.pop(level, ())):
                self.miss(seg, owner if isinstance(owner, Check) else None, damaged=False)

    def converse(self, server: Server, sock: ssl.SSLSocket, first: tuple[Segment, Check | None]) -> None:
        decoder = sabctools.Decoder(512 * 1024)
        under_way: dict[int, tuple[Segment, Check | None]] = {}
        stat = first[1] is not None
        ahead = first[1].ahead if stat else AHEAD
        item, leaving = first, 0.0
        sock.settimeout(40)
        try:
            while item or under_way:
                commands = []
                while item:
                    seg, c = item
                    under_way[id(seg)] = item
                    if c:
                        decoder.expect(seg)
                        commands.append(f"STAT <{seg.mid}>\r\n")
                    else:
                        decoder.expect(seg, self.writer(seg.file), max_end=int(seg.file.source.size * 1.2) + 1_000_000)
                        commands.append(f"BODY <{seg.mid}>\r\n")
                    item = None
                    if len(under_way) < ahead and server in self.servers and not self.stopping:
                        with self.work:
                            item = self.next(server.level, stat)
                if commands:
                    sock.sendall("".join(commands).encode())
                with memoryview(decoder) as room:
                    try:
                        n = sock.recv_into(room)
                    except TimeoutError:
                        if leaving:
                            raise NoLongerNeeded from None
                        raise
                if not n:
                    raise ConnectionError("The news server closed the connection.")
                decoder.process(n)
                self.count(n)
                for r in decoder:
                    seg, c = under_way.pop(id(r.context))
                    try:
                        self.answer(seg, c, r)
                    except ConnectionError:
                        under_way[id(seg)] = (seg, c)
                        raise
                    if not item and len(under_way) < ahead // 2 + 1 and server in self.servers and not self.stopping:
                        with self.work:
                            item = self.next(server.level, stat)
                # Nobody needs these answers any more. The connection is worth keeping: providers go on counting
                # a closed one for a while. So the next download asks behind them, unless they take too long.
                if under_way and not item and all(self.useless(seg, c) for seg, c in under_way.values()):
                    leaving = leaving or time.monotonic() + DRAIN
                    if (wait := leaving - time.monotonic()) <= 0:
                        raise NoLongerNeeded
                    sock.settimeout(wait)
                    if len(under_way) <= AHEAD and server in self.servers and not self.stopping:
                        with self.work:
                            item = self.next(server.level, stat)
                if leaving and item:
                    leaving = 0.0
                    sock.settimeout(40)
        except OSError as e:
            # Answers come in order, so the first one is what the server got stuck on. One bad part may not hold up everything
            seg, c = next(iter(under_way.values()), (None, None))
            if seg and not FULL.search(str(e)):
                seg.tries += 1
                if seg.tries >= TRIES and not self.stopping and server in self.servers:
                    del under_way[id(seg)]
                    note("part given up: the server never answers", job=seg.file.job.id if not c else "check", tries=seg.tries)
                    with self.work:
                        seg.tries = 0
                        self.miss(seg, c, damaged=False)
            raise
        finally:
            # whatever wasn't answered goes back to the front
            with self.work:
                for seg, c in under_way.values():
                    if self.useless(seg, c):
                        continue
                    owner = c or seg.file.job
                    owner.pending.setdefault(seg.level, deque()).appendleft(seg)
                if under_way:
                    self.work.notify_all()

    def useless(self, seg: Segment, c: Check | None) -> bool:
        return c not in self.checks if c else seg.file.job not in self.jobs or seg.file.job.state == "failed"

    def writer(self, w: Work) -> sabctools.FileWriter:
        with self.lock:
            if not w.writer or w.writer.closed:
                w.writer = sabctools.FileWriter(w.path)
            return w.writer

    def answer(self, seg: Segment, c: Check | None, r) -> None:
        code = r.status_code
        if code in (400, 480, 481, 482, 502, 503):
            raise ConnectionError(r.message or "The news server refused.")
        with self.work:
            if c:
                if code == 223:
                    c.left -= 1
                    self.checked(c)
                else:
                    self.miss(seg, c, damaged=False)
                return
            w = seg.file
            if w.job not in self.jobs:
                return
            if r.sink_failed:
                full = isinstance(r.sink_error, OSError) and r.sink_error.errno in (errno.ENOSPC, errno.EDQUOT)
                self.problem = "The disk is full." if full else "Files can't be written to the Downloads folder."
                w.job.pending.setdefault(seg.level, deque()).appendleft(seg)
                return
            if code in (220, 222) and r.bytes_decoded:
                if r.file_name and not w.real_name:
                    w.real_name = safe_name(r.file_name, w.source.name)
                if r.crc is not None or r.crc_expected is None:
                    if r.crc is not None and r.part_end - r.part_begin == r.bytes_decoded:
                        w.sums[seg.index] = (r.part_begin, r.bytes_decoded, r.crc)
                    if r.md5of16k:
                        w.start = r.md5of16k
                    self.settle(seg, 1)
                else:
                    self.miss(seg, None, damaged=True)
            else:
                w.job.answers[code] = w.job.answers.get(code, 0) + 1
                self.miss(seg, None, damaged=False)

    def miss(self, seg: Segment, c: Check | None, damaged: bool) -> None:
        now = time.monotonic()
        after = next((s.level for s in self.servers[seg.level + 1:] if not (s.problem and s.retry_at > now)), None)
        if after is not None:
            seg.level = after
            (c or seg.file.job).pending.setdefault(seg.level, deque()).append(seg)
            self.work.notify_all()
        elif c:
            c.left -= 1
            c.gone += 1
            if seg.file.par2:
                c.repair_lost += seg.size if seg.file.blocks != 0 else 0
            else:
                c.lost += seg.size
            self.checked(c)
        else:
            self.settle(seg, 3 if damaged else 2)

    def checked(self, c: Check) -> None:
        if c.left <= 0:
            c.ready.set()
            self.work.notify_all()

    def settle(self, seg: Segment, state: int) -> None:
        w = seg.file
        if w.state[seg.index]:
            return
        w.state[seg.index] = state
        w.job.bad += state > 1
        w.left -= 1
        w.job.changed = True
        if w.left <= 0:
            w.finished = True
            self.work.notify_all()

    def count(self, n: int) -> None:
        with self.lock:
            self.counted += n
            if not self.limit:
                return
            self.budget -= n
            wait = -self.budget / (self.limit * 1024) if self.budget < 0 else 0
        if wait > 0:
            time.sleep(min(wait, 2))

    # every second
    def ticker(self) -> None:
        n, before = 0, time.monotonic()
        while not self.stopping:
            time.sleep(1)
            now = time.monotonic()
            with self.lock:
                self.speed = self.speed * .5 + self.counted / (now - before) * .5 if self.counted or self.speed > 1000 else 0
                self.counted = 0
                self.budget = min(self.budget + self.limit * 1024 * (now - before), self.limit * 1024)
            before = now
            n += 1
            if n % 10 == 0:
                try:
                    self.look_around()
                except Exception as e:
                    note.failed("log", e)
            if n % 5 == 0:
                self.save()
            if n % KEEP == 0:
                self.keep_sums([j for j in self.jobs if j.state == "downloading"])

    def look_around(self) -> None:
        """Every ten seconds, in the log: how fast is it, and does anything stand still?"""
        jobs = [j for j in self.jobs if j.state in ("checking", "downloading", "verifying", "repairing", "unpacking") and not j.held]
        now, used, child = time.monotonic(), process(), self.child
        if jobs:
            if self.looked and now - self.looked[0] < 30:
                t, (cpu, read, wrote) = now - self.looked[0], self.looked[1]
                facts = {"download": speed(self.speed, 1), "connections": "/".join(f"{s.open} of {s.connections}" for s in self.servers), "cpu": f"{100 * (used[0] - cpu) / t:.0f}%", "reads": speed(used[1] - read, t), "writes": speed(used[2] - wrote, t)}
                if child:
                    facts["unpacker"] = effort(child.pid)
                note("now", **facts, jobs="[" + ", ".join(f"{j.id} {j.state} {j.stage if j.state not in ('downloading', 'checking') else 100 * j.done / max(1, j.size):.1f}%" for j in jobs[:4]) + "]")
            mark = [(j.id, j.state, j.stage, j.done) for j in jobs], effort(child.pid) if child else None
            if mark != self.mark:
                self.mark, self.since = mark, now
            elif now - self.since > 40 and not self.paused:
                note.seldom("still", 60, f"stands still for {now - self.since:.0f} seconds", problem=self.problem, where=stacks())
        self.looked = (now, used)

    def save(self) -> None:
        with self.lock:
            for job in self.jobs:
                if job.changed and job.folder.exists():
                    try:
                        job.save()
                    except OSError as e:
                        self.problem = "The disk is full." if e.errno in (errno.ENOSPC, errno.EDQUOT) else "Files can't be written to the Downloads folder."

    def keep_sums(self, jobs: list[Job], clean: bool = False) -> None:
        with self.lock:
            for job in jobs:
                if job in self.jobs and job.folder.exists():
                    try:
                        job.keep_sums(clean)
                    except OSError:
                        pass            # then the files are read after a restart

    def manager(self) -> None:
        """Moves jobs from one step to the next."""
        while not self.stopping:
            ready = None
            with self.work:
                active = next((j for j in self.jobs if not j.held and j.state in ("queued", "checking", "downloading")), None)
                if active and self.configured and self.servers and not self.paused:
                    self.advance(active)
                for j in self.jobs if not self.busy else ():
                    if j.state == "downloading" and not j.held and all(w.finished for w in j.files if w.wanted):
                        ready = self.busy = j
                        if j.probe:             # everything is in already
                            self.checks.remove(j.probe)
                            j.probe = None
                        j.state, j.stage = "verifying", 0
                        break
                if self.problem == "The disk is full." and self.free() > 2 * 1024**3:
                    self.problem = ""
                if not ready:
                    self.work.wait(.5)
            if ready:           # the next job downloads meanwhile
                threading.Thread(target=self.finish, args=(ready,), daemon=True).start()

    def free(self) -> int:
        return shutil.disk_usage(self.root).free

    def advance(self, job: Job) -> None:
        if job.state == "queued":
            if not job.force and self.free() < job.size * 2 and not any(any(w.state) for w in job.files):
                job.message = "Waiting for disk space: downloading and unpacking needs about twice the size."
                return
            job.message = ""
            if self.precheck and not job.force and not job.verdict:
                job.state = "checking"
                job.stat = Check([w.source for w in job.files], SAMPLE)
                self.checks.append(job.stat)
            else:
                job.state = "downloading"
            job.began, job.had = time.monotonic(), job.done
            note("begins", job=job.id, state=job.state, already=f"{job.done // 1048576}MB", free=f"{self.free() // 1024**3}GB")
            self.work.notify_all()
        elif job.state == "checking" and job.stat.ready.is_set():
            self.checks.remove(job.stat)
            if job.stat.sample and job.stat.gone:           # something is missing, so now it matters how much
                job.stat = Check([w.source for w in job.files])
                self.checks.append(job.stat)
                self.work.notify_all()
                return
            job.verdict, job.stat = job.stat.verdict(), None
            job.changed = True
            if job.verdict["state"] == "broken":
                self.fail(job, f"{job.verdict['missing']} of {job.verdict['parts']} parts are gone, which is more than can be repaired. Nothing was downloaded.")
            else:
                job.state = "downloading"
                self.work.notify_all()
        elif job.state == "downloading" and job.probe:
            hopeless = job.probe.hopeless([w.source for w in job.files])
            if hopeless or job.probe.ready.is_set():
                self.checks.remove(job.probe)
                n, gone = job.probe.total - job.probe.left, job.probe.gone
                job.probe = None
                if hopeless:
                    job.verdict, job.pending = (job.verdict or {}) | {"state": "broken"}, {}
                    self.fail(job, f"Of {n} parts tried all over this download, {gone} are gone. That is more than can be repaired, so it was stopped.")
        elif job.state == "downloading" and job.bad and not job.force:
            if not job.probed and sum(s > 1 for w in job.files for s in w.state) >= TROUBLE:
                job.probed, job.probe = True, Check([w.source for w in job.files if not w.source.par2], SAMPLE)
                self.checks.append(job.probe)
                self.work.notify_all()
                return
            # stop when too much is gone
            job.bad = 0
            gone = [size for w in job.files if not w.source.par2 for (_, size), s in zip(w.source.segments, w.state) if s > 1]
            if chance([w.source for w in job.files], sum(gone))[0] == "broken":
                job.verdict = (job.verdict or {}) | {"state": "broken"}
                job.pending = {}
                self.fail(job, f"{len(gone)} part{'s are' if len(gone) > 1 else ' is'} gone or damaged so far, which is more than can be repaired. So the download was stopped.")

    def fail(self, job: Job, why: str) -> None:
        note("failed", job=job.id, during=job.state, seconds=round(time.monotonic() - job.began), why=why, done=f"{job.done // 1048576}MB", bad_parts=sum(s > 1 for w in job.files for s in w.state), answers=job.answers)
        job.state, job.message, job.ended, job.changed = "failed", why, time.time(), True

    # after downloading
    def finish(self, job: Job) -> None:
        start = time.monotonic()
        note("downloaded", job=job.id, seconds=round(start - job.began), average=speed(job.done - job.had, start - job.began), bad_parts=sum(s > 1 for w in job.files for s in w.state))
        try:
            self.name_files(job)
            self.keep_sums([job])
            named = time.monotonic()
            self.repair(job)
            checked = time.monotonic()
            self.unpack(job)
            note("finished", job=job.id, naming=f"{named - start:.1f}s", checking=f"{checked - named:.1f}s", unpacking=f"{time.monotonic() - checked:.1f}s", result=job.result)
        except Trouble as e:
            with self.lock:
                if not self.stopping:       # otherwise it goes on after the restart
                    self.fail(job, str(e))
        except OSError as e:
            with self.lock:
                self.fail(job, "The disk is full." if e.errno in (errno.ENOSPC, errno.EDQUOT) else f"A file could not be handled: {e.strerror}")
        except Exception as e:           # a strange upload must not stop the queue
            print("NZB job:", repr(e), flush=True)
            note.failed("unexpected", e)
            with self.lock:
                self.fail(job, "Something unexpected went wrong. See the container's log.")
        finally:
            self.repairer = self.child = None
            job.changed = True
            if job.state != "done":
                self.clear_incoming(job)
            if job in self.jobs:
                self.save()
            with self.work:
                self.busy = None
                self.work.notify_all()

    @staticmethod
    def name_files(job: Job, only: list[Work] | None = None) -> None:
        """Parts were collected under a number; give the files their real names."""
        for w in only or job.files:
            if w.writer:
                w.writer.flush()
                w.writer.close()
                w.writer = None
            if not w.wanted or not w.path.exists():
                continue
            name = w.real_name or w.source.name
            target = job.data / name
            n = 1
            while target.exists():
                n += 1
                target = job.data / f"{n}_{name}"
            w.path.rename(target)
            w.real_name = target.name

    @staticmethod
    def magic(path: Path) -> bytes:
        try:
            with path.open("rb") as f:
                return f.read(8)
        except OSError:
            return b""

    def repair(self, job: Job) -> None:
        bad = sum(1 for w in job.files if w.wanted and not w.source.par2 for s in w.state if s > 1)
        sets: dict[bytes, tuple] = {}
        for p in sorted((p for p in job.data.iterdir() if p.is_file() and self.magic(p) == PAR2_MAGIC), key=lambda p: p.stat().st_size):
            r = sabctools.Par2Repairer(str(p), basepath=str(job.data) + "/")
            if r.load(volumes=False) == sabctools.Par2Result.SUCCESS and r.recoverable_file_count:
                sets.setdefault(r.setid, (str(p), max(1, r.data_size), {Path(f["target"]).name for f in r.files}))
        if not sets:
            spare = [w for w in job.files if w.source.par2 and not w.wanted]
            if spare:           # the index was damaged; any repair file can take its place
                self.fetch(job, sorted(spare, key=lambda w: w.source.size)[:1])
                return self.repair(job)
            if bad:
                raise Trouble(f"{bad} parts are missing or damaged, and there is no repair data.")
            return
        total, before = sum(size for _, size, _ in sets.values()), 0
        for id, (index, size, _) in sets.items():
            # what belongs to another set doesn't have to be searched for pieces of this one
            elsewhere = {n for other, (_, _, names) in sets.items() if other != id for n in names} - sets[id][2]
            self.repair_set(job, index, elsewhere, (100 * before / total, 100 * size / total))
            before += size

    def repair_set(self, job: Job, index: str, elsewhere: set[str], share: tuple[float, float]) -> None:
        OK = sabctools.Par2Result
        others = [str(p) for p in job.data.iterdir() if p.is_file() and p.name not in elsewhere and self.magic(p) != PAR2_MAGIC]
        job.state, job.stage = "verifying", share[0]
        r = self.repairer = sabctools.Par2Repairer(index, extrafiles=others, basepath=str(job.data) + "/", skip_repaired_verification=True, file_threads=1)
        extra = {"names": set(), "on": False}

        def progress(stage: str, name: str, percent: int) -> None:
            """par2 counts from 0 again for every step and every file. Here it is one bar that only goes up."""
            if name:
                extra["on"] |= stage == "verifying" and Path(name).name in extra["names"]
            elif stage == "verifying":
                if extra["names"]:          # first its own files, then the others in search of what is missing
                    percent = percent / 2 + 50 * extra["on"]
                job.stage = max(job.stage, share[0] + share[1] * percent / 100)
            elif stage in ("repairing", "verifying_repair"):
                job.stage = max(job.stage, percent / 2 + 50 * (stage == "verifying_repair"))
        r.progress_callback = progress
        used: set[str] = set()
        r.file_done_callback = lambda name, found, total: used.add(Path(name).name) if found else None
        self.good(r.load(volumes=False), r)
        r.load_more([str(p) for p in job.data.iterdir() if p.is_file() and str(p) != index and self.magic(p) == PAR2_MAGIC])
        t = time.monotonic()
        text = self.vouch(job, r, share)
        note("quick check", job=job.id, set=Path(index).name, files=r.recoverable_file_count, data=f"{r.data_size // 1048576}MB", block=r.block_size, result=text, seconds=round(time.monotonic() - t, 1), other_files=len(others))
        targets = {Path(f["target"]) for f in r.files}
        if not all(p.exists() for p in targets):
            extra["names"] = {Path(p).name for p in others} - {p.name for p in targets}
        t = time.monotonic()
        result = r.verify()
        note("checked", job=job.id, seconds=round(time.monotonic() - t, 1), result=result.name, without_reading=r.quick_verified_files, missing_blocks=r.missing_block_count, have=r.recovery_block_count, damaged=r.damaged_file_count, missing_files=r.missing_file_count, renamed=r.renamed_file_count)
        while result == OK.REPAIR_NOT_POSSIBLE:
            short = r.recovery_blocks_needed - r.recovery_block_count
            spare = [w for w in job.files if w.source.par2 and not w.wanted]
            if not spare:
                raise Trouble(f"Too much is damaged: {short} more repair blocks are needed than there are.")
            guess = lambda w: w.source.blocks or max(1, int(w.source.size * .95 / (r.block_size + 100)))
            # the smallest one that is enough, otherwise the largest and look again
            enough = [w for w in spare if guess(w) >= short]
            names = self.fetch(job, [min(enough, key=guess) if enough else max(spare, key=guess)])
            if names:
                r.load_more(names)
            job.state = "repairing"
            result = OK.REPAIR_POSSIBLE if r.repair_possible else OK.REPAIR_NOT_POSSIBLE
        if result == OK.REPAIR_POSSIBLE:
            job.state, job.stage = "repairing", 0
            t = time.monotonic()
            result = r.repair()
            if result not in (OK.SUCCESS, OK.CANCELLED):
                note("repair failed, once more with everything read", job=job.id, result=result.name)
                r.set_known_blocks({})          # what was taken for right may not have been
                result = r.verify()
                if result == OK.REPAIR_POSSIBLE:
                    result = r.repair()
            note("repaired", job=job.id, seconds=round(time.monotonic() - t, 1), result=result.name, in_place=len(r.in_place_files))
        self.good(result, r)
        self.repairer = None
        # whole files under a made-up name get their own name back
        for now, own in r.renames.items():
            if Path(now).exists() and not Path(own).exists() and Path(own).parent == job.data:
                Path(now).rename(own)
        mine = {f["target"] for f in r.files}
        if all(Path(p).exists() for p in mine):
            for p in {*r.backup_files, *(p for p in others if Path(p).name in used)} - mine:
                Path(p).unlink(missing_ok=True)

    def vouch(self, job: Job, r: sabctools.Par2Repairer, share: tuple[float, float] = (0, 100)) -> str:
        """Tells par2 what is certainly right and what is certainly gone, so it doesn't have to read the files.

        Every part was checked when it came in. Together those checksums give the one of a longer stretch, and the
        same goes for the blocks that par2 describes. Where both are equal, that stretch is right. Around a missing
        part only the edges are read. NZBGet does it the same way.
        Blocks whose checksums were lost are read from the disk here and not by par2, because this can go on after a restart.
        """
        known, whole, partly, unknown, passed = {}, 0, 0, [], 0
        for f in r.files:
            target = Path(f["target"])
            if target.parent != job.data or not f["blocks"]:
                continue
            before, passed = passed, passed + f["size"]
            w = next((w for w in job.files if w.real_name == target.name), None)
            if not w and f["hash16k"] and target.exists():          # got its own name before, but a stop came before that was saved
                w = next((w for w in job.files if w.start == f["hash16k"] and w.real_name and not (job.data / w.real_name).exists()), None)
                if w:
                    w.real_name = target.name
            if not w and f["hash16k"]:          # a disguised name
                for x in job.files:
                    if not x.start and x.real_name and x.state[:1] == b"\1":
                        x.start = self.first(job.data / x.real_name)
                w = next((w for w in job.files if w.start == f["hash16k"] and w.real_name and (job.data / w.real_name).exists()), None)
            blocks = r.block_checksums(f["name"])
            path = job.data / w.real_name if w and w.real_name else None
            if not w or not blocks or not path or not path.exists():
                unknown.append(f"{f['name'][:60]}: {'not matched with a download' if not w else 'not there'}")
                continue
            size, step = f["size"], r.block_size
            if any(at + length > size for at, length, _ in w.sums.values()) or path.stat().st_size > size:
                unknown.append(f"{f['name'][:60]}: another size")
                continue
            # stretches without a gap
            runs: list[list[tuple[int, int, int]]] = []
            for part in sorted(w.sums.values()):
                if runs and runs[-1][-1][0] + runs[-1][-1][1] == part[0]:
                    runs[-1].append(part)
                else:
                    runs.append([part])
            state: list[bool | None] = [False] * len(blocks)
            right = True
            with path.open("rb") as disk_file:
                for run in runs:
                    begin, end = run[0][0], run[-1][0] + run[-1][1]
                    first, last = -(-begin // step), len(blocks) if end == size else end // step
                    if last <= first:
                        continue
                    a, b = first * step, min(last * step, size)
                    ours = 0
                    for at, length, crc in run:
                        lo, hi = max(at, a), min(at + length, b)
                        if hi <= lo:
                            continue
                        if hi - lo != length:           # only a piece of this part counts, so that is read
                            disk_file.seek(lo)
                            crc = zlib.crc32(disk_file.read(hi - lo))
                        ours = sabctools.crc32_combine(ours, crc, hi - lo)
                    theirs = 0
                    for n in range(first, last):
                        pad = max(0, (n + 1) * step - size)
                        theirs = sabctools.crc32_combine(theirs, sabctools.crc32_zero_unpad(blocks[n], pad) if pad else blocks[n], step - pad)
                    if ours != theirs:
                        right = False
                        break
                    state[first:last] = [True] * (last - first)
            if not right:
                unknown.append(f"{f['name'][:60]}: the checksums differ")
                continue
            if len(w.sums) < w.state.count(1):          # some came in fine, but which blocks those are is no longer known
                def going(n: int) -> None:
                    job.stage = max(job.stage, share[0] + share[1] * (before + n * step) / max(1, r.data_size))
                n = self.read_blocks(job, w, path, r.setid.hex(), blocks, state, size, step, going)
                note("read from the disk", job=job.id, blocks=n, of=len(blocks), wrong=state.count(False))
                if not all(state) and w.state.count(1) == len(w.state):
                    unknown.append(f"{f['name'][:60]}: read, and not right")
                    continue
            if path != target:
                if target.exists():
                    unknown.append(f"{f['name'][:60]}: its name is taken")
                    continue
                path.rename(target)
                w.real_name = target.name
            known[f["name"]] = state
            if all(state):
                whole += 1
            else:
                partly += 1
        if known:
            r.set_known_blocks(known)
            job.changed = True          # the new names have to survive a restart
            self.save()
        return f"{whole} files right, {partly} partly, {len(unknown)} to be read" + (f" ({'; '.join(unknown[:4])})" if unknown else "")

    @staticmethod
    def first(path: Path) -> bytes | None:
        """What par2 knows a file by, whatever its name is."""
        try:
            with path.open("rb") as f:
                return hashlib.md5(f.read(16384), usedforsecurity=False).digest()
        except OSError:
            return None

    def read_blocks(self, job: Job, w: Work, path: Path, set_id: str, blocks: list[int], state: list[bool | None], size: int, step: int, going) -> int:
        """Compares the blocks that nothing is known about with what par2 says. Remembers how far it was. Returns how many were read."""
        seen = w.seen.get(set_id)
        if not seen or len(seen) != len(blocks):
            seen = w.seen[set_id] = bytearray(len(blocks))
        count, saved = 0, time.monotonic()
        with path.open("rb", buffering=disk.CHUNK) as f:
            for n, theirs in enumerate(blocks):
                if state[n]:
                    continue
                if not seen[n]:
                    if self.stopping or job not in self.jobs:
                        raise Trouble("Stopped.")
                    length = min(step, size - n * step)
                    f.seek(n * step)
                    crc, left = 0, length
                    while left and (piece := f.read(min(left, disk.CHUNK))):
                        crc, left = zlib.crc32(piece, crc), left - len(piece)
                    pad = step - length
                    seen[n] = 1 if not left and crc == (sabctools.crc32_zero_unpad(theirs, pad) if pad else theirs) else 2
                    count += 1
                    if time.monotonic() - saved > KEEP:
                        self.keep_sums([job])
                        saved = time.monotonic()
                state[n] = seen[n] == 1
                going(n + 1)
        return count

    @staticmethod
    def good(result, r) -> None:
        if result == sabctools.Par2Result.CANCELLED:
            raise Trouble("Stopped.")
        if result != sabctools.Par2Result.SUCCESS:
            why = (r.last_error or {}).get("message") or result.name.lower().replace("_", " ")
            raise Trouble(f"The files could not be repaired: {why[:200]}")

    def fetch(self, job: Job, works: list[Work]) -> list[str]:
        """Downloads repair files while the job is being worked on."""
        with self.work:
            job.state, job.stage = "repairing", 0
            for w in works:
                job.want(w)
            self.work.notify_all()
            while not all(w.finished for w in works):
                if job not in self.jobs or self.stopping:
                    raise Trouble("Stopped.")
                self.work.wait(.5)
        note("extra repair files", job=job.id, files=len(works), size=f"{sum(w.source.size for w in works) // 1048576}MB")
        self.name_files(job, works)
        return [str(job.data / w.real_name) for w in works if w.real_name and self.magic(job.data / w.real_name) == PAR2_MAGIC]

    def incoming(self, job: Job) -> Path | None:
        """Series, films and manual downloads are unpacked on the disk they'll stay on, so filing them is only a new name and not a second copy."""
        base = self.homes.get(job.place)
        if not base or not base.is_dir():
            return None
        home = base / INCOMING
        try:
            if home.is_symlink() or shutil.disk_usage(base).free < job.size * 1.1 + 1024**3:
                note("not unpacked where it stays: too full", job=job.id, folder=base)
                return None
            shutil.rmtree(home / job.id, ignore_errors=True)
            out = home / job.id / job.name
            out.mkdir(parents=True)
            for p in (home, out.parent, out):
                if p.stat().st_uid == os.getuid():
                    p.chmod(0o775)              # the web app takes the files out
            return out
        except OSError as e:                    # not allowed to write there: then the old way
            note("not unpacked where it stays", job=job.id, folder=base, error=repr(e))
            return None

    def clear_incoming(self, job: Job) -> None:
        base = self.homes.get(job.place)
        if base and not (base / INCOMING).is_symlink():
            shutil.rmtree(base / INCOMING / job.id, ignore_errors=True)

    def unpack(self, job: Job) -> None:
        direct = self.incoming(job)
        note("unpacking", job=job.id, straight_to=direct and self.homes[job.place])
        out = direct or job.folder / "out"
        if not direct:
            shutil.rmtree(out, ignore_errors=True)
            out.mkdir()
        job.state, job.stage = "unpacking", 0
        used = self.extract(job, job.data, out)
        for _ in range(3):              # archives inside archives
            inner = self.extract(job, out, out)
            if not inner:
                break
            for p in inner:
                p.unlink(missing_ok=True)
        loose = [p for p in sorted(job.data.iterdir()) if p.is_file() and p not in used and not LEFTOVER.search(p.name) and self.magic(p) != PAR2_MAGIC]
        total, moved = sum(p.stat().st_size for p in loose) or 1, 0

        def progress(n: int) -> None:
            nonlocal moved
            moved += n
            job.stage = min(99, 100 * moved / total)
            if job not in self.jobs:
                raise Trouble("Stopped.")
        for p in loose:         # the originals stay until everything is done, because a restart begins again with them
            target = self.unused(out / p.name)
            try:
                os.link(p, target)
            except OSError as e:
                if e.errno in (errno.ENOSPC, errno.EDQUOT):
                    raise
                t = time.monotonic()
                disk.copy(p, target, progress)
                note("copied, was not in an archive", job=job.id, speed=speed(target.stat().st_size, time.monotonic() - t))
        self.tidy(job, out)
        if not any(p.is_file() for p in out.rglob("*")):
            raise Trouble("There was nothing useful inside.")
        with self.lock:
            if job not in self.jobs:
                return
            if direct and job.place in ("series", "film"):            # the web app takes it from there
                target, where = out, f"{INCOMING}/{job.id}"
            elif direct:
                target, where = self.unused(self.homes[job.place] / job.name), str(self.homes[job.place])
                out.rename(target)
            else:
                target, where = self.unused(self.root / PLACES[job.place] / job.name), PLACES[job.place]
                out.rename(target)
            target.chmod(0o775)
            job.state, job.message, job.ended, job.result = "done", "", time.time(), f"{where}/{target.name}"
            job.changed = True
        shutil.rmtree(job.data, ignore_errors=True)
        if direct and target != out:
            self.clear_incoming(job)

    @staticmethod
    def unused(path: Path) -> Path:
        n, first = 1, path
        while path.exists():
            n += 1
            path = first.with_name(f"{first.stem} ({n}){first.suffix}" if first.is_file() else f"{first.name} ({n})")
        return path

    def archives(self, folder: Path) -> list[tuple[str, Path, list[Path]]]:
        """Kind, first file, and all files, for each archive in the folder."""
        groups: dict[tuple[str, str], list[tuple[int, Path]]] = {}
        for p in folder.rglob("*"):
            if p.is_symlink() or not p.is_file():
                continue
            head = self.magic(p)
            rar, split = RAR_PART.match(p.name), SPLIT.match(p.name)
            if head.startswith(RAR_MAGIC):
                base = str(p.parent / (rar[1] if rar else p.name))
                order = int(rar[2]) if rar and rar[2] else 0 if not rar or p.suffix.lower() == ".rar" else 1 + ord(p.suffix[1].lower()) * 100 + int(p.suffix[2:])
                groups.setdefault(("rar", base), []).append((order, p))
            elif split:
                groups.setdefault(("split", str(p.parent / split[1])), []).append((int(split[2]), p))
            elif head.startswith(SEVEN) or head.startswith(ZIP) and p.suffix.lower() == ".zip":
                groups.setdefault(("7z", str(p)), []).append((0, p))
        out = []
        for (kind, _), parts in sorted(groups.items()):
            parts.sort()
            if kind == "split":
                head = self.magic(parts[0][1])
                if parts[0][0] > 1 or not head.startswith((SEVEN, ZIP, RAR_MAGIC)):
                    continue
                kind = "rar" if head.startswith(RAR_MAGIC) else "7z"
            out.append((kind, parts[0][1], [p for _, p in parts]))
        return out

    def extract(self, job: Job, source: Path, out: Path) -> set[Path]:
        used: set[Path] = set()
        for kind, first, parts in self.archives(source):
            if first in used:
                continue                    # already unpacked, as a part of another one
            target = out if source != out else first.parent
            # "-p-" makes the tools fail instead of asking for a password
            if kind == "rar":
                command = ["unrar", "x", "-idcdp", "-y", "-o+", "-ol-", "-p" + (job.password or "-"), "--", str(first), str(target) + "/"]
            else:
                command = ["7z", "x", "-y", "-bd", "-snl-", "-p" + job.password, "-o" + str(target), "--", str(first)]
            self.child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
            before, total = written(target), sum(p.stat().st_size for p in parts) or 1
            begin = time.monotonic()
            job.stage, mark, since = 0, None, time.monotonic()
            while True:
                try:
                    text = self.child.communicate(timeout=1)[0]
                    break
                except subprocess.TimeoutExpired:
                    done = written(target)
                    # video hardly gets smaller in an archive, so this is close; the last step is never shown too early
                    job.stage = min(99, 100 * max(0, done - before) / total)
                    now = (done, effort(self.child.pid))
                    if now != mark:
                        mark, since = now, time.monotonic()
                    elif time.monotonic() - since > STUCK:
                        self.child.kill()
                        self.child.communicate()
                        self.child = None
                        raise Trouble(f"Unpacking stood still for {STUCK // 60} minutes, so it was stopped.") from None
            code, self.child = self.child.returncode, None
            note("unpacked", job=job.id, archive=first.name, parts=len(parts), code=code, seconds=round(time.monotonic() - begin, 1), speed=speed(written(target) - before, time.monotonic() - begin), said=text[-300:] if code else "")
            if job not in self.jobs:
                raise Trouble("Stopped.")
            if code not in (0, 1) or code == 1 and kind == "7z":
                low = text.lower()
                if code == 11 or "wrong password" in low or "password is incorrect" in low or "encrypted" in low:
                    raise Trouble("The archive needs a password." if not job.password else "The password of the archive is wrong.")
                if "no space" in low or "disk full" in low or code == 5:
                    raise Trouble("The disk is full.")
                if source == out:
                    continue                # an odd file inside; leave it as it is
                raise Trouble(f"{first.name} could not be unpacked: {text.strip().splitlines()[-1][:200] if text.strip() else f'error {code}'}")
            used |= set(parts)
            if kind == "rar":               # unrar says which files it really used
                used |= {Path(m) for m in re.findall(r"^Extracting from (.+?)\s*$", text, re.M)}
        return used

    @staticmethod
    def tidy(job: Job, out: Path) -> None:
        real = out.resolve()
        for p in sorted(out.rglob("*"), reverse=True):
            # nothing from an archive may point outside its own folder
            if p.is_symlink() or not (p.is_file() or p.is_dir()) or not p.resolve().is_relative_to(real):
                p.unlink(missing_ok=True)
            else:
                p.chmod(0o775 if p.is_dir() else 0o664)
        files = sorted((p for p in out.rglob("*") if p.is_file()), key=lambda p: -p.stat().st_size)
        # uploads often carry meaningless names; the main file then gets the name of the job
        if files and RANDOM.match(files[0].stem) and (len(files) == 1 or files[0].stat().st_size > 5 * files[1].stat().st_size):
            files[0].rename(files[0].with_name(job.name + files[0].suffix))

    # for the web app
    def describe(self, job: Job) -> dict:
        size, done = job.size, job.done
        state = "paused" if job.held and job.state in ("queued", "checking", "downloading") else job.state
        if state == "downloading" and all(w.finished for w in job.files if w.wanted):
            state = "waiting"           # checking and unpacking go one at a time
        stage = 100 * (1 - job.stat.left / job.stat.total) if job.stat else job.stage
        lost = sum(1 for w in job.files if w.wanted for s in w.state if s > 1)
        return {"id": job.id, "name": job.name, "place": PLACES[job.place], "state": state, "message": job.message, "size": size, "done": done,
                "stage": round(stage), "lost": lost, "verdict": job.verdict, "added": job.added, "ended": job.ended, "result": job.result}

    def status(self) -> dict:
        with self.lock:
            left = sum(j.size - j.done for j in self.jobs if j.state in ("queued", "checking", "downloading"))
            return {"configured": self.configured, "paused": self.paused, "limit_kb": self.limit, "precheck": self.precheck, "speed": int(self.speed), "left": left,
                    "free": self.free(), "problem": self.problem, "servers": [{"host": s.host, "open": s.open, "problem": s.problem} for s in self.servers]}

    def listing(self) -> list[dict]:
        with self.lock:
            return [self.describe(j) for j in self.jobs]

    def close(self) -> None:
        self.stopping = True
        with self.work:
            self.work.notify_all()
        if self.repairer:
            self.repairer.cancel()
        if self.child:
            self.child.kill()
        end = time.monotonic() + 1
        while self.busy and time.monotonic() < end:         # it stops by itself, but not in the middle of a slow read
            time.sleep(.02)
        self.save()
        self.keep_sums([j for j in self.jobs if j.state not in ("done", "failed")], clean=True)
