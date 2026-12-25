"""Reads NZB files."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

VOLUME = re.compile(r"\.vol(\d+)[+-](\d+)\.par2$", re.I)
QUOTED = re.compile(r'"([^"]+)"')
PLAIN = re.compile(r"([^\s\"<>()\[\]]+\.[A-Za-z0-9]{2,5})(?=[\s\"\])(]|$)")
MESSAGE_ID = re.compile(r"^[^\s<>\x00-\x1f]{1,250}$")


class BadNzb(Exception):
    pass


@dataclass
class File:
    name: str                       # as announced; the real name may only turn up in the data
    segments: list[tuple[str, int]] = field(default_factory=list)      # message id, encoded size

    @property
    def size(self) -> int:
        return sum(s for _, s in self.segments)

    @property
    def par2(self) -> bool:
        return self.name.lower().endswith(".par2")

    @property
    def blocks(self) -> int | None:
        """Repair blocks in this file; 0 for the index, None when the name doesn't tell."""
        if not self.par2:
            return None
        m = VOLUME.search(self.name)
        return int(m[2]) if m else 0


@dataclass
class Nzb:
    files: list[File]
    title: str = ""
    password: str = ""


def safe_name(name: str, spare: str = "download") -> str:
    """One harmless file or folder name, whatever the uploader wrote."""
    name = re.sub(r'[\x00-\x1f/\\:*?"<>|]', "_", name).strip(" .")
    while len(name.encode()) > 200:
        name = name[:-1]
    return name if name.strip("_. ") else spare


def file_name(subject: str) -> str:
    m = QUOTED.search(subject) or PLAIN.search(subject)
    return safe_name(m[1] if m else subject, "file")


def parse(data: bytes) -> Nzb:
    if b"<!ENTITY" in data.upper():
        raise BadNzb("This is not a normal NZB file.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise BadNzb("This is not an NZB file.") from None
    for e in root.iter():
        e.tag = e.tag.rsplit("}", 1)[-1] if isinstance(e.tag, str) else ""
    if root.tag != "nzb":
        raise BadNzb("This is not an NZB file.")
    meta = {m.get("type", "").lower(): (m.text or "").strip() for m in root.iter("meta")}
    files = []
    for f in root.iter("file"):
        parts = {}
        for s in f.iter("segment"):
            mid = (s.text or "").strip()
            try:
                number, size = int(s.get("number", "0")), int(s.get("bytes", "0"))
            except ValueError:
                continue
            if MESSAGE_ID.match(mid) and number not in parts and 0 <= size < 100_000_000:
                parts[number] = (mid, size)
        if parts:
            files.append(File(file_name(f.get("subject", "")), [parts[n] for n in sorted(parts)]))
    if not files:
        raise BadNzb("This NZB file is empty.")
    return Nzb(files, meta.get("title") or meta.get("name") or "", meta.get("password", ""))


def summary(nzb: Nzb) -> dict:
    return {"files": len(nzb.files), "size": sum(f.size for f in nzb.files if not f.par2), "repair": sum(f.size for f in nzb.files if f.par2)}
