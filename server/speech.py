"""Finds when somebody speaks in the sound of a video, and tries whether the timing of a subtitle can be checked with that.

Listening runs as a program of its own (python -m server.speech video): the libraries take memory that is given back when
it ends, a broken file can only take that program down, and it steps aside for Plex. It only reads the one file. The voice
is recognised by Silero VAD (silero_vad.onnx beside this file, MIT license).
"""
from __future__ import annotations

import asyncio
import bisect
import json
import os
import re
import sys
import time
from pathlib import Path
from statistics import median

from .series import align

RATE = 16000
CHUNK, BEFORE = 512, 64     # samples that the model takes, and those from before that go with them
ON, OFF = .5, .35           # from this chance on somebody speaks, until it drops below the second
SHORTEST, PAUSE, PAD = .25, .1, .03
GAP = .1                    # seconds between what the file says and what was counted that are silence or overlap
LONGEST = 45 * 60           # seconds that it may take
FORMATS = {".mkv": "matroska", ".webm": "matroska", ".mp4": "mp4", ".m4v": "mp4", ".mov": "mp4"}
MODEL = Path(__file__).with_name("silero_vad.onnx")
# Speech is found less exactly than lines of a subtitle, above all under loud sound, so it has a matching of its own.
STEP = .1                   # seconds in which the sound and the shifts are counted
FAR, NEAR = 120, .4         # seconds that a subtitle can be off, and what still counts as the same moment
LINGER = 1.0                # how far the end of a line can be from the end of what is said
ONSET = .5                  # what speech starting with the line is worth, against speech during all of it
JUMP, AROUND = 12, (6, 18)  # how many lines a new shift halfway has to explain better; the two others have to agree
# Fit is how much more somebody speaks during a line than usual, with the starts: 0 is chance. Invented films gave the
# lines of something else up to .2 and right ones from .1, so it is not enough alone. Steady is which part of the lines
# stays put with the other two prices: the lines of something else move, and so do those that are placed by guessing.
FITS, STEADY = .12, .9

Pieces = list[tuple[float, float]]


class Deaf(Exception):
    """The sound can't be listened to. It says why in one word: silent, broken or slow."""


def pieces(chances) -> Pieces:
    """From the chance of speech in each small piece of sound, when somebody speaks."""
    step, out, start, quiet = CHUNK / RATE, [], None, None
    for i, p in enumerate(chances):
        t = i * step
        if p >= ON:
            start, quiet = t if start is None else start, None
        elif start is not None and p < OFF:
            quiet = t if quiet is None else quiet
            if t + step - quiet >= PAUSE:
                out.append((start, quiet))
                start = quiet = None
    if start is not None:
        out.append((start, len(chances) * step if quiet is None else quiet))
    return [(round(max(0, a - PAD), 3), round(b + PAD, 3)) for a, b in out if b - a >= SHORTEST]


def _hear(video: Path, going) -> dict:
    """When somebody speaks, how long the video is, which sound was listened to and where the time went."""
    import av
    import numpy as np
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    options.log_severity_level = 3
    model = ort.InferenceSession(str(MODEL), options, providers=["CPUExecutionProvider"])
    state, before, rate = np.zeros((2, 1, 128), np.float32), np.zeros(BEFORE, np.float32), np.array(RATE, np.int64)
    left, chances = np.zeros(0, np.float32), []
    spent = {"reading": 0.0, "recognising": 0.0}

    def feed(samples) -> None:
        nonlocal state, before, left
        started = time.monotonic()
        left = np.concatenate((left, samples.astype(np.float32)))
        whole = len(left) // CHUNK * CHUNK
        for chunk in left[:whole].reshape(-1, CHUNK):
            out, state = model.run(None, {"input": np.concatenate((before, chunk))[None], "state": state, "sr": rate})
            chances.append(float(out[0][0]))
            before = chunk[-BEFORE:]
        left = left[whole:]
        spent["recognising"] += time.monotonic() - started

    def timed(packets):
        while True:
            started = time.monotonic()
            packet = next(packets, None)
            spent["reading"] += time.monotonic() - started
            if packet is None:
                return
            yield packet

    # some sound (TrueHD) comes in more than a thousand tiny frames a second: they are handled a second at a time
    held, split, down, shape = None, None, None, None

    def hand_on() -> None:
        if held is None or not held.samples:
            return
        for part in split.resample(held.read()):
            names = [x.name for x in part.layout.channels]
            data = part.to_ndarray()
            # with surround the talking is in the middle speaker, and most music isn't
            one = data[names.index("FC")] if "FC" in names and len(names) > 2 else data.mean(axis=0)
            mono = av.AudioFrame.from_ndarray(np.ascontiguousarray(one[None], np.float32), format="fltp", layout="mono")
            mono.sample_rate = part.sample_rate
            for out in down.resample(mono):
                feed(out.to_ndarray()[0])

    # only this file: nothing in it can make it open an address or another file
    with av.open(str(video), format=FORMATS.get(video.suffix.lower(), "matroska"), options={"protocol_whitelist": "file"}) as box:
        streams = list(box.streams.audio)
        if not streams:
            raise Deaf("silent")
        # not a commentary or a description for the blind, when there is another one
        stream = min(streams, key=lambda x: bool(re.search(r"comment|descri|visual", x.metadata.get("title", ""), re.I)))
        length = (box.duration or 0) / av.time_base
        due, told, broken = 0.0, time.monotonic(), 0
        for packet in timed(box.demux(stream)):
            try:
                frames = packet.decode()
            except av.FFmpegError:
                broken += 1
                if broken > 1000:
                    raise Deaf("broken") from None
                continue
            for frame in frames:
                long = frame.samples / frame.sample_rate
                at = due if frame.time is None else frame.time
                if at - due > 600:
                    raise Deaf("broken")
                if at - due > GAP:          # a hole, or sound that starts later than the picture
                    hand_on()
                    feed(np.zeros(int((at - due) * RATE), np.float32))
                elif due - at > GAP:
                    continue
                else:
                    at = due
                due = at + long
                if shape != (frame.format.name, frame.layout.name, frame.sample_rate):
                    hand_on()
                    shape = (frame.format.name, frame.layout.name, frame.sample_rate)
                    split, down = av.AudioResampler(format="fltp"), av.AudioResampler(format="flt", layout="mono", rate=RATE)
                    held = av.AudioFifo()
                frame.pts = None            # the times are counted here
                held.write(frame)
                if held.samples >= frame.sample_rate:
                    hand_on()
                if length and time.monotonic() - told > 2:
                    told = time.monotonic()
                    going(min(1.0, due / length))
        hand_on()
        title = " ".join(x for x in (stream.metadata.get("language", ""), stream.codec_context.name, stream.codec_context.layout.name) if x)
    if not chances:
        raise Deaf("broken")
    # the chance of speech in each tenth of a second, as a digit: for looking afterwards at what was heard
    each = int(.1 * RATE / CHUNK) or 1
    heard = "".join(str(min(9, int(10 * max(chances[int(i):int(i) + each])))) for i in np.arange(0, len(chances), .1 * RATE / CHUNK))
    return {"speech": pieces(chances), "length": max(length, len(chances) * CHUNK / RATE), "track": title, "heard": heard,
            "reading": round(spent["reading"], 1), "recognising": round(spent["recognising"], 1), "size": video.stat().st_size}


async def listen(video: Path, going=lambda part: None) -> dict:
    """Starts the program that listens. Gives speech (when), length (seconds of the video), track, heard,
    and took, reading and recognising (seconds that it needed)."""
    env = os.environ | {"ORT_DISABLE_TELEMETRY": "1"}           # the library would otherwise tell Microsoft that it is used
    process = await asyncio.create_subprocess_exec(sys.executable, "-m", "server.speech", str(video), env=env, cwd=Path(__file__).parent.parent, stdout=asyncio.subprocess.PIPE, limit=1 << 24)
    found = None
    try:
        async with asyncio.timeout(LONGEST):
            async for line in process.stdout:
                said = json.loads(line)
                if "done" in said:
                    going(said["done"])
                else:
                    found = said
            await process.wait()
    except TimeoutError:
        raise Deaf("slow") from None
    except ValueError:
        raise Deaf("broken") from None
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if not found or "error" in found:
        raise Deaf((found or {}).get("error", "broken"))
    return found | {"speech": [tuple(x) for x in found["speech"]]}


def covered(lines: align.Lines, speech: Pieces) -> float:
    """Which part of the time that lines are on screen somebody speaks."""
    total = both = 0.0
    i = 0
    for a, b in sorted(lines):
        total += b - a
        while i < len(speech) and speech[i][1] <= a:
            i += 1
        j = i
        while j < len(speech) and speech[j][0] < b:
            both += max(0.0, min(b, speech[j][1]) - max(a, speech[j][0]))
            j += 1
    return both / total if total else 0.0


def _fit(lines: align.Lines, speech: Pieces, length: float, jumps: tuple[float, ...]) -> list[tuple[float, float, list[float]]]:
    """For each price of changing the shift halfway: how well the lines fit, the speed, and the shift of every line.

    Every shift is tried for every line: how much of the line has somebody speaking, more than usual, and whether
    speech starts where the line starts. align.align only tries the shifts that stand out in some part, and where
    speech is hard to hear the right one doesn't, so that part kept the shift of the rest."""
    import numpy as np

    size = int(length / STEP) + 1
    talk, begins = np.zeros(size), np.zeros(size)
    near = int(NEAR / STEP)
    for a, b in speech:
        talk[int(a / STEP):int(b / STEP) + 1] = 1
        i = round(a / STEP)
        for k in range(-near + 1, near):
            if 0 <= i + k < size:
                begins[i + k] = max(begins[i + k], 1 - abs(k) / near)
    # nothing is known outside the video, which counts as usual
    far = int(FAR / STEP)
    pad = far + size + int(max(b for _, b in lines) * max(align.SPEEDS) / STEP)
    sums = np.concatenate(([0.0], np.cumsum(np.pad(talk - talk.mean(), pad))))
    starts = np.pad(begins - begins.mean(), pad)
    shifts = np.arange(-far, far + 1)
    times = np.array(lines)
    best = [None] * len(jumps)
    for speed in align.SPEEDS:
        first = np.rint(times[:, 0] * speed / STEP).astype(int)
        last = np.maximum(np.rint(times[:, 1] * speed / STEP).astype(int), first + 1)
        at = first[:, None] + shifts + pad
        worth = ((sums[last[:, None] + shifts + pad] - sums[at]) / (last - first)[:, None] + ONSET * starts[at]).astype(np.float32)
        price = np.array(jumps, np.float32)[:, None]
        total = np.repeat(worth[:1], len(jumps), axis=0)
        tops, jumped = np.zeros((len(lines), len(jumps)), np.int32), np.zeros((len(lines), len(jumps), len(shifts)), bool)
        for i in range(1, len(lines)):
            tops[i] = total.argmax(axis=1)
            floor = total.max(axis=1, keepdims=True) - price
            jumped[i] = total < floor
            total = np.maximum(total, floor) + worth[i]
        for n in range(len(jumps)):
            score = float(total[n].max())
            if best[n] and best[n][0] >= score:
                continue
            shift, path = int(total[n].argmax()), [0] * len(lines)
            for i in range(len(lines) - 1, -1, -1):
                path[i] = shift
                if jumped[i, n, shift]:
                    shift = int(tops[i, n])
            fit = float(worth[np.arange(len(lines)), path].mean())
            best[n] = score, fit, speed, [(x - far) * STEP for x in path]
    return [x[1:] for x in best]


def _moved(lines: align.Lines, speech: Pieces, speed: float, path: list[float]) -> align.Lines:
    """The lines with their shifts, each stretch with one shift set exactly: halfway between where the starts of the lines
    meet the starts of speech and where their ends meet its ends. A subtitle can show up before anybody speaks, or stay
    after: on one film every line came half a second early and ended with the speech."""
    starts, ends = [a for a, _ in speech], [b for _, b in speech]
    out, i = [], 0
    while i < len(lines):
        j = next((j for j in range(i, len(lines)) if path[j] != path[i]), len(lines))
        shift = path[i]
        for _ in range(3):
            near = [g for a, _ in lines[i:j] if abs(g := align._gap(starts, a * speed + shift)) < NEAR]
            shift += median(near) if near else 0
        late = [g for _, b in lines[i:j] if abs(g := align._gap(ends, b * speed + shift)) < LINGER]
        shift += median(late) / 2 if late else 0
        out += [(a * speed + shift, b * speed + shift) for a, b in lines[i:j]]
        i = j
    return out


def match(lines: align.Lines, speech: Pieces, length: float) -> tuple[align.Lines, dict]:
    """Moves the lines to the speech, and says whether that can be trusted: they have to fit clearly better than by
    chance, and it has to come out the same when changing the shift halfway is made cheaper or dearer."""
    usual = min(.95, sum(b - a for a, b in speech) / length) if length else 0.0
    if len(lines) < 20 or len(speech) < 20:
        return lines, {"sure": False, "fit": 0, "steady": 0, "parts": 0, "on_speech": 0, "by_chance": round(usual, 2)}
    (fit, speed, path), *others = _fit(lines, speech, length, (JUMP, *AROUND))
    moved = _moved(lines, speech, speed, path)
    steady = min(sum(abs(x[0] - y[0]) <= .5 for x, y in zip(moved, _moved(lines, speech, s, p))) / len(lines) for _, s, p in others)
    parts = 1 + sum(a != b for a, b in zip(path, path[1:]))
    return moved, {"sure": bool(fit >= FITS and steady >= STEADY), "fit": round(fit, 3), "steady": round(steady, 3), "parts": parts, "speed": round(speed, 4),
                   "on_speech": round(covered(moved, speech), 2), "by_chance": round(usual, 2)}


def lined_up(said: align.Lines, spoken: align.Lines, speech: Pieces, length: float) -> tuple[align.Lines, dict]:
    """All lines of a subtitle moved to the speech. Only those that somebody says are matched with it: one that describes a
    sound goes along with the one before. off is what nearly all of them are moved by at most."""
    moved, about = match(spoken, speech, length)
    if "speed" not in about:                    # too little to compare
        return said, about | {"off": 0.0}
    speed = about["speed"]
    starts = [a for a, _ in spoken]
    by = [now[0] - was[0] * speed for was, now in zip(spoken, moved)]
    shift = lambda t: by[max(0, bisect.bisect_right(starts, t) - 1)]
    off = sorted(abs(now[0] - was[0]) for was, now in zip(spoken, moved))
    return [(a * speed + shift(a), b * speed + shift(a)) for a, b in said], about | {"off": round(off[int(len(off) * .95)], 2)}


def trial(lines: align.Lines, speech: Pieces, length: float, others: list[tuple[str, align.Lines]]) -> list[dict]:
    """Lines that are known to be right: as they are, broken on purpose, and those of something else. Good is which part of
    them ends up within half a second of where they belong. Others have the name of what they are from, empty for the same lines
    from back to front."""
    def row(what: str, broken: list) -> dict:
        kept = [(was, now) for was, now in zip(lines, broken) if now]
        moved, about = match([now for _, now in kept], speech, length)
        off = sorted(abs(x[0] - was[0]) for (was, _), x in zip(kept, moved))
        good = round(100 * sum(round(x, 2) <= .5 for x in off) / len(off))         # half a second and a rounding error is half a second
        return {"what": what, "kind": "own", "good": good, "off": round(median(off), 2), "passed": about["sure"] and good >= 90} | about
    out = [row(name, damage(lines)) for name, damage in align.DAMAGE.items()]
    end = max(b for _, b in lines)
    for name, other in [("", sorted((end - b, end - a) for a, b in lines)), *others]:
        about = match(other, speech, length)[1]
        out.append({"what": name, "kind": "other", "passed": not about["sure"]} | about)
    return out


def main() -> None:
    def say(**what) -> None:
        print(json.dumps(what), flush=True)
    try:
        os.nice(10)
    except OSError:
        pass
    started = time.monotonic()
    try:
        found = _hear(Path(sys.argv[1]), lambda part: say(done=round(part, 3)))
    except Deaf as e:
        say(error=e.args[0])
    except Exception as e:          # of a library, about a file that is not what it says
        print(f"speech: {type(e).__name__}: {e}", file=sys.stderr)
        say(error="broken")
    else:
        say(**found | {"length": round(found["length"], 1), "took": round(time.monotonic() - started, 1)})


if __name__ == "__main__":
    main()
