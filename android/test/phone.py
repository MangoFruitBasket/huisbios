"""The app on an emulator, against the real server with stand-ins behind it. Run from the main folder:

    python android/test/phone.py path/to/app-tryout.apk       (built with -Pthuisbios.server=http://10.0.2.2:28701)

Leaves screenshots in the folder `screens`. Notifications really go through Google, so the emulator needs an image with Google's services.
"""
import base64
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import httpx
import websocket

APP, PW = "nl.thuisbios.app", "correct horse battery"
OWNER, FRIENDS = "http://127.0.0.1:28700", "http://127.0.0.1:28701"
screens = Path("screens")
screens.mkdir(exist_ok=True)


def adb(*args, **kw):
    return subprocess.run(["adb", *args], capture_output=True, timeout=60, **kw).stdout


def shell(cmd):
    return adb("shell", cmd).decode(errors="replace")


def shot(name):
    (screens / f"{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def until(what, check, seconds=40):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if r := check():
                print("ok  ", what, flush=True)
                return r
        except (OSError, LookupError, ValueError, TypeError, AttributeError, websocket.WebSocketException):      # not there yet
            pass
        time.sleep(1)
    shot("failed")
    print(shell("logcat -d | grep -E 'Thuisbios|UP-|AndroidRuntime|chromium' | tail -40"))
    print(shell("dumpsys window | grep -E 'mCurrentFocus|mFocusedApp|mInputShown'; dumpsys input_method | grep mInputShown"))
    print(re.findall(r'(?:text|content-desc)="([^"]+)"', screen())[:60])
    sys.exit(f"FAILED: {what}")


def js(port, code):
    """Runs code in the page on this port of the server."""
    name = f"webview_devtools_remote_{shell('pidof ' + APP).split()[0]}"       # other apps can have pages too
    adb("forward", "tcp:9333", "localabstract:" + name)
    pages = json.load(urllib.request.urlopen("http://127.0.0.1:9333/json", timeout=10))
    page = [p for p in pages if f":{port}" in p["url"]][0]
    w = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=20, suppress_origin=True)
    w.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params":
                       {"expression": code, "awaitPromise": True, "returnByValue": True, "userGesture": True}}))
    while (m := json.loads(w.recv())).get("id") != 1:
        pass
    w.close()
    return m["result"]["result"].get("value")


def screen():
    shell("uiautomator dump /sdcard/u.xml")
    return shell("cat /sdcard/u.xml")


def on_admin():
    """Which of the two pages the app shows."""
    return bool(re.search(r"WebView\{\w+ V\S* .*:id/admin_page", shell(f"dumpsys activity {APP}")))


def tap(text):
    x1, y1, x2, y2 = map(int, re.search(rf'text="{text}"[^>]*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', screen()).groups())
    shell(f"input tap {(x1 + x2) // 2} {(y1 + y2) // 2}")


def login(port, name):
    until(f"login page on {port}", lambda: js(port, "!!document.querySelector('.gate form')"))
    js(port, f"""(() => {{ const [n, p] = document.querySelectorAll('.gate input'); n.value = {name!r}; p.value = {PW!r};
                 document.querySelector('.gate form').requestSubmit(); }})()""")


def calm():
    """Closes such a window when it is there anyway."""
    if "Not Responding" in shell("dumpsys window | grep mCurrentFocus"):
        tap("Wait")
        time.sleep(2)


def notified(text):
    return lambda: text in shell("dumpsys notification --noredact | grep -E 'android.(title|text)='")


def main():
    folder = tempfile.mkdtemp()
    env = os.environ | {"CONFIG_DIR": folder, "OWNER_PORT": "28700", "FRIENDS_PORT": "28701", "DOWNLOADS": tempfile.mkdtemp(), "IP_CHECK": "", "APP_FILE": folder + "/app.bin"}
    procs = [subprocess.Popen([sys.executable, "-m", m], env=env) for m in ("tests.fakes", "server")]
    try:
        run(folder)
    finally:
        for p in procs:
            p.terminate()
        if os.environ.get("SHOW_SCREENS"):          # small, in the log
            for f in sorted(screens.glob("*.png")):
                small = base64.b64encode(subprocess.run(["convert", str(f), "-resize", "720x", "-quality", "82", "jpg:-"], capture_output=True).stdout).decode()
                for i in range(0, len(small), 20000):
                    print("PART", f.stem, small[i:i + 20000])


def run(folder):
    until("server", lambda: urllib.request.urlopen(FRIENDS + "/healthz"))
    who = lambda base: httpx.Client(base_url=base, headers={"x-app": "huisbios"}, timeout=30)
    owner = who(OWNER)

    def ok(r):
        assert r.status_code == 200, r.text
        return r.json()
    ok(owner.post("/api/setup", json={"name": "Boss", "password": PW}))
    for role, engine, port in (("series", "sonarr", 18989), ("film", "radarr", 17878)):
        ok(owner.put(f"/api/connections/{role}", json={"engine": engine, "url": f"http://127.0.0.1:{port}", "api_key": "test-key"}))
    people = {}
    for name in ("Sieb", "Anna"):
        people[name] = who(FRIENDS)
        ok(people[name].post("/api/join", json={"code": ok(owner.post("/api/friends/invite", json={}))["code"], "name": name, "password": PW}))
    ok(owner.put("/api/friends/admin", json={"urls": ["http://10.0.2.2:28700"]}))
    sieb = next(p["id"] for p in ok(owner.get("/api/friends"))["people"] if p["name"] == "Sieb")
    ok(owner.put(f"/api/friends/{sieb}", json={"admin": True}))

    # a computer that is busy starting up gives "isn't responding" windows of Android itself, which catch the taps
    shell("settings put global hide_error_dialogs 1; settings put global show_first_crash_dialog 0; am broadcast -a android.intent.action.CLOSE_SYSTEM_DIALOGS")
    print(adb("install", "-r", sys.argv[1]).decode())
    start = f"am start -W -n {APP}/.MainActivity"
    shell(start)

    until("asks for notifications before the login", lambda: "GrantPermissionsActivity" in shell("dumpsys window | grep mCurrentFocus"))
    shot("0-first")
    until("allowed", lambda: tap("Allow") or True)
    until("the app is in front", lambda: APP + "/" in shell("dumpsys window | grep mCurrentFocus"))

    login(28701, "Anna")
    until("Anna is in", lambda: js(28701, "!!document.querySelector('.posters')"))
    for ref in ok(people["Anna"].get("/api/search?q=tide"))["items"][:2]:
        people["Anna"].post("/api/requests", json={"kind": ref["kind"], "ref": ref["ref"], "scope": "all"})
    subprocess.run([sys.executable, "tools/pack_app.py", sys.argv[2], folder + "/code", folder + "/app.bin"], check=True)
    ok(owner.put("/api/friends/app", json={"code": Path(folder + "/code").read_text()}))
    shell("input keyevent HOME"); time.sleep(3); shell(start)
    offer = "Version 1.5 is ready. Tap to update."
    until("offered", lambda: offer in screen())
    js(28701, "location.reload()"); time.sleep(6)
    shot("u1-bar")
    tap(offer); time.sleep(1.5); shot("u2-allow-toast")
    until("settings", lambda: 'Allow from this source' in screen())
    time.sleep(3); shot("u2-allow"); tap("Allow from this source"); time.sleep(1.5); shot("u3-allowed")
    if APP + "/" not in shell("dumpsys window | grep mCurrentFocus"): print("focus", shell("dumpsys window | grep mCurrentFocus"))
    shell("input keyevent BACK"); time.sleep(3)
    if APP + "/" not in shell("dumpsys window | grep mCurrentFocus"): print("app was closed"); shell(start)
    for n in range(12):
        shot(f"u4-{n:02}"); time.sleep(1.5)
        if "versionName=1.5" in shell(f"dumpsys package {APP}"): break
        if n > 4 and 'text="Update"' in screen(): shot("u5-confirm"); tap("Update")
    until("installed", lambda: "versionName=1.5" in shell(f"dumpsys package {APP}"), 90)
    time.sleep(3); shot("u6-after"); shell(start); time.sleep(8); shot("u7-again")


main()
