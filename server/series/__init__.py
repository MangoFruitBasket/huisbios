"""Series, without Sonarr.

names.py     reads release names (rules in patterns.json, taken over from Sonarr)
guide.py     episode data from TVmaze and scene numbering from TheXEM
choose.py    decides which release is wanted and which is best
files.py     finds, imports, names and replaces episode files, never deleting outright
subs.py      finds the subtitles that a download has in a folder of their own
tracks.py    reads which subtitles are in and beside an episode file
lines.py     reads when each line of a subtitle is on screen
align.py     gives a subtitle the timing of another one, and tests how well that goes
match.py     the second step of that: which line is the translation of which, so that each gets its own place
numbering.py tells whether Sonarr numbers the episodes in the same way
engine.py    the library itself, as an alternative to the Sonarr connector
"""
