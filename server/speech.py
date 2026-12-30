"""Finds when somebody speaks in the sound of a video, and tries whether the timing of a subtitle can be checked with that.

Listening runs as a program of its own (python -m server.speech video): the libraries take memory that is given back when
it ends, a broken file can only take that program down, and it steps aside for Plex. It only reads the one file. The voice
is recognised by Silero VAD (silero_vad.onnx beside this file, MIT license).
"""
from __future__ import annotations

import asyncio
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
# Speech is found less exactly than lines of a subtitle, above all under loud sound, so it has limits of its own.
# Lift is how much more often somebody speaks while a line is on screen than at any moment: 0 is chance, 1 is always. The
# lines of something else reached .3 on invented timings, the right ones .5 under computer speech in noise. First guesses:
# the test is there to find the right ones on real films.
SCORE, WEAKEST, LIFT = .17, .08, .35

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


def _hear(video: Path, going) -> tuple[Pieces, float, str]:
    """When somebody speaks, how long the video is, and which sound was listened to."""
    import av
    import numpy as np
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    options.log_severity_level = 3
    model = ort.InferenceSession(str(MODEL), options, providers=["CPUExecutionProvider"])
    state, before, rate = np.zeros((2, 1, 128), np.float32), np.zeros(BEFORE, np.float32), np.array(RATE, np.int64)
    left, chances = np.zeros(0, np.float32), []

    def feed(samples) -> None:
        nonlocal state, before, left
        left = np.concatenate((left, samples.astype(np.float32)))
        whole = len(left) // CHUNK * CHUNK
        for chunk in left[:whole].reshape(-1, CHUNK):
            out, state = model.run(None, {"input": np.concatenate((before, chunk))[None], "state": state, "sr": rate})
            chances.append(float(out[0][0]))
            before = chunk[-BEFORE:]
        left = left[whole:]

    # only this file: nothing in it can make it open an address or another file
    with av.open(str(video), format=FORMATS.get(video.suffix.lower(), "matroska"), options={"protocol_whitelist": "file"}) as box:
        streams = list(box.streams.audio)
        if not streams:
            raise Deaf("silent")
        # not a commentary or a description for the blind, when there is another one
        stream = min(streams, key=lambda x: bool(re.search(r"comment|descri|visual", x.metadata.get("title", ""), re.I)))
        length = (box.duration or 0) / av.time_base
        split, down, shape = None, None, None
        due, told, broken = 0.0, time.monotonic(), 0
        for packet in box.demux(stream):
            try:
                frames = packet.decode()
            except av.FFmpegError:
                broken += 1
                if broken > 1000:
                    raise Deaf("broken") from None
                continue
            for frame in frames:
                if shape != (frame.format.name, frame.layout.name, frame.sample_rate):
                    shape = (frame.format.name, frame.layout.name, frame.sample_rate)
                    split, down = av.AudioResampler(format="fltp"), av.AudioResampler(format="flt", layout="mono", rate=RATE)
                long = frame.samples / frame.sample_rate
                at = due if frame.time is None else frame.time
                if at - due > 600:
                    raise Deaf("broken")
                if at - due > GAP:          # a hole, or sound that starts later than the picture
                    feed(np.zeros(int((at - due) * RATE), np.float32))
                elif due - at > GAP:
                    continue
                else:
                    at = due
                due = at + long
                for part in split.resample(frame):
                    names = [x.name for x in part.layout.channels]
                    data = part.to_ndarray()
                    # with surround the talking is in the middle speaker, and most music isn't
                    one = data[names.index("FC")] if "FC" in names and len(names) > 2 else data.mean(axis=0)
                    mono = av.AudioFrame.from_ndarray(np.ascontiguousarray(one[None], np.float32), format="fltp", layout="mono")
                    mono.sample_rate = part.sample_rate
                    for out in down.resample(mono):
                        feed(out.to_ndarray()[0])
                if length and time.monotonic() - told > 2:
                    told = time.monotonic()
                    going(min(1.0, due / length))
        title = " ".join(x for x in (stream.metadata.get("language", ""), stream.codec_context.name, stream.codec_context.layout.name) if x)
    if not chances:
        raise Deaf("broken")
    return pieces(chances), max(length, len(chances) * CHUNK / RATE), title


async def listen(video: Path, going=lambda part: None) -> dict:
    """Starts the program that listens. Gives speech (when), length and seconds (of the video), took and track."""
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


def match(lines: align.Lines, speech: Pieces, length: float) -> tuple[align.Lines, dict]:
    """Moves the lines to the speech, and says whether that can be trusted."""
    fit = align.align(lines, speech)
    moved = fit.apply(lines) if fit else lines
    usual = min(.95, sum(b - a for a, b in speech) / length) if length else 0.0
    on = covered(moved, speech)
    lift = (on - usual) / (1 - usual)
    return moved, {"sure": bool(fit and fit.score >= SCORE and fit.weakest >= WEAKEST and lift >= LIFT), "score": round(fit.score, 2) if fit else 0, "weakest": round(fit.weakest, 2) if fit else 0,
                   "on_speech": round(on, 2), "by_chance": round(usual, 2)}


def trial(lines: align.Lines, speech: Pieces, length: float, others: list[tuple[str, align.Lines]]) -> list[dict]:
    """Lines that are known to be right: as they are, broken on purpose, and those of something else. Good is which part of
    them ends up within half a second of where they belong. Others have the name of what they are from, empty for the same lines
    from back to front."""
    def row(what: str, broken: list) -> dict:
        kept = [(was, now) for was, now in zip(lines, broken) if now]
        moved, about = match([now for _, now in kept], speech, length)
        off = sorted(abs(x[0] - was[0]) for (was, _), x in zip(kept, moved))
        good = round(100 * sum(x <= .5 for x in off) / len(off))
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
        speech, length, track = _hear(Path(sys.argv[1]), lambda part: say(done=round(part, 3)))
    except Deaf as e:
        say(error=e.args[0])
    except Exception as e:          # of a library, about a file that is not what it says
        print(f"speech: {type(e).__name__}: {e}", file=sys.stderr)
        say(error="broken")
    else:
        say(speech=speech, length=round(length, 1), took=round(time.monotonic() - started, 1), track=track)


if __name__ == "__main__":
    main()
