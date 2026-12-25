"""NZB downloads, always over SSL.

nzb.py      reads NZB files
engine.py   connections, queue, integrity check, repair and unpacking
agent.py    runs the engine as its own process (and own user, when boot.py starts it)
client.py   how the web app talks to it
"""
