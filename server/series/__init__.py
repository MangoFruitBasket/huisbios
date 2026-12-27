"""Series, without Sonarr.

names.py     reads release names (rules in patterns.json, taken over from Sonarr)
guide.py     episode data from TVmaze and scene numbering from TheXEM
choose.py    decides which release is wanted and which is best
files.py     finds, imports, names and replaces episode files, never deleting outright
tracks.py    reads which subtitles are in and beside an episode file
engine.py    the library itself, as an alternative to the Sonarr connector
"""
