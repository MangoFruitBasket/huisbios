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
                small = subprocess.run(["convert", str(f), "-resize", "400x", "-quality", "55", "jpg:-"], capture_output=True).stdout
                print("SCREEN", f.stem, base64.b64encode(small).decode())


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

    # an invitation: the app is one of the choices for the link, and shows the sign-up, also when it was open already
    code = lambda: ok(owner.post("/api/friends/invite", json={}))["code"]
    shell(f"pm set-app-links --package {APP} 1 thuisbios.example.com")       # what Android does by itself once the server confirms it
    shell("input keyevent HOME")
    time.sleep(2)
    print(shell("am start -a android.intent.action.VIEW -c android.intent.category.BROWSABLE -d 'https://thuisbios.example.com/#invite=x'"))
    until("a tapped link goes to the app", lambda: APP + "/" in shell("dumpsys window | grep mCurrentFocus"))
    tapped = lambda c: shell(f"am start -W -n {APP}/.MainActivity -a android.intent.action.VIEW -d '{FRIENDS.replace('127.0.0.1', '10.0.2.2')}/#invite={c}'")
    signup = lambda c: lambda: js(28701, "location.hash") == f"#invite={c}" and js(28701, "document.querySelector('.gate input[type=password]').autocomplete") == "new-password"
    first, second = code(), code()
    tapped(first)
    until("an invitation opens the sign-up", signup(first))
    shell(f"am force-stop {APP}")
    tapped(second)
    until("also when the app was closed", signup(second))
    shot("0-invitation")
    js(28701, f"""(() => {{ const [n, p] = document.querySelectorAll('.gate input'); n.value = 'Bea'; p.value = {PW!r};
                  document.querySelector('.gate form').requestSubmit(); }})()""")
    assert 'content-desc="Thuisbios"' in screen(), "no header"
    until("the account is made in the app", lambda: js(28701, "document.querySelector('header button').textContent").endswith("(Bea)"))
    tapped(first)
    until("who is logged in already is told so", lambda: "logged in as Bea" in js(28701, "document.querySelector('.toast').textContent"))
    assert js(28701, "getComputedStyle(document.querySelector('header .logo')).display") == "none", "two headers"
    js(28701, "document.querySelector('header button').click()")

    # a friend: only the friends part
    login(28701, "Anna")
    until("Anna is in", lambda: js(28701, "!!document.querySelector('.find input')"))
    time.sleep(8)
    assert not on_admin(), "a friend sees the admin part"
    shot("1-friend")
    js(28701, "document.querySelector('.posters button').click()")
    until("a window is open", lambda: js(28701, "!!document.querySelector('dialog')"))
    calm()
    shell("input keyevent BACK")
    until("back closes the window", lambda: not js(28701, "!!document.querySelector('dialog')"))
    js(28701, "document.querySelector('header button').click()")

    # the owner
    login(28701, "Sieb")
    until("an admin gets the admin part without asking", on_admin)
    calm()
    login(28700, "Boss")
    until("the admin part works", lambda: js(28700, "!!document.querySelector('nav')"))
    time.sleep(3)
    shot("3-admin")

    # back from another app and straight on: nothing may be refused while the app looks for home
    shell("input keyevent HOME")
    time.sleep(3)
    shell(start)
    answers = until("the page can ask again", lambda: js(28700, "Promise.all([1,2,3].map(() => fetch('/api/state').then(r => r.status)))"))
    assert answers == [200] * 3, answers

    # notifications, through Google
    db = sqlite3.connect(f"file:{folder}/huisbios.db?mode=ro", uri=True)
    until("this phone is known", lambda: db.execute("SELECT 1 FROM phones").fetchone(), 90)
    ok(people["Anna"].post("/api/requests", json={"kind": "film", "ref": "tmdb:601"}))
    until("notification: new request", notified("Anna asks for"), 90)
    ok(people["Sieb"].post("/api/requests", json={"kind": "film", "ref": "tmdb:602"}))
    ok(owner.post(f"/api/requests/{ok(owner.get('/api/requests'))[0]['id']}/approve", json={}))
    until("notification: accepted", notified("Your request was accepted"), 90)
    ok(people["Sieb"].post("/api/requests", json={"kind": "series", "ref": "tvdb:2002"}))
    ok(owner.post(f"/api/requests/{ok(owner.get('/api/requests'))[0]['id']}/decline", json={"reason": "Already on Netflix"}))
    until("notification: declined, with the reason", notified(": Already on Netflix"), 90)
    shell("cmd statusbar expand-notifications")
    time.sleep(2)
    shot("4-notifications")
    shell("cmd statusbar collapse")

    # another device at the same address: the admin part goes, and its page can't send anything any more
    other = sqlite3.connect(f"{folder}/huisbios.db")
    key = other.execute("SELECT value FROM settings WHERE key='home_key'").fetchone()[0]
    with other:
        other.execute("UPDATE settings SET value=? WHERE key='home_key'", (json.dumps("00" * 32),))
    until("a server that can't prove itself is refused", lambda: not on_admin())
    until("and the owner can see why", lambda: tap("Admin can't be reached. Tap to see why.") or True)
    until("another server is named as the reason", lambda: "Something else answers here" in screen())
    shot("7-why")
    tap("(?i:close)")
    assert js(28700, "fetch('/api/state').then(r => r.status)") == 503
    with other:
        other.execute("UPDATE settings SET value=? WHERE key='home_key'", (key,))
    until("the admin part is back", on_admin)

    # something stands still: the owner's phone hears it, and a tap opens the inbox. No source makes or solves this line.
    with other:
        other.execute("INSERT INTO notices (key,source,what,data,since,shown) VALUES ('test','test','vpn',?,?,?)",
                      (json.dumps({"facts": {"message": ""}, "parts": []}), time.time(), time.time()))
    until("notification: downloading stands still", notified("Downloading stands still"), 150)
    shell("cmd statusbar expand-notifications")
    time.sleep(2)
    shot("11-alert")
    shell("cmd statusbar collapse")
    shell(f"{start} --ez admin true --es part '#inbox'")
    until("the alert opens the inbox", lambda: js(28700, "location.hash === '#inbox'") and on_admin())
    until("with the line on it", lambda: js(28700, "!!document.querySelector('.list li.urgent')"))
    shot("12-inbox")
    with other:
        other.execute("DELETE FROM notices WHERE key='test'")

    # tapping the notification about a new request
    shell(f"{start} --ez admin true")
    until("it opens the requests in the admin part", lambda: js(28700, "location.hash === '#requests'") and on_admin())
    shot("5-requests")

    # searching goes over the header, and back closes it
    header = lambda: 'content-desc="Thuisbios"' in screen()
    until("the admin part has the header", header)
    js(28700, "document.querySelector('.top input').click()")
    until("the search covers the header", lambda: js(28700, "!!document.querySelector('.finder[open]')") and not header())
    js(28700, "(() => { const i = document.querySelector('.finder input'); i.value = 'tid'; i.dispatchEvent(new Event('input')); })()")
    until("results while typing", lambda: js(28700, "document.querySelectorAll('.finder .film').length") > 1)
    shot("5-search")
    # the first time it can also be the keyboard that closes
    until("back closes the search", lambda: js(28700, "!document.querySelector('.finder')") or shell("input keyevent BACK"))
    until("the header is there again", header)

    # what was added in the admin part, by the login without a phone
    with other:
        for kind, ref in (("series", next(t["ref"] for t in ok(owner.get("/api/library/series")) if t["title"] == "Lighthouse North")),
                          ("film", next(t["ref"] for t in ok(owner.get("/api/library/film")) if t["state"] == "available"))):
            other.execute("INSERT INTO added (user_id,kind,ref,created) VALUES (1,?,?,?)", (kind, ref, time.time()))
    until("notification: a season that was added is ready", notified("Lighthouse North, season"), 180)

    # an address that doesn't answer in front of the one that does, as when you're out with Tailscale on
    ok(owner.put("/api/friends/admin", json={"urls": ["http://10.255.255.1", "http://10.0.2.2:28700/#home"]}))
    shell("input keyevent HOME")
    time.sleep(3)
    shell(start)
    time.sleep(15)
    until("the second address works", lambda: on_admin() and js(28700, "fetch('/api/state').then(r => r.status)") == 200)
    shell("svc wifi disable")
    time.sleep(1)
    shell("svc wifi enable")
    time.sleep(12)
    until("also after a new connection", lambda: on_admin() and js(28700, "fetch('/api/state').then(r => r.status)") == 200, 60)

    # the same server at another address, as when you leave home with Tailscale on: still logged in
    adb("reverse", "tcp:28700", "tcp:28700")
    ok(owner.put("/api/friends/admin", json={"urls": ["http://localhost:28700"]}))
    shell("input keyevent HOME")
    time.sleep(3)
    shell(start)
    until("the other address is used", lambda: js(28700, "location.hostname") == "localhost" and on_admin(), 60)
    until("and the login went along", lambda: js(28700, "!!document.querySelector('nav')"))
    ok(owner.put("/api/friends/admin", json={"urls": ["http://10.0.2.2:28700"]}))

    # a friend who is admin gets the same
    anna = next(p["id"] for p in ok(owner.get("/api/friends"))["people"] if p["name"] == "Anna")
    ok(owner.put(f"/api/friends/{anna}", json={"admin": True}))
    js(28700, "[...document.querySelectorAll('button')].find(b => b.textContent.startsWith('Log out')).click()")
    until("logging out there logs out of the app", lambda: not on_admin() and js(28701, "!!document.querySelector('.gate form')"))
    login(28701, "Anna")
    until("a friend who is admin gets the admin part", on_admin)
    login(28700, "Anna")
    until("and can log in", lambda: js(28700, "!!document.querySelector('nav')"))
    shot("8-friend-admin")

    shell("svc wifi disable; svc data disable")
    until("without a network the admin part goes", lambda: not on_admin())
    assert js(28700, "fetch('/api/state').then(r => r.status)") == 503
    shot("6-offline")
    shell("svc wifi enable; svc data enable")
    until("and comes back", on_admin, 90)

    # nobody is taken away from what they're doing
    shell("svc wifi disable; svc data disable")
    until("the friends part again", lambda: not on_admin())
    until("a search is open", lambda: js(28701, "(document.querySelector('.find input').value = 'tide') === 'tide'"))
    shell("svc wifi enable; svc data enable")
    time.sleep(40)
    assert not on_admin(), "switched during a search"
    js(28701, "document.querySelector('.find input').value = ''")
    until("switches when the search is closed", on_admin, 90)

    # two new versions, the way the server brings them
    for n, folder_of in enumerate(sys.argv[2:]):
        name = f"{90 + n}.0"
        subprocess.run([sys.executable, "tools/pack_app.py", folder_of, folder + "/code", folder + "/app.bin"], check=True)
        ok(owner.put("/api/friends/app", json={"code": Path(folder + "/code").read_text()}))
        shell("input keyevent HOME")
        time.sleep(3)
        shell(start)
        offer = f"Version {name} is ready. Tap to update."
        until(f"version {name} is offered", lambda: offer in screen())
        shot(f"9-update-{n}")
        tap(offer)
        asked = []

        def installed():
            if f"versionName={name}" in shell(f"dumpsys package {APP}"):
                return True
            now = screen()
            for text in ("Allow from this source", "Update"):
                if f'text="{text}"' in now:
                    asked.append(text)
                    shot(f"9-update-{n}-{len(asked)}")
                    tap(text)
                    if text.startswith("Allow"):
                        time.sleep(1)
                        shell("input keyevent BACK")
                        time.sleep(3)
                        if APP + "/" not in shell("dumpsys window | grep mCurrentFocus"):
                            shell(start)
                    break
            time.sleep(2)
        until(f"version {name} is installed", installed, 120)
        print("Android asked:", asked)
        shell(start)
        until("still logged in", lambda: on_admin() and js(28700, "!!document.querySelector('nav')"), 60)
        assert "Tap to update" not in screen()

    # one choice of language for both parts, the app itself and its notifications
    js(28700, "location.hash = 'settings/account'")
    choice = "document.querySelector('select:has(option[value=nl])')"
    until("the language can be chosen", lambda: js(28700, f"!!{choice}"))
    js(28700, f"(() => {{ const s = {choice}; s.value = 'nl'; s.dispatchEvent(new Event('change')); }})()")
    until("the admin part is Dutch", lambda: on_admin() and js(28700, "document.querySelector('.side a').hash && document.documentElement.lang") == "nl", 60)
    until("the friends part as well", lambda: js(28701, "fetch('/api/state').then(r => r.json()).then(s => s.lang + document.documentElement.lang)") == "nlnl", 60)
    shot("10-dutch")
    # Anna is logged in on the phone, so someone else has to ask
    ref = next(i for i in ok(people["Sieb"].get("/api/search?q=tidewater"))["items"] if not i["state"] and not i["asked"])
    ok(people["Sieb"].post("/api/requests", json={"kind": ref["kind"], "ref": ref["ref"], "scope": "all"}))
    until("a notification in Dutch", notified("Nieuwe aanvraag"), 60)


main()
