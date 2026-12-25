"""Holds our reading of release names against what Sonarr expects of its own."""
import json
from collections import Counter
from pathlib import Path

import pytest

from server.series import names

CASES = json.loads((Path(__file__).parent / "sonarr_cases.json").read_text())
FIELD = {"SeriesTitle": "title", "SeasonNumbers": "seasons", "EpisodeNumbers": "episodes", "AbsoluteEpisodeNumbers": "absolute", "SpecialAbsoluteEpisodeNumbers": "special_absolute",
         "FullSeason": "full_season", "Special": "special", "ReleaseGroup": "group", "ReleaseHash": "hash", "AirDate": "air_date", "DailyPart": "daily_part", "IsSeasonExtra": "season_extra",
         "IsPartialSeason": "partial_season", "SeasonPart": "season_part", "IsMultiSeason": "multi_season", "IsSplitEpisode": "split_episode", "Languages": "languages", "Quality": "quality",
         "ReleaseTitle": "release_title", "AllTitles": "all_titles", "TitleWithoutYear": "title_without_year", "Year": "year", "Version": "version", "Real": "real", "IsRepack": "repack",
         "SourceDetectionSource": "source_from", "ResolutionDetectionSource": "resolution_from"}
CALLS = {"title": names.parse, "path": names.parse_path, "quality": names.quality, "languages": names.languages, "group": names.release_group, "series": names.series_name, "clean": names.clean_title}
# our own rule is broader or the data differs on purpose
SKIP = {"subtitle"}


def look(x, path: str):
    for part in filter(None, path.replace("()", "").replace("[0]", ".First").split(".")):
        if part in ("Single", "First"):
            assert len(x) == 1 or part == "First", x
            x = x[0]
        elif part == "SingleOrDefault":
            x = x[0] if x else 0
        elif part == "Count":
            x = len(x)
        elif part == "CleanSeriesTitle":
            x = names.clean_title(x)
        elif part in ("SeriesTitleInfo", "Revision"):
            pass                                # we keep these fields one level up
        elif part == "Quality" and isinstance(x, names.Quality):
            x = x.name
        else:
            x = getattr(x, FIELD[part])
    return x


def run(case) -> str | None:
    """None when all is well, otherwise what went wrong."""
    seen = {}
    given = None
    for step in case["steps"]:
        if step[0] == "call":
            _, var, call, given, path = step
            if call in SKIP:
                return "skip"
            result = CALLS[call](given)
            seen[var] = look(result, path) if path and result is not None else result
            continue
        kind, var, path, op, want = step
        got = seen[var]
        if op == "BeNull":
            if got is not None:
                return f"{given!r}: expected nothing, got {got}"
            continue
        if got is None and not (kind == "check" and op == "Be" and want == [None]):
            return f"{given!r}: not understood"
        try:
            got = look(got, path)
        except (AssertionError, IndexError) as e:
            return f"{given!r}: {path}: {e!r}"
        if isinstance(got, names.Quality):
            got = got.name
        if kind == "clean-check":
            want = [names.clean_title(want)]
        first = want[0] if want else None
        same = lambda a, b: (a or None) == (b or None) if isinstance(b, str) or b is None else a == b
        ok = {"Be": lambda: same(got, first), "Proper": lambda: got == (2 if first else 1), "BeEmpty": lambda: not got, "NotBeEmpty": lambda: bool(got), "HaveCount": lambda: len(got) == first,
              "Equal": lambda: list(got) == (first if isinstance(first, list) else want), "BeEquivalentTo": lambda: sorted(got) == sorted(first if isinstance(first, list) else want),
              "Contain": lambda: first in got, "BeTrue": lambda: got is True, "BeFalse": lambda: got is False, "NotBe": lambda: got != first, "NotBeNull": lambda: got is not None, "NotContain": lambda: first not in got}[op]()
        if not ok:
            return f"{given!r}: {path} should {op} {want}, got {got!r}"
    return None


@pytest.mark.parametrize("name", sorted({c["from"].split(".")[0] for c in CASES}))
def test_like_sonarr(name):
    wrong = [w for c in CASES if c["from"].split(".")[0] == name and (w := run(c)) and w != "skip"]
    assert not wrong, f"{len(wrong)} differ:\n" + "\n".join(wrong[:20])


if __name__ == "__main__":
    total = Counter(c["from"].split(".")[0] for c in CASES)
    wrong = [(c["from"], w) for c in CASES if (w := run(c)) and w != "skip"]
    bad = Counter(f.split(".")[0] for f, _ in wrong)
    for k, n in total.items():
        print(f"{k:26} {n - bad[k]:4} of {n}")
    print(sum(total.values()) - len(wrong), "of", sum(total.values()))
    for f, w in wrong[:60]:
        print(f, "|", w)
