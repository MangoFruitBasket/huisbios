"""A log that shows what happened and how fast, made to be shared when something is wrong.

Every part of Huisbios keeps its own. The web app puts them together, and takes out everything secret.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

LIMIT = 3_000_000               # bytes per file; the one before it is kept as well
DISKS = re.compile(r"^(sd[a-z]+|nvme\d+n\d+|md\d+(p\d+)?|vd[a-z]+)$")
MB = 1024 * 1024


class Diary:
    def __init__(self, who: str):
        self.who, self.path, self.lock = who, None, threading.Lock()
        self.early: list[str] = []
        self.last: dict[str, float] = {}

    def open(self, folder: Path) -> None:
        self.path = folder / "log.txt"
        early, self.early = self.early, []
        for line in early:
            self.keep(line)

    def __call__(self, what: str, **facts) -> None:
        text = " ".join(f"{k}={v}" for k, v in facts.items())
        stamp = datetime.now().isoformat(sep=" ", timespec="milliseconds")
        self.keep(f"{stamp} [{self.who}] {what}{' | ' + text if text else ''}".replace("\n", " / ").replace("\r", "")[:3000])

    def keep(self, line: str) -> None:
        with self.lock:
            if not self.path:
                self.early = [*self.early[-500:], line]
                return
            try:                        # a log must never be the reason that something fails
                if self.path.exists() and self.path.stat().st_size > LIMIT:
                    self.path.replace(self.path.with_name("log.old.txt"))
                with self.path.open("a", encoding="utf-8", errors="replace") as f:
                    f.write(line + "\n")
            except OSError:
                pass

    def seldom(self, key: str, seconds: float, what: str, **facts) -> None:
        now = time.monotonic()
        if now - self.last.get(key, -1e9) >= seconds:
            self.last[key] = now
            self(what, **facts)

    def failed(self, what: str, e: BaseException) -> None:
        self(what, error=repr(e), where="".join(traceback.format_exception(e)[-6:])[-1800:])

    def read(self, most: int = LIMIT) -> str:
        out = ""
        with self.lock:
            if self.path:
                for name in ("log.old.txt", "log.txt"):
                    try:
                        out += (self.path.with_name(name)).read_text("utf-8", "replace")
                    except OSError:
                        pass
            else:
                out = "\n".join(self.early) + "\n"
        return out[-most:]


def speed(size: float, seconds: float) -> str:
    return f"{size / MB / max(seconds, .001):.1f}MB/s"


def stacks() -> str:
    """Where every busy thread is at this moment. For when something stands still."""
    names, out = {t.ident: t.name for t in threading.enumerate()}, []
    for id, frame in sys._current_frames().items():
        steps = [f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in traceback.extract_stack(frame)[-4:]]
        if steps and not steps[-1].startswith("threading.py"):
            out.append(f"{names.get(id, id)}: {' > '.join(steps)}")
    waits = []
    for t in Path("/proc/self/task").glob("*"):
        try:
            state = (t / "stat").read_text().rsplit(")", 1)[1].split()[0]
            if state == "D":            # waiting for a disk
                waits.append((t / "wchan").read_text() or "?")
        except OSError:
            pass
    return "; ".join(out[:12]) + f" || threads waiting for a disk: {waits or 'none'}"


def process(pid: int | str = "self") -> tuple[float, int, int]:
    """Processor seconds, bytes read and bytes written so far, including the page cache."""
    cpu = read = wrote = 0
    try:
        x = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        cpu = (int(x[11]) + int(x[12])) / os.sysconf("SC_CLK_TCK")
        io = dict(line.split(": ") for line in Path(f"/proc/{pid}/io").read_text().splitlines())
        read, wrote = int(io["rchar"]), int(io["wchar"])
    except (OSError, ValueError, KeyError, IndexError):
        pass
    return cpu, read, wrote


class Machine:
    """What the whole computer is doing, between two looks."""

    def __init__(self):
        self.before: tuple | None = None

    @staticmethod
    def now() -> tuple:
        disks, cpu = {}, []
        try:
            for line in Path("/proc/diskstats").read_text().splitlines():
                x = line.split()
                if DISKS.match(x[2]):
                    disks[x[2]] = (int(x[5]) * 512, int(x[9]) * 512, int(x[12]))
            cpu = [int(n) for n in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
        except (OSError, ValueError, IndexError):
            pass
        return time.monotonic(), disks, cpu

    def look(self) -> dict:
        now, old = self.now(), self.before
        self.before = now
        if not old:
            return {}
        t, out = max(now[0] - old[0], .001), {}
        if now[2] and old[2]:
            d = [a - b for a, b in zip(now[2], old[2])]
            total = max(1, sum(d))
            out["cpu"], out["waiting_for_disk"] = f"{100 * (total - d[3] - d[4]) / total:.0f}%", f"{100 * d[4] / total:.0f}%"
        busy = []
        for name, (r, w, ms) in now[1].items():
            if name in old[1]:
                r0, w0, ms0 = old[1][name]
                if r - r0 + w - w0 > MB * t / 2 or ms - ms0 > 100 * t:
                    busy.append(f"{name}:read {speed(r - r0, t)} write {speed(w - w0, t)} busy {min(100, (ms - ms0) / t / 10):.0f}%")
        out["disks"] = "[" + ", ".join(busy) + "]"
        for name, key in (("io", "stalled_on_disk"), ("memory", "stalled_on_memory")):
            try:
                out[key] = re.search(r"some avg10=([\d.]+)", Path(f"/proc/pressure/{name}").read_text())[1] + "%"
            except (OSError, TypeError):
                pass
        return out


def about(folders: dict[str, Path]) -> list[str]:
    """What this runs on."""
    out = [f"processors: {os.cpu_count()}, usable: {len(os.sched_getaffinity(0))}, load: {os.getloadavg()}, kernel: {os.uname().release}, user: {os.getuid()}:{os.getgid()}, python: {sys.version.split()[0]}"]
    try:
        out.append("memory: " + ", ".join(" ".join(x.split()) for x in Path("/proc/meminfo").read_text().splitlines()[:3]))
    except OSError:
        pass
    for f in ("cpu.max", "memory.max", "memory.current", "io.max"):
        try:
            out.append(f"container {f}: {(Path('/sys/fs/cgroup') / f).read_text().strip()}")
        except OSError:
            pass
    mounts = []
    try:
        mounts = [x.split() for x in Path("/proc/self/mountinfo").read_text().splitlines()]
    except OSError:
        pass
    for name, p in folders.items():
        try:
            s, v = p.stat(), os.statvfs(p)
            m = max((m for m in mounts if str(p.resolve()).startswith(m[4])), key=lambda m: len(m[4]), default=None)
            kind = f"{m[m.index('-') + 1]} from {m[m.index('-') + 2]} at {m[3]}, options {m[5]}" if m else "?"
            out.append(f"{name} {p}: {kind}; device {s.st_dev}; owner {s.st_uid}:{s.st_gid} {oct(s.st_mode)[-4:]}; writable {os.access(p, os.W_OK)}; free {v.f_bavail * v.f_frsize / 1024**3:.0f} of {v.f_blocks * v.f_frsize / 1024**3:.0f} GB; block {v.f_bsize}")
        except OSError as e:
            out.append(f"{name} {p}: {e.strerror}")
    return out


def measure(places: dict[str, Path], size: int = 256 * MB, longest: float = 12) -> list[str]:
    """Writes and reads a file in each folder, and copies one from the first to the second."""
    from .disk import CHUNK, copy
    out, made, chunk = [], {}, os.urandom(CHUNK)

    class Enough(Exception):
        pass

    def drop(p: Path) -> None:          # so reading comes from the disk and not from memory
        with p.open("rb") as f:
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    try:
        for name, folder in places.items():
            p = folder / f".huisbios-test-{os.getpid()}"
            try:
                if os.statvfs(folder).f_bavail * os.statvfs(folder).f_frsize < size * 8:
                    out.append(f"{name}: too full for a test")
                    continue
                made[name] = p
                t, n = time.monotonic(), 0
                with p.open("wb", buffering=0) as f:
                    while n < size and time.monotonic() - t < longest:
                        n += f.write(chunk)
                    sent = time.monotonic() - t
                    os.fsync(f.fileno())
                line = f"{name}: wrote {n // MB} MB at {speed(n, sent)}, {speed(n, time.monotonic() - t)} until it was on the disk"
                drop(p)
                t, m = time.monotonic(), 0
                with p.open("rb", buffering=0) as f:
                    while (got := len(f.read(CHUNK))) and time.monotonic() - t < longest:
                        m += got
                out.append(f"{line}; read at {speed(m, time.monotonic() - t)}")
            except OSError as e:
                out.append(f"{name}: {e.strerror}")
        if len(made) > 1:
            (a, p), (b, q) = list(made.items())[:2]
            to, t, done = q.with_name(q.name + "-copy"), time.monotonic(), 0
            made["copy"] = to

            def progress(n: int) -> None:
                nonlocal done
                done += n
                if time.monotonic() - t > longest:
                    raise Enough
            try:
                drop(p)
                try:
                    copy(p, to, progress)
                except Enough:
                    pass
                with to.open("rb+") as f:
                    os.fsync(f.fileno())
                out.append(f"copy from {a} to {b}: {speed(done, time.monotonic() - t)}")
                for what, work in (("hard link", os.link), ("rename", os.rename)):
                    try:
                        end = q.with_name(q.name + "-x")
                        work(p, end)
                        end.unlink()
                        out.append(f"{what} from {a} to {b}: works")
                    except OSError as e:
                        out.append(f"{what} from {a} to {b}: {e.strerror}")
                end = q.with_name(q.name + "-y")
                try:
                    os.link(q, end)
                    end.unlink()
                    out.append(f"hard link inside {b}: works")
                except OSError as e:
                    out.append(f"hard link inside {b}: {e.strerror}")
            except OSError as e:
                out.append(f"copy: {e.strerror}")
    finally:
        for p in made.values():
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
    return out


SECRET = re.compile(r"key|pass|token|secret|user|login|host|url|address|endpoint|domain|cookie|mail|setup|config|base", re.I)


def secrets_of(value, named: bool = False) -> set[str]:
    """Every text in the settings that is kept under a name that sounds private."""
    if isinstance(value, dict):
        return set().union(*(secrets_of(v, named or bool(SECRET.search(str(k)))) for k, v in value.items()))
    if isinstance(value, list):
        return set().union(*(secrets_of(v, named) for v in value))
    return {str(value)} if named and isinstance(value, (str, int)) and not isinstance(value, bool) and len(str(value)) >= 5 else set()


def scrub(text: str, secrets: set[str]) -> str:
    for s in sorted(secrets, key=len, reverse=True):
        text = text.replace(s, "[hidden]")
        if (quoted := json.dumps(s)[1:-1]) != s:
            text = text.replace(quoted, "[hidden]")
    text = re.sub(r"\b[a-z][a-z0-9+.-]*://[^\s\"'<>|)]+", "[address]", text, flags=re.I)
    text = re.sub(r"magnet:\?[^\s\"'|]+", "[magnet]", text)
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "[mail]", text)
    text = re.sub(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])", "[ip]", text)
    return re.sub(r"(?i)\b(api_?key|token|passkey|password|auth|rss_?key)=[^\s&|]+", r"\1=[hidden]", text)


note = Diary("web")             # each process gives it its own name at the start
