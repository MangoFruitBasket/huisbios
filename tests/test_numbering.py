"""When TVmaze and TheTVDB really number episodes differently. The four series at the top are as both sites have them (December 2026)."""
from datetime import date, timedelta

import pytest

from server.series.numbering import alike, compare, plain

TODAY = "2026-12-28"


def season(start, titles, every=7, n=1):
    first = date.fromisoformat(start)
    return [{"season": n, "number": i, "title": t, "date": (first + timedelta(days=every * (i - 1))).isoformat()} for i, t in enumerate(titles, 1)]


def dated(days, titles):
    return [{"season": 1, "number": i, "title": t, "date": d} for i, (d, t) in enumerate(zip(days, titles), 1)]


SIX = [f"Episode {n}" for n in range(1, 7)]
WAR = ["Blitzkrieg", "Battle of Britain", "Pearl Harbor", "Battle of Midway", "Siege of Stalingrad", "D-Day", "Battle of the Bulge", "Dresden Firestorm", "Liberation of Buchenwald", "Hiroshima"]
WORLDS = ["Volcano Worlds", "Dark Worlds", "Storm Worlds", "Ice Worlds", "Strange Worlds"]
STORIES = ["The Lamp", "Fog Signal", "Slack Water", "Neap", "Spring Tide", "Night Watch", "The Long Way", "Home"]


@pytest.mark.parametrize("ours, theirs", [
    (season("2026-02-09", SIX, 0), season("2026-02-09", SIX)),                                        # Small Prophets
    (season("2024-10-07", WORLDS, 0), season("2024-10-07", WORLDS)),                                  # Solar System (2024)
    (season("2026-03-08", SIX, 0), dated(["2026-03-08", "2026-03-09", "2026-03-15", "2026-03-16", "2026-03-22", "2026-03-23"], SIX)),       # Gone (2026)
    (season("2019-07-12", WAR[:7]) + [{"season": 1, "number": n, "title": WAR[n - 1], "date": "2019-08-30"} for n in (8, 9, 10)], season("2019-11-08", WAR, 0)),        # Greatest Events of WWII in Colour
    (season("2020-01-05", STORIES), season("2021-06-01", STORIES)),                                   # shown much later in another country
    (season("2020-01-05", STORIES), season("2020-01-05", ["Lamp", "Fog signal!", *STORIES[2:]])),
    (season("2020-01-05", SIX, 0) + season("2021-01-05", SIX, 0, 2), season("2020-01-05", SIX) + season("2021-01-05", SIX, 7, 2)),
])
def test_only_the_dates_differ(ours, theirs):
    assert compare(ours, theirs, TODAY) == (0, len(theirs))


@pytest.mark.parametrize("ours, theirs", [
    (season("2020-01-05", STORIES), season("2020-01-05", STORIES[::-1])),                             # another order, on the same days
    (season("2020-01-05", STORIES, 0), season("2020-01-05", STORIES[1:] + STORIES[:1], 0)),           # and when all came on one day
    (season("2020-01-05", STORIES), season("2020-01-05", STORIES[:4]) + season("2020-02-02", STORIES[4:], 7, 2)),      # one season against two
    (season("2020-01-05", SIX, 0), season("2020-01-05", SIX + ["Episode 7", "Episode 8"])),           # nothing to go by, and not as many
    (season("2020-01-05", SIX) + season("2021-01-05", SIX, 7, 2), season("2021-01-05", SIX)),         # their first season is our second
    (season("2020-01-05", SIX, 0), season("2020-01-05", SIX)[::-1] and [e | {"date": f"2020-03-0{7 - e['number']}"} for e in season("2020-01-05", SIX)]),       # dates run backwards
    (season("2015-01-05", SIX, 0), season("2020-01-05", SIX)),                                        # years apart
    (season("2020-01-05", STORIES), season("2020-06-05", ["Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf", "Hotel"])),
])
def test_another_order_is_still_found(ours, theirs):
    wrong, checked = compare(ours, theirs, TODAY)
    assert wrong > 2 and checked == len(theirs)


def test_two_that_changed_places():
    swapped = [WORLDS[1], WORLDS[0], *WORLDS[2:]]
    assert compare(season("2024-10-07", WORLDS, 0), season("2024-10-07", swapped, 0), TODAY)[0] == 2
    # one pair in a long series is no reason to leave all of it
    many = [f"Story of {chr(97 + n // 26)}{chr(97 + n % 26)} harbour" for n in range(100)]
    assert compare(season("2010-01-05", many), season("2010-01-05", [many[1], many[0], *many[2:]]), TODAY)[0] == 0


def test_titles():
    assert [plain(t) for t in ("Episode 4", "Part Two", "TBA", "4", "", None, "Episode Four", "Chapter 3", "Series 2, Episode 5")] == [""] * 9
    assert plain("The Trial (1)") == plain("Trial, Part One") == "trial 1" and not alike(plain("The Trial (1)"), plain("The Trial (2)"))
    assert not alike(plain("Storm Worlds"), plain("Strange Worlds"))
