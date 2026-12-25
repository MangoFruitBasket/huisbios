"""Takes over Sonarr's naming rules and its test names.

    python tools/import_sonarr.py          (downloads the current version from GitHub)
    python tools/import_sonarr.py FOLDER   (uses files that are already there)

Writes server/series/patterns.json and tests/sonarr_cases.json. Run it to pick up
new fixes from Sonarr, then run the tests: they show what the reader doesn't get yet.
Sonarr is (c) Team Sonarr, GPL-3.0.
"""
import json
import re
import sys
import urllib.request
from pathlib import Path

BASE = "https://raw.githubusercontent.com/Sonarr/Sonarr/develop/src/"
SOURCES = ["Parser/Parser.cs", "Parser/ParserCommon.cs", "Parser/ReleaseGroupParser.cs", "Parser/QualityParser.cs", "Parser/LanguageParser.cs", "MediaFiles/MediaFileExtensions.cs"]
FIXTURES = ["AbsoluteEpisodeNumberParser", "AnimeMetadataParser", "AnimeVersion", "CrapParser", "DailyEpisodeParser", "HashedRelease", "LanguageParser", "MiniSeriesEpisodeParser",
            "MultiEpisodeParser", "NormalizeSeriesTitle", "Parser", "PathParser", "QualityParser", "ReleaseGroupParser", "SeasonParser", "SingleEpisodeParser", "SubGroupParser",
            "Url", "UnicodeReleaseParser", "SceneChecker"]
ROOT = Path(__file__).parent.parent


def source(name: str, folder: Path | None, tests=False) -> str:
    if folder:
        return (folder / ("tests" if tests else "") / Path(name).name).read_text("utf-8-sig")
    url = BASE + ("NzbDrone.Core.Test/ParserTests/" if tests else "NzbDrone.Core/") + name
    with urllib.request.urlopen(url, timeout=30) as r:
        return r.read().decode("utf-8-sig")


# ---- C#
TOKEN = re.compile(r'(\$?@"(?:[^"]|"")*"|@\$"(?:[^"]|"")*"|"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/)', re.S)
ESC = {"n": "\n", "t": "\t", "r": "\r", "0": "\0"}


def text(token: str) -> str:
    if "@" in token[:2]:
        return token[token.index('"') + 1:-1].replace('""', '"')
    return re.sub(r'\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{1,4}|.)', lambda m: chr(int(m[1][1:], 16)) if m[1][0] in "ux" and len(m[1]) > 1 else ESC.get(m[1], m[1]), token[1:-1])


def strip(code: str) -> tuple[str, list[str]]:
    """Replaces every string by §n§ and removes the comments."""
    strings = []

    def one(m):
        if m[0].startswith("/"):
            return ""
        strings.append(text(m[0]))
        return f"§{len(strings) - 1}§"
    return TOKEN.sub(one, code), strings


def convert(pattern: str) -> str:
    """The few things .NET writes differently from Python's regex module."""
    pattern = re.sub(r"\\k<(\w+)>", r"(?P=\1)", pattern)
    return pattern


def flags(options: str) -> str:
    return ("i" if "IgnoreCase" in options else "") + ("x" if "IgnorePatternWhitespace" in options else "")


def patterns(files: dict[str, str]) -> dict:
    out: dict = {}
    for code in files.values():
        body, strings = strip(code)
        for m in re.finditer(r"static readonly (Regex|RegexReplace)(\[\])? (\w+) = (.*?);\s*\n", body, re.S):
            rows = []
            for r in re.finditer(r"new(?: Regex| RegexReplace)?\(\s*(§\d+§)(?:,\s*(§\d+§|string\.Empty))?(?:,\s*(RegexOptions[\w\s|.]*))?\)", m[4]):
                pattern = convert(strings[int(r[1].strip("§"))])
                row = [pattern, flags(r[3] or "")]
                if m[1] == "RegexReplace":
                    row.append("" if r[2] == "string.Empty" else re.sub(r"\$(\d+)", r"\\g<\1>", re.sub(r"\$\{(\w+)\}", r"\\g<\1>", strings[int(r[2].strip("§"))])))
                rows.append(row)
            if rows:
                out[m[3]] = rows if m[2] else rows[0]
    # one pattern contains another, and one switches case sensitivity halfway
    out["LanguageRegex"][0] = out["LanguageRegex"][0].replace("{LanguagesOnlyRegex}", out["LanguagesOnlyRegex"][0])
    out["CaseSensitiveLanguageRegex"][0] = re.sub(r"\(\?:\(\?i\)", "(?i:", out["CaseSensitiveLanguageRegex"][0])
    return out


def extensions(code: str) -> dict:
    return dict(re.findall(r'\{ "(\.[\w-]+)", Quality\.(\w+) \}', code))


# ---- tests
def split(args: str) -> list[str]:
    out, depth, now = [], 0, ""
    for ch in args:
        depth += (ch in "([{") - (ch in ")]}")
        if ch == "," and depth == 0:
            out.append(now.strip())
            now = ""
        else:
            now += ch
    return out + [now.strip()] if now.strip() else out


class Unknown(Exception):
    pass


def value(e: str, strings: list[str], names: dict):
    e = e.strip()
    if m := re.fullmatch(r"§(\d+)§", e):
        return strings[int(m[1])]
    if re.fullmatch(r"-?\d+", e):
        return int(e)
    if re.fullmatch(r"-?\d+\.\d+[mMdDfF]?", e):
        return float(e.rstrip("mMdDfF"))
    if e in ("true", "false", "null"):
        return {"true": True, "false": False, "null": None}[e]
    if m := re.fullmatch(r"new(?: \w+)?\s?\[\]\s*\{(.*)\}", e, re.S):
        return [value(x, strings, names) for x in split(m[1])]
    if m := re.fullmatch(r"(?:\((?:decimal|Language)\))\s*(.+)", e):
        return value(m[1], strings, names)
    if m := re.fullmatch(r"(?:Qualities\.)?(?:Quality|Language|QualityDetectionSource)\.(\w+)", e):
        return m[1]
    if m := re.fullmatch(r"new DateTime\((.+)\)", e):
        return "{:04}-{:02}-{:02}".format(*(value(x, strings, names) for x in split(m[1])))
    if m := re.fullmatch(r"(\w+)\.ToString\(Episode\.AIR_DATE_FORMAT\)", e):
        return names[m[1]]
    if m := re.fullmatch(r"Enumerable\.Range\((\w+), (\w+) - \1 \+ 1\) ?\.ToArray\(\)", e):
        return list(range(names[m[1]], names[m[2]] + 1))
    if m := re.fullmatch(r"(\w+)(?:\.AsOsAgnostic\(\))?", e):
        if m[1] in names:
            return names[m[1]]
    raise Unknown(e)


CALLS = {"Parser.Parser.ParseTitle": "title", "Parser.Parser.ParsePath": "path", "QualityParser.ParseQuality": "quality", "LanguageParser.ParseLanguages": "languages",
         "LanguageParser.ParseSubtitleLanguage": "subtitle", "Parser.ReleaseGroupParser.ParseReleaseGroup": "group", "Parser.Parser.ParseSeriesName": "series"}


def cases(name: str, code: str) -> tuple[list, int]:
    body, strings = strip(code)
    out, skipped = [], 0
    for m in re.finditer(r"((?:^[ \t]*\[(?:TestCase\(.*?\)|Test|Explicit[^\]]*|Ignore[^\]]*)\]\s*?\n\s*)+)\s*public void (\w+)\(([^)]*)\)\s*\{(.*?)\n        \}", body, re.S | re.M):
        if "[Ignore" in m[1] or "[Explicit" in m[1]:
            continue
        params = [(p.split("=")[0].split()[-1], p.split("=")[1].strip() if "=" in p else None, p.startswith("params")) for p in split(m[3])]
        if qualities := re.search(r"ParseAndVerifyQuality\((\w+), (Quality\.\w+), (\w+)\);", m[4]):
            lines = [("call", "result", "quality", qualities[1], ""), ("check", "result", "Quality", "Be", qualities[2]), ("check", "result", "Revision.Version", "Proper", qualities[3])]
        else:
            lines = []
            for s in re.split(r";\s*", re.sub(r"\s*\n\s*", " ", m[4])):
                s = s.strip().replace("XmlCleaner.ReplaceUnicode(postTitle)", "postTitle")
                if not s or s == "postTitle = postTitle" or s.startswith(("ExceptionVerification", "result.Should().NotBeNull()")):
                    continue
                if (a := re.fullmatch(r"var (\w+) = ([\w.]+)\((.+?)\)((?:\.\w+(?:\(\))?)*)", s)) and a[2] in CALLS:
                    lines.append(("call", a[1], CALLS[a[2]], a[3], a[4]))
                elif (a := re.fullmatch(r"([\w.]+)\((\w+)\)((?:\.\w+(?:\(\))?)*?)\.Should\(\)\.(\w+)\((.*)\)", s)) and a[1] in CALLS:
                    lines += [("call", "it", CALLS[a[1]], a[2], a[3]), ("check", "it", "", a[4], a[5])]
                elif a := re.fullmatch(r"(?:var result = )?(\w+)\.CleanSeriesTitle\(\)(?:\.Should\(\)\.Be\((.+)\))?", s):
                    lines.append(("call", "result", "clean", a[1], ""))
                    if a[2]:
                        lines.append(("check", "result", "", "Be", a[2]))
                elif a := re.fullmatch(r"(\w+)((?:\.\w+(?:\(\))?|\[\d\])*?)\.Should\(\)\.(\w+)\((.*)\)", s):
                    lines.append(("check", a[1], a[2].strip("."), a[3], a[4]))
                elif a := re.fullmatch(r"var (\w+) = (new DateTime\(.+\)|Enumerable\.Range.+)", s):
                    lines.append(("let", a[1], a[2]))
                else:
                    lines = None
                    break
        attributes = re.findall(r"\[TestCase\((.*?)\)\]\s*?(?:\n|$)", m[1], re.S) or [""]
        if not lines:
            skipped += len(attributes)
            continue
        for attribute in attributes:
            try:
                given = [value(a, strings, {}) for a in split(attribute) if not re.match(r"(Description|TestName|Ignore)\s*=", a)]
                names = {}
                for i, (p, default, rest) in enumerate(params):
                    names[p] = given[i:] if rest and not (len(given) == i + 1 and isinstance(given[i], list)) else given[i] if i < len(given) else value(default, strings, {})
                case = {"from": f"{name}.{m[2]}", "steps": []}
                for kind, *x in lines:
                    if kind == "let":
                        names[x[0]] = value(x[1], strings, names)
                    elif kind == "call":
                        case["steps"].append(["call", x[0], x[1], value(x[2], strings, names), x[3].strip(".")])
                    else:
                        if x[3].endswith(".CleanSeriesTitle()"):
                            case["steps"].append(["clean-check", x[0], x[1], x[2], value(x[3][:-19], strings, names)])
                        else:
                            case["steps"].append(["check", *x[:3], [value(a, strings, names) for a in split(x[3])]])
                out.append(case)
            except (Unknown, IndexError):
                skipped += 1
    return out, skipped


def main():
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    files = {f: source(f, folder) for f in SOURCES}
    found = patterns(files)
    found["Extensions"] = extensions(files["MediaFiles/MediaFileExtensions.cs"])
    (ROOT / "server/series/patterns.json").write_text(json.dumps(found, indent=1, ensure_ascii=False) + "\n")
    print(sum(len(v) if v and isinstance(v[0], list) else 1 for k, v in found.items() if k != "Extensions"), "patterns")
    every, total = [], 0
    for f in FIXTURES:
        got, skipped = cases(f, source(f + "Fixture.cs", folder, True))
        print(f"{f:28} {len(got):4} cases" + (f", {skipped} not usable" if skipped else ""))
        every += got
        total += skipped
    (ROOT / "tests/sonarr_cases.json").write_text("[\n" + ",\n".join(json.dumps(c, ensure_ascii=False) for c in every) + "\n]\n")
    print(len(every), "cases,", total, "not usable")


if __name__ == "__main__":
    main()
