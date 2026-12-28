"""Gives each line of a subtitle its own place, by finding out which line of the other language it translates.

align.py finds one shift for a whole stretch. A line that its maker put a few seconds too early or late stays wrong then.
Here the lines are laid side by side in order, and what counts is the time, the length, the question marks and the words:
names and numbers are the same in both languages, and of common words the translation is known. For every line that gives
the chance of each place. Only a line that is nearly certain is moved to its own place; one in between goes along
with its neighbours when they agree, and otherwise stays where it was.
"""
from __future__ import annotations

import bisect
import re
from collections import defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import cache
from itertools import accumulate
from math import exp, log, pi, sqrt

Said = list[tuple[float, float, str]]       # start, end and the words

REACH = 6.0                 # seconds that one line can be off after the big shift
FIRM = .4                   # with fewer certain lines somewhere, the two are not the same there
CERTAIN = .95               # from this chance on a line gets its own place
GUESS = 1.0                 # the same for a sentence further on in a line
EARLY = 1.0                 # a sentence that would show this much before it is said gets a line of its own
SHORT = .84                 # the least that a line that was split stays on screen: 5/6 of a second is what is usual for subtitles
GIVE = .5                   # how much sooner or later than it is said a line that was split may show
READ = 20                   # letters that can be read in a second
SMALL = .25                 # below this nobody sees the difference
TOGETHER = .5               # neighbours that differ less than this agree
# how often so many lines are the translation of so many
SHAPES = {(1, 1): .56, (1, 2): .15, (1, 3): .03, (2, 1): .06, (3, 1): .01, (2, 2): .02, (1, 0): .03, (0, 1): .14}
LOOSE = .3                  # how far the start of a line usually is from the other
STRAY = .15                 # how many lines are somewhere else altogether
SAME = .35                  # how many are as far off as the line before
NEVER = -9e99
KNOWN = .5                  # how often a word is translated with the word we know
FALSE = {"die", "of", "want", "even", "over", "toe", "men", "been", "door", "kind", "just", "met", "wie", "also", "me", "list", "slim", "brief", "gift", "hoe", "more", "ever", "her", "not", "do", "once", "on"}
PAIRS = """
ik:i,me ben:am,are bent:are is:is,are zijn:are,be,his,were was:was,were waren:were je:you,your jij:you jou:you,your jouw:your,yours u:you uw:your jullie:you
hij:he,him hem:him,it zij:she,they ze:they,she,them haar:her we:we wij:we ons:us,our onze:our hen:them hun:their,them mij:me mijn:my,mine
niet:not,don,didn,doesn,isn,won,can niets:nothing,anything niks:nothing,anything nooit:never geen:no,any,not nee:no,nope ja:yes,yeah,yep
en:and maar:but want:because omdat:because als:if,when,like dan:then,than toen:when,then of:or,if nu:now al:already nog:still,yet,another ook:too,also weer:again
wat:what wie:who waar:where,true wanneer:when waarom:why hoe:how welke:which hoeveel:many,much
dit:this dat:that deze:this,these die:that,those hier:here daar:there er:there het:it,the een:a,an,one de:the
met:with zonder:without voor:for,before na:after naar:to van:of,from bij:at,with op:on,up uit:out,from in:in,into onder:under over:about,over tegen:against,to door:by,through tussen:between
heb:have,got hebt:have,got heeft:has,got hebben:have,got had:had gehad:had kan:can kun:can kunt:can kunnen:can,could kon:could zou:would,should zouden:would,should
moet:must,have,need,should,gotta moeten:must,have,need,should mag:may,can,allowed wil:want,wanna wilt:want willen:want wilde:wanted wou:wanted zal:will,shall zullen:will,shall ga:go,going gaat:goes,going,go gaan:go,going ging:went gegaan:gone
kom:come,coming komt:comes,coming,come komen:come,coming kwam:came gekomen:come doe:do,doing doet:does,do,doing doen:do,doing deed:did gedaan:done,did
weet:know,knows weten:know wist:knew denk:think denkt:think,thinks denken:think dacht:thought zie:see ziet:see,sees zien:see zag:saw gezien:seen kijk:look,watch kijken:look,watch
zeg:say,tell zegt:says,say,said zeggen:say,tell zei:said gezegd:said,told vertel:tell vertellen:tell verteld:told vraag:ask,question vragen:ask,questions gevraagd:asked praten:talk praat:talk spreken:speak,talk
geef:give geeft:gives,give geven:give gaf:gave gegeven:given,gave neem:take nemen:take nam:took genomen:taken krijg:get krijgt:get,gets krijgen:get kreeg:got gekregen:got
maak:make maakt:makes,make maken:make maakte:made gemaakt:made vind:find,think,like vindt:finds,think,like vinden:find gevonden:found vond:found zoek:looking,find,search zoeken:look,looking,find,search
laat:let,late laten:let,leave blijf:stay,keep blijven:stay ligt:lies,is staat:stands,is zit:sit,is zitten:sit sta:stand wacht:wait wachten:wait stop:stop help:help helpen:help werk:work,job werkt:works,work werken:work
hou:love,hold,keep houd:hold,keep houden:keep,love houdt:loves,keeps nodig:need,needs begrijp:understand snap:get,understand geloof:believe gelooft:believe hoop:hope hoor:hear horen:hear gehoord:heard luister:listen voel:feel voelt:feels ken:know kent:know,knows
gebeurt:happens,happening gebeurd:happened gebeurde:happened gebeuren:happen betekent:means bedoel:mean bedoelt:mean noem:call heet:name,called heette:named eten:eat,food,dinner drinken:drink slapen:sleep dood:dead,death,died sterven:die stierf:died vermoord:killed,murdered vermoorden:kill moord:murder doden:kill schiet:shoot schieten:shoot
man:man,husband mannen:men,guys vrouw:woman,wife vrouwen:women kind:kid,child kinderen:kids,children jongen:boy jongens:boys,guys meisje:girl meisjes:girls vader:father,dad pap:dad papa:dad,daddy moeder:mother,mom mam:mom mama:mom,mommy broer:brother zus:sister zoon:son dochter:daughter vriend:friend,boyfriend vrienden:friends vriendin:girlfriend,friend mensen:people iemand:someone,somebody,anyone niemand:nobody,one,anyone iedereen:everyone,everybody familie:family
meneer:mr,sir mevrouw:mrs,ma,miss dokter:doctor politie:police,cops agent:officer,cop advocaat:lawyer baas:boss
huis:house,home thuis:home kamer:room deur:door auto:car boot:boat straat:street stad:city,town land:country wereld:world water:water vuur:fire geld:money telefoon:phone boek:book foto:photo,picture naam:name leven:life,live hand:hand handen:hands hoofd:head hart:heart hond:dog arm:arm been:leg oog:eye ogen:eyes school:school plek:place bed:bed wapen:gun,weapon pistool:gun
dag:day,bye dagen:days nacht:night avond:evening,night vanavond:tonight vandaag:today morgen:tomorrow,morning ochtend:morning gisteren:yesterday week:week weken:weeks maand:month maanden:months jaar:year,years uur:hour,hours minuut:minute minuten:minutes tijd:time keer:time,times later:later eerst:first eerste:first laatste:last volgende:next altijd:always soms:sometimes misschien:maybe,perhaps straks:later meteen:right,immediately snel:quick,fast,quickly
goed:good,right,well goede:good beter:better beste:best,dear slecht:bad erg:very,bad heel:very,whole echt:really,real mooi:beautiful,nice,pretty mooie:beautiful,nice leuk:nice,fun,cute lief:sweet,nice groot:big,large grote:big,large klein:small,little kleine:small,little oud:old oude:old nieuw:new nieuwe:new jong:young warm:warm,hot koud:cold ziek:sick bang:afraid,scared blij:happy,glad boos:angry,mad moe:tired gek:crazy vreemd:strange,weird raar:weird,strange duur:expensive klaar:done,ready,finished zeker:sure,certainly precies:exactly genoeg:enough alleen:alone,only samen:together anders:else,different andere:other,another
alles:everything,all alle:all iets:something,anything veel:much,many,lot meer:more minder:less te:too,to twee:two drie:three vier:four vijf:five zes:six zeven:seven acht:eight negen:nine tien:ten twintig:twenty honderd:hundred duizend:thousand miljoen:million half:half
hallo:hello,hi hoi:hi,hey hé:hey bedankt:thanks,thank dank:thank,thanks alsjeblieft:please alstublieft:please sorry:sorry spijt:sorry oké:okay,ok god:god verdomme:damn,goddamn,fuck shit:shit kut:shit,fuck klootzak:asshole,bastard welkom:welcome natuurlijk:course,sure tot:until,see weg:away,gone,road terug:back binnen:inside,in buiten:outside boven:upstairs,above beneden:downstairs,down links:left rechts:right
probleem:problem problemen:problems,trouble idee:idea reden:reason waarheid:truth schuld:fault verhaal:story fout:wrong,mistake verkeerd:wrong zaak:case,business geheim:secret kans:chance geluk:luck,happy hulp:help
"""
WORDS = {a: frozenset(b.split(",")) for a, b in (x.split(":") for x in PAIRS.split())}


@dataclass
class Placed:
    times: list[tuple[float, float]]        # for each line that came in
    made: list[Said] = field(default_factory=list)  # and what became of it: one line, or more
    sure: float = 0.0                       # the part of the lines that are certain of their place
    weakest: float = 0.0                    # the same for the worst stretch
    own: int = 0                            # lines that got their own place, because they were off
    split: int = 0                          # lines that were made into more, because the rest is said later
    along: int = 0                          # lines that went along with their neighbours
    most: float = 0.0                       # the furthest one was moved
    why: list[dict] = field(default_factory=list)       # for the report, for each line: what was done, and for each sentence the likeliest line of the other and its chance

    @property
    def lines(self) -> Said:
        return sorted(x for made in self.made for x in made)

    @property
    def fits(self) -> bool:
        return self.weakest >= FIRM


def shifted(said: Said, sure: float) -> Placed:
    """Only the shift, when there are no words to compare."""
    return Placed([x[:2] for x in said], [[x] for x in said], sure, 1.0, why=[{"what": "shift", "by": 0.0, "likely": []} for _ in said])


def _said(text: str) -> str:
    return re.sub(r"<[^>]*>|\{[^}]*\}|\[[^]]*\]|\([^)]*\)", " ", re.sub(r"\\[Nnh]", " ", text))


def _tokens(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.lower())


def _links(mine: list[set[str]], theirs: list[set[str]], dutch: bool) -> dict[str, set[int]]:
    """For each word the lines of the other one that have a word that means the same, as far as we know."""
    where: dict[str, set[int]] = defaultdict(set)
    for j, said in enumerate(theirs):
        for w in said:
            where[w].add(j)
    starts = defaultdict(list)
    for w in where:
        if len(w) >= 5:
            starts[w[:2]].append(w)
    out = {}
    for w in set().union(*mine):
        like = set(WORDS.get(w, ())) if dutch else set()
        if w in where and w not in FALSE and (len(w) > 2 or w.isdigit()):
            like.add(w)
        if len(w) >= 5 and not like & where.keys():
            like |= {x for x in starts[w[:2]] if SequenceMatcher(None, w, x).ratio() >= .8}
        if lines := set().union(*(where[x] for x in like if x in where)):
            out[w] = lines
    return out


def _bell(x: float, wide: float) -> float:
    return exp(-.5 * (x / wide) ** 2) / wide / sqrt(2 * pi)


def _add(a: float, b: float) -> float:
    if a < b:
        a, b = b, a
    return a if b == NEVER or a - b > 40 else a + log(1 + exp(b - a))


class _Side:
    """What is needed of one subtitle, worked out once."""

    def __init__(self, said: Said):
        self.text = [_said(x[2]) for x in said]
        self.words = [set(_tokens(x)) for x in self.text]
        self.long = [max(2, len(re.sub(r"\W+", "", x))) for x in self.text]
        self.asks = ["?" in x for x in self.text]


def _chances(starts: list[float], also: list[float], later: list[bool], good: Said, a: _Side, b: _Side, links: dict[str, set[int]]) -> list[dict[int, float]]:
    """For each line the chance that it starts together with that line of the other. Of a later sentence in a line the start is only a guess."""
    n, m, theirs = len(starts), len(good), [x[0] for x in good]
    if not n or not m:
        return [{} for _ in starts]
    asking = min(.9, max(.02, sum(b.asks) / m))
    # the way has to be wide enough for where a line is and where it could be as well, also when that is out of order
    first, last = list(accumulate(reversed([min(x) for x in zip(starts, also)]), min))[::-1], list(accumulate(map(max, starts, also), max))
    low = [bisect.bisect_left(theirs, t - REACH) for t in first] + [m]
    high = [bisect.bisect_right(theirs, t + REACH) for t in last] + [m]
    low[0], high[0] = 0, max(high[0], 1)
    for i in range(1, n + 1):
        high[i] = max(high[i], high[i - 1], low[i])
    for i in range(n):              # a piece that only the other one has, has to be passed as well
        high[i] = max(high[i], low[i + 1])
    rare = {w: log(1 - min(.99, len(x) / m)) for w, x in links.items()}

    def words(i: int, k: int, j: int, l: int) -> float:
        total, ours = 0.0, a.words[i] if k == 1 else set().union(*a.words[i:i + k])
        for w in ours:
            if found := links.get(w):
                by_chance = min(.95, 1 - exp(rare[w] * l))
                hit = max(KNOWN, (1 + by_chance) / 2)
                total += log(hit / by_chance) if any(x in found for x in range(j, j + l)) else log((1 - hit) / (1 - by_chance))
        return total

    def worth(i: int, k: int, j: int, l: int) -> float:
        value = log(SHAPES[k, l])
        if not l:
            return value - log(2 * REACH) * k
        if not k:
            return value
        value -= log(2 * REACH) * (k - 1)
        size = log(sum(a.long[i:i + k]) / sum(b.long[j:j + l]))
        value += log(_bell(size + .1, .45) / _bell(size, 1) + .02)
        ours, other = any(a.asks[i:i + k]), any(b.asks[j:j + l])
        by_chance = min(.95, 1 - (1 - asking) ** l)
        value += log((.85 if ours else .15) / (by_chance if ours else 1 - by_chance)) if other else log((.06 if ours else .94) / (by_chance if ours else 1 - by_chance))
        return value + words(i, k, j, l)

    def moment(gap: int, last: int) -> float:
        """A line starts with the other one, or is as far from it as the line before was, or neither."""
        return log((1 - STRAY - SAME) * _bell(gap / 10, LOOSE) + SAME * _bell((gap - last) / 10, LOOSE / 2) + STRAY / (2 * REACH))
    moment = cache(moment)
    # the way is wide enough to pass a long silence, but no line belongs on the other side of it
    near = lambda i, gap, last: abs(gap - last) <= 10 * REACH if later[i] else min(abs(gap), abs(gap - 10 * (also[i] - starts[i]))) <= 10 * REACH
    guess = cache(lambda gap: log((1 - STRAY) * _bell(gap / 10, GUESS) + STRAY / (2 * REACH)))
    # a place is how many of the other lines were passed, and how far off the last line was, in tenths of a second
    front: list[dict[tuple[int, int], float]] = [{} for _ in range(n + 1)]
    steps: list[list] = [[] for _ in range(n + 1)]
    front[0][0, 0] = 0.0
    for i in range(n + 1):
        at: dict[int, dict[int, float]] = defaultdict(dict)
        for (j, last), value in front[i].items():
            at[j][last] = value
        for j in range(low[i] if i else 0, high[i] + 1):
            if not at[j]:
                continue
            most = max(at[j].values())      # only against the same place: passing a long piece of the other one costs a lot, and may be right
            here = [(last, x) for last, x in at[j].items() if x > most - 12]
            for k, l in SHAPES:
                if i + k > n or j + l > m or not low[i + k] <= j + l <= high[i + k]:
                    continue
                value = worth(i, k, j, l)
                gap = round((theirs[j] - starts[i]) * 10) if k and l else None
                for last, x in here:
                    if gap is not None and not near(i, gap, last):
                        continue
                    new = last if gap is None or later[i] else gap
                    more = value + (0.0 if gap is None else guess(gap - last) if later[i] else moment(gap, last))
                    steps[i].append((j, last, k, l, new, more))
                    if k:
                        front[i + k][j + l, new] = _add(front[i + k].get((j + l, new), NEVER), x + more)
                    else:
                        at[j + l][new] = _add(at[j + l].get(new, NEVER), x + more)
        front[i] = {(j, last): x for j, y in at.items() for last, x in y.items()}
    back: list[dict[tuple[int, int], float]] = [{} for _ in range(n + 1)]
    ends = {key: x for key, x in front[n].items() if key[0] == m}
    out: list[dict[int, float]] = [{} for _ in range(n)]
    if not ends:
        return out
    whole = NEVER
    for key, x in ends.items():
        whole, back[n][key] = _add(whole, x), 0.0
    for i in range(n, -1, -1):
        for j, last, k, l, new, value in reversed(steps[i]):
            on = value + back[i + k].get((j + l, new), NEVER)
            back[i][j, last] = _add(back[i].get((j, last), NEVER), on)
            if k and l and (chance := front[i][j, last] + on - whole) > -12:
                out[i][j] = out[i].get(j, 0) + exp(chance)
                for x in range(i + 1, i + k):       # a sentence that is in the same line of the other one isn't said before that line
                    if later[x]:
                        out[x][j] = out[x].get(j, 0) + exp(chance)
    return out


def _from(chances: dict[int, float], good: Said) -> float | None:
    """The latest moment before which it is surely not said."""
    total = 0.0
    for j in sorted(chances, reverse=True):
        total += chances[j]
        if total >= CERTAIN:
            return good[j][0]
    return None


def _apart(said: Said, times: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """A line that was moved doesn't stay on screen together with the next one, unless it did before."""
    out, order = list(times), sorted(range(len(times)), key=times.__getitem__)
    for i, k in zip(order, order[1:]):
        (a, b), after = times[i], times[k][0]
        if b > after and after - a >= .5 and not (said[i][1] > said[k][0] and k > i):
            out[i] = a, after - .04
    return out


def _sentences(text: str) -> list[str]:
    """What can stand by itself: another speaker, or a next sentence. A text with signs for its looks around more than one stays whole."""
    found = [x for x in re.split(r"(?:(?<=[.?!\u2026])|(?<=[.?!\u2026][\"'\u201d\u2019]))(?<!\b[A-Z]\.)(?<!\b[MDSmds][rst]\.)(?<!\bMrs\.)\s+(?=[-\u2013\"'\u2018\u201cA-Z\u00c0-\u00dd])|\n(?=\s*[-\u2013])", text) if x.strip()]
    whole = all(re.search(r"\w", x) and x.count("{") == x.count("}") and len(re.findall(r"<\w", x)) == x.count("</") for x in found)
    return found if whole and "".join("".join(found).split()) == "".join(text.split()) else [text]


def _alone(text: str) -> str:
    """Without the dash when only one speaker is left."""
    return text if re.search(r"\n\s*[-\u2013]", text) else re.sub(r"^((?:<[^>]*>)*)\s*[-\u2013]\s*", r"\1", text)


def _reading(pieces: list[str]) -> float:
    return max(SHORT, len("".join(pieces)) / READ)


def _parted(a: float, b: float, text: str, pieces: list[str], places: list[float | None], until: float) -> Said:
    """One line, or more when a later sentence is surely said later. Places has where each sentence belongs, or nothing. Until is where the next line starts."""
    out, at, first = [], a, 0
    for k in range(1, len(pieces)):
        if places[k] is None or places[k] - at < EARLY:
            continue
        # both have to stay long enough to read, and for that the second can come a little sooner or later than it is said
        soonest, latest = at + _reading(pieces[first:k]) + .04, until - _reading(pieces[k:])
        t = min(max(places[k], soonest), latest)
        if t < soonest or abs(t - places[k]) > GIVE:
            continue
        # the first one goes when it always did, and doesn't wait on screen for the second
        out.append((at, min(t - .04, max(b, at + _reading(pieces[first:k]))), _alone(_joined(text, pieces, first, k))))
        at, first = t, k
    if not out:
        return [(a, b, text)]
    return [*out, (at, max(b, at + _reading(pieces[first:])), _alone(_joined(text, pieces, first, len(pieces))))]


def _joined(text: str, pieces: list[str], first: int, end: int) -> str:
    """These sentences with what stood between them."""
    place, spans = 0, []
    for x in pieces:
        place = text.index(x, place)
        spans.append((place, place := place + len(x)))
    return text[spans[first][0]:spans[end - 1][1]].strip()


def place(said: Said, good: Said, dutch: bool = True, also: dict[int, float] | None = None) -> Placed:
    """Said has its big shift already, and is in order. The words stay as they are. Also has for lines around a jump how
    much further they are when they belong on the other side of it."""
    parts, whose, starts, other = [], [], [], []
    for i, (t, end, text) in enumerate(said):
        found, passed = _sentences(text), 0
        for x in found:
            whose.append(i)
            starts.append(t + (end - t) * passed / max(1, len(text)))
            other.append(starts[-1] + (also or {}).get(i, 0.0))
            parts.append(x)
            passed += len(x) + 1
    later = [k > 0 and whose[k] == whose[k - 1] for k in range(len(whose))]
    a, b = _Side([(0, 0, x) for x in parts]), _Side(good)
    links = _links(a.words, b.words, dutch)
    chances = _chances(starts, other, later, good, a, b, links)
    likely = [max(((chance, j) for j, chance in x.items()), default=(0.0, -1)) for x in chances]
    spots = {k: good[j][0] for k, (chance, j) in enumerate(likely) if chance >= CERTAIN}
    for k in range(len(parts)):
        if later[k] and k not in spots:             # exactly where isn't certain, but from when on it can be
            spots |= {k: t for t in [_from(chances[k], good)] if t is not None}
    sure = {whose[k]: t - said[whose[k]][0] for k, t in spots.items() if not later[k]}
    out, result = [], Placed([], sure=len(sure) / max(1, len(said)))
    known = sorted(sure)
    for i, (t, _, _) in enumerate(said):
        if i in sure:
            by = sure[i] if abs(sure[i]) >= SMALL else 0.0
            result.own += by != 0
        else:
            at = bisect.bisect_left(known, i)
            near = [sure[x] for x in known[max(0, at - 1):at + 1] if abs(said[x][0] - t) < 20]
            by = sum(near) / 2 if 0 < at < len(known) and len(near) == 2 and abs(near[0] - near[1]) < TOGETHER else 0.0
            by = by if abs(by) >= SMALL else 0.0
            result.along += by != 0
        out.append(by)
        result.why.append({"what": "unsure" if not by and i not in sure else "right" if not by else "own" if i in sure else "along", "by": round(by, 2), "likely": []})
    result.most = max(map(abs, out), default=0.0)
    result.times = _apart(said, [(x[0] + by, x[1] + by) for x, by in zip(said, out)])
    size = max(30, -(-len(said) // 6))
    result.weakest = min((sum(i in sure for i in range(at, at + size)) / size for at in range(0, len(said) - size + 1, size)), default=result.sure)
    begins, first = sorted(x[0] for x in result.times), 0
    for i, line in enumerate(said):
        last = first
        while last < len(whose) and whose[last] == i:
            last += 1
        at = bisect.bisect_right(begins, result.times[i][0])
        until = begins[at] - .04 if at < len(begins) else 9e9
        made = _parted(*result.times[i], line[2], parts[first:last], [spots.get(k) for k in range(first, last)], until)
        result.why[i]["likely"] = [[j, round(chance, 3)] for chance, j in likely[first:last]]
        if len(made) > 1:
            result.split += 1
            made[-1] = (made[-1][0], min(made[-1][1], until), made[-1][2])
        result.made.append(made)
        first = last
    return result
