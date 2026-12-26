"""Puts a signed Android app in the server, encrypted, so phones can update from it.

    python tools/pack_app.py android/app/build/outputs/apk/release /path/to/update-code.txt [server/app.bin]

Makes the code when that file doesn't exist yet. Keep it out of this folder, next to the signing key.
"""
import json
import os
import sys
from base64 import urlsafe_b64encode
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from server.phoneapp import lock, unlock  # noqa: E402

folder, code = Path(sys.argv[1]), Path(sys.argv[2])
to = Path(sys.argv[3] if len(sys.argv) > 3 else Path(__file__).parent.parent / "server/app.bin")
if not code.exists():
    code.write_text(urlsafe_b64encode(os.urandom(32)).decode().rstrip("="))
made = json.loads((folder / "output-metadata.json").read_text())["elements"][0]
about = {"code": made["versionCode"], "name": made["versionName"]}
data = lock(about, (folder / made["outputFile"]).read_bytes(), code.read_text())
assert unlock(data, code.read_text())[0] == about
to.write_bytes(data)
print(f"{to}: version {about['name']} ({about['code']}), {len(data)} bytes")
