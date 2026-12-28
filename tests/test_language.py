"""The admin part in Dutch: no text without a translation."""
import ast
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
STRING = r'"((?:[^"\\]|\\.)*)"'


def lists() -> tuple[dict, dict]:
    page, server = (ROOT / "web/owner/nl.js").read_text().split("export const SERVER")
    read = lambda text: {json.loads(f'"{k}"'): json.loads(f'"{v}"') for k, v in re.findall(STRING + r":\s*" + STRING, text)}
    return read(page), read(server)


PAGE, SERVER = lists()


def template(text: str, at: int) -> str:
    """The key of T`one ${two} three`, from after the first `."""
    key = ""
    while text[at] != "`":
        if text.startswith("${", at):
            depth, at, key = 1, at + 2, key + "{}"
            while depth:
                if text[at] == "`":
                    at = end(text, at + 1)
                depth += {"{": 1, "}": -1}.get(text[at], 0)
                at += 1
        else:
            key += text[at]
            at += 1
    return key


def end(text: str, at: int) -> int:
    while text[at] != "`":
        if text.startswith("${", at):
            depth, at = 1, at + 2
            while depth:
                if text[at] == "`":
                    at = end(text, at + 1)
                depth += {"{": 1, "}": -1}.get(text[at], 0)
                at += 1
        else:
            at += 1
    return at


def test_page_has_dutch():
    code = (ROOT / "web/owner/app.js").read_text()
    keys = {json.loads(f'"{k}"') for k in re.findall(r"\bT\(" + STRING, code)} | {template(code, m.end()) for m in re.finditer(r"\bT`", code)}
    for call in re.findall(r"\bone\(([^()]*)\)", code):
        if words := re.findall(STRING, call):
            keys |= {words[0], words[1] if len(words) > 1 else words[0] + "s"}
    assert len(keys) > 450
    assert sorted(keys - PAGE.keys()) == []
    spare = PAGE.keys() - keys
    assert not {k for k in spare if " " in k.strip()}, "translations of texts that are gone"


@pytest.mark.parametrize("words", [PAGE, SERVER], ids=["page", "server"])
def test_values_come_along(words):
    for english, dutch in words.items():
        assert dutch.strip() and len(re.findall(r"\{\w?\}", english)) == len(re.findall(r"\{\d?\}", dutch)), english


# only for the log file, the firewall, a program or the friends part, which has its own texts
SKIP = re.compile(r"^(==|AUTHINFO|-A HB|flush |add element|\(no log|vapid|Home address:|NZB servers:|NZB job|VPN manager|Listening failed|VPN lock active|Can't reopen|Can't write to the settings|Huisbios \(|Thuisbios log|"
                  r"\{(Movie|Original) [A-Z]|(movie|release|quality|edition|imdb|tmdb|original) [a-z]+$|(behind the|deleted) scenes$|Bearer \{|MediaBrowser |Thuisbios v$|NZB downloads are off|\^|any maskable|https?:|\{\} files right|not a code|another code|Downloads of the other|This month)|stopped unexpectedly|torrent client stopped\.|"
                  r"^(manual downloads|NZB downloader|NZB downloads|Torrent client|Torrent downloads|There is no new version\.|HTTPS only|Too many searches\. Wait a minute\.|Unknown (title|key)\.|You already asked for this\.|Weekly limit reached\.|"
                  r"This invitation was used or has expired\.|Would download|and \{\} more|Talk Show|no single connection|rejected the login|written before a power cut|not matched with a download|not there|wrong password|password is incorrect|disk full|"
                  r"zero one two.*|jan feb mar.*|Season \{\}|\{\}: (another size|the checksums differ|read, and not right|its name is taken)|\{\} from \{\})$")


def said(node) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
    return None


def server_texts():
    for file in sorted((ROOT / "server").rglob("*.py")):
        if file.name in ("diary.py", "tracks.py"):         # a log, and codes of languages
            continue
        tree = ast.parse(file.read_text())
        parts = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant):       # what a function is for
                parts.add(n.value)
            if isinstance(n, ast.JoinedStr):
                parts.update(n.values)
            if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")) in ("note", "failed", "seldom", "compile", "run", "all", "one", "execute", "executescript", "print"):
                if not (isinstance(n.func, ast.Attribute) and n.func.attr in ("note", "failed") and getattr(n.func.value, "id", "") == "self"):
                    parts.update(ast.walk(n))
        for n in ast.walk(tree):
            text = None if n in parts else said(n)
            if text and re.search(r"[A-Za-z]{3,} [a-zA-Z{]", text) and not re.search(r"SELECT|FROM |INSERT|UPDATE |DELETE |CREATE|PRAGMA|<[a-z]|\n|avg10", text) and not SKIP.search(text.strip()):
                yield f"{file.name}:{n.lineno}", text


def known(text: str) -> bool:
    # a value after a letter is the s of more than one
    example = re.sub(r"(?<=[a-z])\{\}", "s", text).replace("{}", "7").strip(" ,.")
    for k in SERVER:
        pattern = "".join({"{}": ".+?", "{s}": ".+", "{w}": r"\S+"}.get(p) or re.escape(p) for p in re.split(r"(\{\w?\})", k.strip(" ,.")))
        if re.fullmatch(pattern, example):
            return True
        # half a sentence, that is put together with the rest elsewhere
        if len(example) > 9 and example in re.sub(r"\{\w?\}", "7", k):
            return True
    return False


def test_server_has_dutch():
    texts = list(server_texts())
    assert len(texts) > 200
    assert [f"{where} {text}" for where, text in texts if not known(text)] == []
