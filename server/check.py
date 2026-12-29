"""Checks a server made by setup.sh: password, HTTPS, and one lookup per site. Usage: check.py ADDRESS PASSWORD"""

import base64
import json
import ssl
import sys
import time
import urllib.error
import urllib.request

address, password = sys.argv[1:]
context = ssl._create_unverified_context()  # the test server signs its own certificate
login = "Basic " + base64.b64encode(f"offcut:{password}".encode()).decode()
failures = 0


def ask(path, data=None, auth=login, **headers):
    headers = {"Authorization": auth, "Content-Type": "application/json", **headers}
    body = json.dumps(data).encode() if data else None
    try:
        with urllib.request.urlopen(urllib.request.Request(address + path, body, headers), context=context, timeout=90) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def check(name, good, extra=""):
    global failures
    failures += not good
    print("ok  " if good else "FAIL", name, extra, flush=True)


for _ in range(30):
    try:
        if ask("/api/hello")[0] == 200:
            break
    except OSError:
        pass
    time.sleep(1)
check("right password gets in", ask("/")[0] == 200)
check("no password is refused", ask("/", auth="")[0] == 401)
check("wrong password is refused", ask("/api/hello", auth="Basic b2ZmY3V0Ondyb25n")[0] == 401)

# A site may refuse this machine, which says nothing about the setup, so that is only reported.
for link in ("https://x.com/i/status/1577855540407197696", "https://www.youtube.com/watch?v=aqz-KE-bpKQ"):
    status, answer = ask("/api/info", {"url": link})
    answer = json.loads(answer)
    if status == 503:
        print("note", link, "refused this machine:", answer["error"])
        continue
    check(link, status == 200, answer.get("error", ""))
    if status != 200:
        continue
    video = answer["videos"][0]
    online = video["trim_first"]
    job = json.loads(ask("/api/jobs", {"id": answer["id"], "index": 0, "res": video["qualities"][-1]["res"], "trim_first": online})[1])
    until = time.time() + 60
    while job["state"] not in ("ready", "error") and time.time() < until:
        time.sleep(0.5)
        job = json.loads(ask(f"/api/jobs/{job['id']}")[1])
    check("  opens in the editor", job["state"] == "ready", job["error"] or "")
    request = urllib.request.Request(f"{address}/api/jobs/{job['id']}/video",
                                     headers={"Authorization": login, "Range": "bytes=0-"})
    with urllib.request.urlopen(request, context=context, timeout=30) as r:
        status, data = r.status, r.read(50_000)
    check("  preview plays through the server", status == 206 and b"ftyp" in data[:64])
    clip = json.loads(ask(f"/api/jobs/{job['id']}/clips", {"start": 1, "end": 4, "kind": "mp4", "exact": True})[1])
    while clip["state"] == "working" and time.time() < until + 60:
        time.sleep(0.5)
        clip = json.loads(ask(f"/api/clips/{clip['id']}")[1])
    check("  saves a clip", clip["state"] == "ready", clip["error"] or f"{clip['size']} bytes")

print("failures:", failures)
sys.exit(bool(failures))
