"""Offcut: a local video downloader (YouTube, X, TikTok, Instagram) with a trim step at the end."""

import copy
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import imageio_ffmpeg
import yt_dlp
from flask import Flask, Response, abort, jsonify, redirect, request, send_file, send_from_directory
from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import HTTPError
from yt_dlp.utils import DownloadCancelled, DownloadError, sanitize_filename

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "cache"
STATIC = ROOT / "static"
PORT = int(os.environ.get("PORT", "5077"))
# The one other website allowed to use this server: the copy of the page on GitHub Pages.
HOSTED_PAGE = os.environ.get("OFFCUT_PAGE", "https://jawsawn.github.io")
# Set on a server: the web address people use. Caddy sits in front of Offcut there, for HTTPS and the password.
SITE = os.environ.get("OFFCUT_SITE", "").lower()
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
KEEP_SECONDS = 24 * 3600
THUMBS = 14
MIN_CLIP = 0.1
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

SITES = {"youtube": "YouTube", "x": "X", "tiktok": "TikTok", "instagram": "Instagram"}
HOSTS = {
    "youtube.com": "youtube", "m.youtube.com": "youtube", "music.youtube.com": "youtube",
    "youtu.be": "youtube", "youtube-nocookie.com": "youtube",
    "x.com": "x", "mobile.x.com": "x", "twitter.com": "x", "mobile.twitter.com": "x", "m.twitter.com": "x",
    "tiktok.com": "tiktok", "m.tiktok.com": "tiktok", "vm.tiktok.com": "tiktok", "vt.tiktok.com": "tiktok",
    "instagram.com": "instagram", "m.instagram.com": "instagram",
}
# A video is known by "site:id", and its address is always rebuilt from that, never taken from the link.
KEYS = [
    (re.compile(r"youtube:([A-Za-z0-9_-]{11})"), "https://www.youtube.com/watch?v={}"),
    (re.compile(r"x:(\d{1,25})"), "https://x.com/i/status/{}"),
    (re.compile(r"x:live-(\w{1,40})"), "https://x.com/i/broadcasts/{}"),
    (re.compile(r"tiktok:(\d{6,25})"), "https://www.tiktok.com/@/video/{}"),
    (re.compile(r"tiktok:t-(\w{4,20})"), "https://www.tiktok.com/t/{}"),
    (re.compile(r"tiktok:vm-(\w{4,20})"), "https://vm.tiktok.com/{}"),
    (re.compile(r"tiktok:vt-(\w{4,20})"), "https://vt.tiktok.com/{}"),
    (re.compile(r"instagram:([A-Za-z0-9_-]{5,60})"), "https://www.instagram.com/p/{}/"),
]
MAX_COVER = 8_000_000
STATE = CACHE / "lookups.json"
WAITS = (60, 180, 600, 1800)  # seconds to leave a site alone after each refusal in a row
LOOKUP_GAP = 2                # seconds between two lookups on the same site
KEEP_LOOKUP = 6 * 3600        # the longest a lookup is reused
FIRST_PART, LARGEST_PART = 1 << 19, 8 << 20  # bytes per request when reading part of an online video

app = Flask(__name__, static_folder=None)
lock = threading.Lock()
thumb_slots = threading.Semaphore(3)
jobs = {}    # one per downloaded video
clips = {}   # one per saved clip
infos = {}   # key -> {"fetched", "until", "videos"}: lookups, reused until their addresses expire
cooldowns = {}  # site -> [when to try again, refusals in a row]
last_lookup = {}
site_locks = {site: threading.Lock() for site in SITES}
state_lock = threading.Lock()


class TurnedAway(Exception):
    """A site is refusing requests. Leave it alone for `wait` seconds; `give_up` means waiting hasn't helped."""

    def __init__(self, site, wait, give_up=False):
        super().__init__(f"{site} is still turning Offcut away after several tries. This usually clears within "
                         "a few hours, so try again later." if give_up else f"{site} is turning Offcut away for now.")
        self.wait = math.ceil(wait)
        self.give_up = give_up


# ---------- helpers ----------

def fail(message, status=400):
    return jsonify(error=message), status


def address_of(key):
    """Turn "site:id" into the address to download from, or None if it isn't a valid key."""
    for pattern, address in KEYS:
        m = pattern.fullmatch(key) if isinstance(key, str) else None
        if m:
            return address.format(m[1])
    return None


def key_from(link):
    """Read any usual link from a supported site into a "site:id" key, or return None."""
    link = link.strip() if isinstance(link, str) else ""
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", link):
        return "youtube:" + link
    if "://" not in link:
        link = "https://" + link
    try:
        url = urlparse(link)
        host = (url.hostname or "").lower().removeprefix("www.")
    except ValueError:
        return None
    site = HOSTS.get(host)
    if url.scheme not in ("http", "https") or not site:
        return None
    parts = [p for p in url.path.split("/") if p]
    first = parts[0] if parts else ""
    found = None
    if site == "youtube":
        if host == "youtu.be":
            found = first
        elif first in ("shorts", "embed", "live", "v") and len(parts) > 1:
            found = parts[1]
        else:
            found = parse_qs(url.query).get("v", [""])[0]
    elif site == "x":
        if parts[:2] == ["i", "broadcasts"] and len(parts) > 2:
            found = "live-" + parts[2]
        else:
            m = re.search(r"/(?:status|statuses)/(\d+)", url.path)
            found = m and m[1]
    elif site == "tiktok":
        if host in ("vm.tiktok.com", "vt.tiktok.com"):
            found = f"{host[:2]}-{first}"
        elif first == "t" and len(parts) > 1:
            found = "t-" + parts[1]
        else:
            m = re.search(r"/(?:video|photo|v|embed|embed/v2)/(\d+)", url.path)
            found = m and m[1]
    elif site == "instagram":
        m = re.match(r"(?!/share/)(?:/[^/]+)?/(?:p|tv|reels?)/([^/]+)", url.path)
        found = m and m[1]
    key = f"{site}:{found}"
    return key if address_of(key) else None


def site_of(key):
    return SITES[key.split(":")[0]]


def why_not(link):
    """Say what's wrong with a link that key_from turned down."""
    low = link.lower() if isinstance(link, str) else ""
    if "instagram.com/share/" in low:
        return "Open that Instagram share link in your browser first, then copy the address it takes you to."
    if "instagram.com/stories/" in low:
        return "Instagram only shows stories to people who are signed in, so Offcut can't download them."
    return "That isn't a link to a video on YouTube, X, TikTok or Instagram. Open the video itself, then copy its link."


def explain(error, site):
    """Turn a yt-dlp error into one sentence that says what to do."""
    if isinstance(error, TurnedAway):
        return str(error)
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(error))
    text = re.sub(r"^ERROR:\s*", "", text)
    text = re.sub(r"^\[[^\]]+\]\s*(?:[A-Za-z0-9_-]{5,}:\s*)?", "", text).strip()
    low = text.lower()

    def has(*words):
        return any(word in low for word in words)

    if has("confirm your age", "age-restricted", "nsfw"):
        return "This video is age-restricted, so it can't be downloaded without signing in."
    if has("private video", "protected tweet", "who follow this account", "is private"):
        return "This video is private."
    if has("members-only", "members only", "join this channel"):
        return "This video is for channel members only."
    if has("no video could be found", "there is no video", "is not a video"):
        return "There's no video in this post."
    if has("ip address is blocked"):
        return f"{site} won't show this post to your network. It may have been removed, or be blocked in your country."
    if has("empty media response", "log in", "login", "logged-in", "cookies", "requires authentication"):
        return f"{site} only shows this post to people who are signed in, so Offcut can't download it."
    if has("unavailable", "not available", "no longer available", "removed", "terminated", "not found", "error 404", "deleted"):
        return "This video isn't available. Check the link, or whether it's blocked in your country."
    if has("no suitable extractor", "unsupported url"):
        return "This link doesn't lead to a video Offcut can download."
    if has("getaddrinfo", "timed out", "failed to resolve"):
        return f"Couldn't reach {site}. Check your internet connection and try again."
    if has("signature", "requested format", "unable to extract"):
        return f"{site} has changed something Offcut relies on. Run update.bat, then start Offcut again."
    return text.split("\n")[0][:240] or "Something went wrong with this video."


def ydl_options(**extra):
    return {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "color": "never",
        "noplaylist": True,
        # Only these sites, even if a post or a redirect points somewhere else.
        "allowed_extractors": ["youtube", "twitter", "twitter:.*", "tiktok", "vm.tiktok", "instagram"],
        "ffmpeg_location": FFMPEG,
        "js_runtimes": {"deno": {}, "node": {}},
        "socket_timeout": 20,
        "retries": 5,
        "extractor_retries": 1,
        "fragment_retries": 5,
        "concurrent_fragment_downloads": 4,
        **extra,
    }


def refused(error):
    """Whether a site turned the request away, as opposed to something being wrong with this video."""
    low = str(error).lower()
    return any(words in low for words in (
        "not a bot", "captcha", "rate-limit", "rate limit", "too many requests", "error 429", "error 403",
        "403 forbidden", "js challenge", "challenge data", "unexpected response from webpage"))


def requested_wait(error):
    """The wait a site asked for in its Retry-After header, in seconds."""
    cause = (getattr(error, "exc_info", None) or (None, error))[1]
    response = getattr(getattr(cause, "cause", None) or cause, "response", None)
    value = str(getattr(response, "headers", {}).get("Retry-After") or "")
    return min(int(value), KEEP_LOOKUP) if value.isdigit() else 0


def hold_off(key, error, refusals=1):
    """Start a wait for this site, longer after each refusal in a row, and return it as an exception to raise.

    `refusals` is how many this download has met, since a site can answer lookups and still refuse the video.
    """
    site = key.split(":")[0]
    with lock:
        until, strikes = cooldowns.get(site, (0, 0))
        strikes = max(refusals, 1 if time.time() - until > KEEP_LOOKUP else strikes + 1)
        seconds = max(WAITS[min(strikes, len(WAITS)) - 1], requested_wait(error))
        cooldowns[site] = [time.time() + seconds, strikes]
    save_state()
    print(f"{SITES[site]} refused a request, leaving it alone for {seconds} s: {str(error)[:200]}",
          file=sys.stderr, flush=True)
    return TurnedAway(SITES[site], seconds, give_up=strikes > len(WAITS))


def known(key, fresh=False):
    """The videos from an earlier lookup, or an empty list. `fresh` skips ones whose addresses have expired."""
    entry = infos.get(key)
    return entry["videos"] if entry and (not fresh or time.time() < entry["until"]) else []


def good_until(key, videos):
    """When the addresses in a lookup stop working, read from the addresses themselves."""
    now, ends = time.time(), []
    for f in (f for info in videos for f in info.get("formats") or []):
        address = f.get("url") or ""
        ends += [int(n) for n in re.findall(r"(?:[?&](?:x-)?expires?=|/expire/)(\d{10})(?!\d)", address)]
        ends += [int(n, 16) for n in re.findall(r"[?&]oe=([0-9A-Fa-f]{8})(?![0-9A-Fa-f])", address)]
    # Addresses on X carry no end date because they don't expire.
    end = min(ends) - 600 if ends else now + (KEEP_LOOKUP if key.startswith("x:") else 1800)
    return max(now + 300, min(end, now + KEEP_LOOKUP))


def ask_site(key):
    # Instagram albums can mix photos with videos, and a photo must not fail the whole album.
    options = ydl_options(ignore_no_formats_error=key.startswith("instagram:"))
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(address_of(key), download=False)
        entries = info.get("entries") if info.get("_type") == "playlist" else [info]
        videos = [ydl.sanitize_info(e, remove_private_keys=True) for e in entries or [] if e and e.get("formats")]
    if not videos:
        raise DownloadError("There is no video in this post")
    for video in videos:
        for unused in ("automatic_captions", "subtitles", "comments", "heatmap"):
            video.pop(unused, None)
    return videos


def lookup(key):
    """Fetch the videos in a post, asking the site as rarely as possible.

    Sites flag bursts of requests as bots. So answers are reused while they work, each site gets one
    lookup at a time, and a site that refuses is left alone until its wait is over.
    """
    site = key.split(":")[0]
    if videos := known(key, fresh=True):
        return videos
    with site_locks[site]:
        if videos := known(key, fresh=True):  # someone else looked it up while this waited its turn
            return videos
        left = cooldowns.get(site, (0, 0))[0] - time.time()
        if left > 0:
            raise TurnedAway(SITES[site], left)
        time.sleep(max(0, last_lookup.get(site, 0) + LOOKUP_GAP - time.time()))
        try:
            videos = ask_site(key)
        except Exception as error:
            if refused(error):
                raise hold_off(key, error) from error
            raise
        finally:
            last_lookup[site] = time.time()
        with lock:
            infos[key] = {"fetched": time.time(), "until": good_until(key, videos), "videos": videos}
            cooldowns.pop(site, None)
    save_state()
    return videos


def save_state():
    """Remember lookups and waits, so restarting Offcut doesn't ask the sites all over again."""
    with state_lock:
        with lock:
            recent = sorted(infos.items(), key=lambda item: item[1]["fetched"])[-30:]
            text = json.dumps({"infos": {k: v for k, v in recent if v["until"] > time.time()},
                               "cooldowns": cooldowns})
        try:
            STATE.parent.mkdir(parents=True, exist_ok=True)
            draft = STATE.with_suffix(".tmp")
            draft.write_text(text, encoding="utf-8")
            draft.replace(STATE)
        except OSError as error:
            print(f"Couldn't save {STATE.name}: {error}", file=sys.stderr, flush=True)


def load_state():
    try:
        saved = json.loads(STATE.read_text(encoding="utf-8"))
        infos.update({k: v for k, v in saved["infos"].items() if address_of(k) and v["until"] > time.time()})
        cooldowns.update({k: v for k, v in saved["cooldowns"].items() if k in SITES and len(v) == 2})
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"Ignoring a damaged {STATE.name}: {error}", file=sys.stderr, flush=True)


def picture_size(f):
    return min(f.get("width") or 0, f.get("height") or 0)


def choose_streams(info):
    """Pick between ready-made files and separate picture and sound.

    Returns a yt-dlp format selector and the formats it can reach.
    """
    formats = [f for f in info.get("formats") or [] if "watermark" not in (f.get("format_note") or "")]
    pictures = [f for f in formats if f.get("vcodec") != "none"]
    ready = [f for f in pictures if f.get("acodec") != "none"]
    silent = [f for f in pictures if f.get("acodec") == "none"]
    sound = any(f.get("vcodec") == "none" and f.get("acodec") != "none" for f in formats)
    best_ready = max(map(picture_size, ready), default=0)
    best_silent = max(map(picture_size, silent), default=0)
    # On X the ready-made file has about twice the bitrate of the stream at the same size.
    ready_wins = best_ready >= best_silent if info.get("extractor") == "twitter" else best_ready > best_silent
    if ready and (not silent or ready_wins or (best_ready and not sound)):
        return "b/bv+ba/bv*", ready
    if silent and sound:
        return "bv+ba/b/bv*", pictures
    # No sound stream at all: on Instagram that means the video itself is silent.
    return "bv/bv*/b", silent or pictures


def quality_options(info):
    """List each picture size once, best first, using the site's own label (1080p, 720p...)."""
    found = {}
    pictures = choose_streams(info)[1]
    for f in pictures:
        size = picture_size(f)
        if not size:
            continue
        label = re.match(r"(\d+)p", f.get("format_note") or "")
        entry = found.setdefault(size, {"res": size, "label": f"{size}p", "fps": 0, "hevc": True})
        if label:
            entry["label"] = label.group(0)
        entry["fps"] = max(entry["fps"], round(f.get("fps") or 0))
        if not re.match(r"h265|hevc|hev1|hvc1|bytevc1", f.get("vcodec") or ""):
            entry["hevc"] = False
    if not found and pictures:
        return [{"res": 0, "label": "Original", "fps": 0, "hevc": False}]
    return sorted(found.values(), key=lambda q: -q["res"])


def stream_options(info, res):
    """The yt-dlp settings that pick one quality of one video."""
    return {
        "format": choose_streams(info)[0],
        # Prefer H.264 + AAC at the chosen size, since every player and editor opens it.
        "format_sort": ([f"res:{res}"] if res else []) + ["vcodec:h264", "acodec:aac", "fps"],
    }


def pick_streams(info, res, kind):
    """The one or two streams a clip needs, best match first, with fresh addresses."""
    options = stream_options(info, res)
    if kind == "mp3":
        options["format"] = "ba[ext=m4a]/ba/b"
    with yt_dlp.YoutubeDL(ydl_options(**options)) as ydl:
        picked = ydl.process_ie_result(copy.deepcopy(info), download=False)
    return picked.get("requested_formats") or [picked]


def preview_of(key, info):
    """A small file with picture and sound that a browser can play straight from YouTube, or None."""
    if not key.startswith("youtube:"):
        return None
    ready = [f for f in info.get("formats") or []
             if f.get("protocol") == "https" and f.get("ext") == "mp4" and 0 < picture_size(f) <= 720
             and f.get("vcodec") not in (None, "none") and f.get("acodec") not in (None, "none")]
    return max(ready, key=picture_size, default=None)


def exact_duration(info, stream):
    """YouTube rounds the duration it shows, but its file addresses carry the real one."""
    try:
        return float(parse_qs(urlparse(stream["url"]).query)["dur"][0])
    except (KeyError, ValueError):
        return float(info.get("duration") or 0)


def filmstrip_source(key, info, at):
    """ffmpeg input for one timeline picture, from YouTube's own contact sheets when it has them."""
    boards = [f for f in info.get("formats") or [] if f.get("ext") == "mhtml" and f.get("fragments")
              and f.get("fps") and f.get("rows") and f.get("columns") and (f.get("height") or 0) >= 80]
    if boards:
        board = min(boards, key=lambda f: f["height"])
        sheet, cell = divmod(int(at * board["fps"]), board["rows"] * board["columns"])
        if sheet < len(board["fragments"]):
            row, column = divmod(cell, board["columns"])
            w, h = board["width"], board["height"]
            return ["-i", board["fragments"][sheet]["url"]], f"crop={w}:{h}:{column * w}:{row * h},"
    return ["-ss", f"{at:.3f}", "-i", preview_of(key, info)["url"]], ""


def probe(path):
    """Read the real duration, and whether there is sound (this ffmpeg package has no ffprobe)."""
    out = subprocess.run([FFMPEG, "-hide_banner", "-i", str(path)], capture_output=True,
                         text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW).stderr
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", out)
    if not m:
        raise RuntimeError("The downloaded file couldn't be read.")
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]), "Audio:" in out


def stamp(seconds):
    whole = int(seconds)
    h, m, s = whole // 3600, whole % 3600 // 60, whole % 60
    return f"{h}h{m:02d}m{s:02d}s" if h else f"{m}m{s:02d}s"


def public(record):
    return {k: v for k, v in record.items() if not k.startswith("_")}


def clear_old_cache():
    """Drop this app's own job folders once they are a day old."""
    if not CACHE.is_dir():
        return
    for folder in CACHE.iterdir():
        if folder.is_dir() and re.fullmatch(r"[0-9a-f]{32}", folder.name):
            if time.time() - folder.stat().st_mtime > KEEP_SECONDS:
                shutil.rmtree(folder, ignore_errors=True)


# ---------- background work ----------

def wait_out(record, refusal):
    """Leave the site alone for as long as needed, showing the time left. Cancelling ends the wait."""
    end = time.time() + refusal.wait
    try:
        while (left := end - time.time()) > 0:
            if record["_cancel"]:
                raise DownloadCancelled("cancelled")
            record["wait"] = math.ceil(left)
            time.sleep(min(left, 0.5))
    finally:
        record["wait"] = 0


def keep_trying(record, key, attempt):
    """Run attempt(), waiting out refusals by itself. Other failures get one more try."""
    retries = refusals = 0
    while True:
        try:
            return attempt()
        except DownloadCancelled:
            raise
        except TurnedAway as error:
            refusals += 1
            refusal = error
        except Exception as error:
            entry = infos.get(key)
            old = not entry or time.time() - entry["fetched"] > 60
            if not retries or (refused(error) and old and retries < 3):
                retries += 1
                if old:  # the saved addresses may have expired, or belong to another network
                    with lock:
                        infos.pop(key, None)
                continue
            if not refused(error):
                raise
            refusals += 1
            refusal = hold_off(key, error, refusals)
            with lock:
                infos.pop(key, None)
        if refusal.give_up:
            raise refusal
        wait_out(record, refusal)


def run_download(job, res):
    folder = CACHE / job["id"]
    folder.mkdir(parents=True, exist_ok=True)
    finished = {}
    expected = [0]

    def on_progress(d):
        if job["_cancel"]:
            raise DownloadCancelled("cancelled")
        name = d.get("filename")
        finished[name] = d.get("downloaded_bytes") or finished.get(name, 0)
        got = sum(finished.values())
        total = max(expected[0], d.get("total_bytes") or d.get("total_bytes_estimate") or 0, 1)
        speed = d.get("speed") or 0
        job.update(
            progress=min(0.99, max(job["progress"], got / total)),
            speed=speed,
            eta=(total - got) / speed if speed and total > got else None,
        )

    def on_postprocess(d):
        if job["_cancel"]:
            raise DownloadCancelled("cancelled")
        if d.get("status") == "started":
            job.update(state="joining", speed=0, eta=None)

    def fetch():
        finished.clear()
        job["state"] = "downloading"
        info = lookup(job["_key"])[job["_index"]]
        options = ydl_options(
            **stream_options(info, res),
            merge_output_format="mp4",
            outtmpl=str(folder / "source.%(ext)s"),
            progress_hooks=[on_progress],
            postprocessor_hooks=[on_postprocess],
        )
        with yt_dlp.YoutubeDL(options) as ydl:
            picked = ydl.process_ie_result(copy.deepcopy(info), download=False)
            parts = picked.get("requested_formats") or [picked]
            expected[0] = sum(p.get("filesize") or p.get("filesize_approx") or 0 for p in parts)
            ydl.process_ie_result(copy.deepcopy(info), download=True)

    try:
        keep_trying(job, job["_key"], fetch)
        source = next((p for p in folder.glob("source.*") if p.suffix in (".mp4", ".mkv", ".webm")), None)
        if source is None:
            raise RuntimeError("The download finished but no video file was saved.")
        job["_file"] = source
        duration, sound = probe(source)
        job.update(duration=duration, sound=sound, size=source.stat().st_size, progress=1, state="ready")
    except DownloadCancelled:
        job["state"] = "cancelled"
        shutil.rmtree(folder, ignore_errors=True)
    except Exception as error:  # shown to the person instead of dying silently in a thread
        job.update(state="error", error=explain(error, site_of(job["_key"])))
        shutil.rmtree(folder, ignore_errors=True)


def clip_command(sources, target, start, length, kind, exact, online=False):
    command = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-progress", "pipe:1"]
    for source in sources:
        if online:
            command += ["-reconnect", "1", "-reconnect_on_network_error", "1", "-reconnect_delay_max", "4",
                        "-t", f"{length:.3f}"]
        command += ["-ss", f"{start:.3f}", "-i", str(source)]
    command += ["-t", f"{length:.3f}"]
    if len(sources) == 2:
        command += ["-map", "0:v:0", "-map", "1:a:0"]
    if kind == "mp3":
        command += ["-vn", "-c:a", "libmp3lame", "-q:a", "2"]
    elif exact:
        command += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                    "-vf", "crop=trunc(iw/2)*2:trunc(ih/2)*2",  # H.264 needs even sizes
                    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
    else:
        # Separate picture and sound must keep their own start times, or they drift apart.
        command += ["-c", "copy", *([] if len(sources) == 2 else ["-avoid_negative_ts", "make_zero"]),
                    "-movflags", "+faststart"]
    return command + [str(target)]


def run_ffmpeg(clip, command, length):
    """Run ffmpeg to the end, reporting progress. Raises if it was cancelled or failed."""
    target = clip["_file"]
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    clip["_process"] = process
    if clip["_cancel"]:
        process.kill()
    messages = []
    for line in process.stdout:
        key, _, value = line.strip().partition("=")
        if key == "out_time_us" and value.lstrip("-").isdigit():
            clip["progress"] = max(clip["progress"], min(0.99, int(value) / 1e6 / length))
        elif " " in key:
            messages.append(line.strip())
    code = process.wait()
    if clip["_cancel"]:
        raise DownloadCancelled("cancelled")
    if code or not target.exists() or not target.stat().st_size:
        raise RuntimeError(messages[-1] if messages else "no file was made")


def run_clip(clip, work):
    """Run one of the two ways to make a clip, and record how it ended."""
    target = clip["_file"]
    try:
        work()
        clip.update(progress=1, size=target.stat().st_size, state="ready")
    except DownloadCancelled:
        target.unlink(missing_ok=True)
        clip["state"] = "cancelled"
    except Exception as error:
        target.unlink(missing_ok=True)
        message = str(error) if isinstance(error, TurnedAway) else f"Couldn't make the clip: {error}"
        clip.update(state="error", error=message[:240])


def cut_file(clip, source, start, length, kind, exact):
    run_ffmpeg(clip, clip_command([source], clip["_file"], start, length, kind, exact), length)


def cut_online(clip, job, start, length, kind, exact):
    """Make a clip without downloading the whole video: ffmpeg reads only the part it needs."""
    def attempt():
        info = lookup(job["_key"])[job["_index"]]
        clip["_streams"] = pick_streams(info, job["_res"], kind)
        sources = [f"http://127.0.0.1:{PORT}/api/clips/{clip['id']}/stream/{n}"
                   for n in range(len(clip["_streams"]))]
        run_ffmpeg(clip, clip_command(sources, clip["_file"], start, length, kind, exact, online=True), length)
        # A dropped connection can look like the end of the video, so check that nothing is missing.
        if probe(clip["_file"])[0] < length - 1:
            raise RuntimeError("part of the video didn't arrive")

    try:
        keep_trying(clip, job["_key"], attempt)
    except (DownloadCancelled, TurnedAway):
        raise
    except Exception as error:
        print(f"Trim-first download failed: {error}", file=sys.stderr, flush=True)
        raise RuntimeError("YouTube stopped sending the video. Try again, or go back and "
                           "download the whole video first.") from error


# ---------- routes ----------

@app.before_request
def only_this_computer():
    # Blocks other websites from reaching this server through a rebound domain name.
    host = urlparse("//" + request.host).hostname
    if host not in ("127.0.0.1", "localhost") and not (SITE and host == SITE):
        abort(403)


@app.after_request
def let_hosted_page_in(answer):
    answer.headers.add("Vary", "Origin")
    if request.headers.get("Origin") == HOSTED_PAGE:
        answer.headers["Access-Control-Allow-Origin"] = HOSTED_PAGE
        answer.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE"
        answer.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return answer


def body():
    # Requiring JSON means another site can't post here without a preflight, which only HOSTED_PAGE passes.
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def find(table, key):
    record = table.get(key)
    if record is None:
        abort(404)
    return record


@app.errorhandler(404)
def missing(_):
    return fail("That's no longer here. Paste the link again.", 404)


@app.get("/")
def home():
    return send_from_directory(STATIC, "index.html", max_age=0)


@app.get("/<name>")
def static_file(name):
    return send_from_directory(STATIC, name, max_age=0)


@app.get("/api/hello")
def hello():
    return jsonify(app="offcut")


def lookup_failed(error, key):
    """Answer for a failed lookup. A `wait` tells the page to try again by itself after that many seconds."""
    if isinstance(error, TurnedAway):
        return jsonify(error=str(error), wait=0 if error.give_up else error.wait), 503
    return fail(explain(error, site_of(key)), 502)


def cover_of(key, index):
    if key.startswith("youtube:"):
        return f"https://i.ytimg.com/vi/{key.split(':')[1]}/hqdefault.jpg"
    return f"/api/cover/{key}/{index}"


@app.post("/api/info")
def info_route():
    link = body().get("url")
    key = key_from(link)
    if not key:
        return fail(why_not(link))
    site = site_of(key)
    try:
        videos = lookup(key)
    except Exception as error:
        return lookup_failed(error, key)
    answer = []
    for index, info in enumerate(videos):
        qualities = quality_options(info)
        if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
            if len(videos) == 1:
                return fail("This is a live stream. You can download it once it has ended.")
        elif qualities:
            answer.append({
                "index": index,
                "title": info.get("title") or "Untitled video",
                "channel": info.get("uploader") or info.get("channel") or "",
                "duration": info.get("duration") or 0,
                "cover": cover_of(key, index),
                "qualities": qualities,
                "trim_first": preview_of(key, info) is not None,
            })
    if not answer:
        return fail(f"{site} didn't offer any video for this link. Run update.bat, then try again.", 502)
    return jsonify(id=key, site=site, videos=answer)


@app.get("/api/cover/<key>/<int:index>")
def cover(key, index):
    """Pass a post's preview picture along, because Instagram and TikTok don't let other pages show them."""
    videos = known(key)
    picture = videos[index].get("thumbnail") if index < len(videos) else None
    if not picture or not picture.startswith("https://"):
        abort(404)
    try:
        with yt_dlp.YoutubeDL(ydl_options(retries=1)) as ydl, ydl.urlopen(picture) as answer:
            kind = (answer.headers.get("Content-Type") or "").split(";")[0]
            data = answer.read(MAX_COVER + 1)
    except Exception:
        abort(404)
    if kind not in ("image/jpeg", "image/png", "image/webp", "image/avif", "image/heic") or len(data) > MAX_COVER:
        abort(404)
    return Response(data, content_type=kind, headers={"X-Content-Type-Options": "nosniff"})


@app.post("/api/jobs")
def start_job():
    data = body()
    key, index, res = data.get("id"), data.get("index", 0), data.get("res")
    if (not address_of(key) or type(index) is not int or not 0 <= index < 100
            or type(res) is not int or not 0 <= res <= 10000):
        return fail("Pick a video and a quality first.")
    trim_first = data.get("trim_first") is True
    if trim_first:
        try:
            lookup(key)
        except Exception as error:
            return lookup_failed(error, key)
    videos = known(key)
    info = videos[index] if index < len(videos) else {}
    preview = preview_of(key, info) if trim_first else None
    if trim_first and not preview:
        return fail("This video can't be trimmed before downloading. Download the whole video instead.")
    job = {
        "id": uuid.uuid4().hex, "site": site_of(key), "title": info.get("title") or f"{site_of(key)} video",
        "cover": cover_of(key, index),
        "state": "queued", "progress": 0, "speed": 0, "eta": None, "error": None,
        "duration": info.get("duration") or 0, "sound": True, "size": 0, "thumbs": THUMBS,
        "online": trim_first, "quality": "", "wait": 0,
        "_key": key, "_index": index, "_res": res, "_cancel": False, "_file": None,
    }
    jobs[job["id"]] = job
    if trim_first:
        # Nothing to download yet. The preview plays from YouTube, and each clip fetches its own part.
        (CACHE / job["id"]).mkdir(parents=True, exist_ok=True)
        label = next((q["label"] for q in quality_options(info) if q["res"] == res), "")
        job.update(state="ready", progress=1, duration=exact_duration(info, preview), quality=label)
        return jsonify(public(job)), 201
    threading.Thread(target=run_download, args=(job, res), daemon=True).start()
    return jsonify(public(job)), 201


@app.get("/api/jobs/<job_id>")
def job_status(job_id):
    return jsonify(public(find(jobs, job_id)))


@app.delete("/api/jobs/<job_id>")
def cancel_job(job_id):
    find(jobs, job_id)["_cancel"] = True
    return "", 204


def relay(stream, content_type, stopped=lambda: False):
    """Pass an online video along from wherever the request asks to start.

    YouTube slows one long request to a crawl but answers short ones at full speed,
    so this turns one long request into a series of short ones.
    """
    asked = re.match(r"bytes=(\d+)-", request.headers.get("Range") or "")
    first = int(asked[1]) if asked else 0
    ydl = yt_dlp.YoutubeDL(ydl_options())

    def part(at, size):
        headers = {**(stream.get("http_headers") or {}), "Range": f"bytes={at}-{at + size - 1}"}
        return ydl.urlopen(Request(stream["url"], headers=headers))

    try:
        opening = part(first, FIRST_PART)
        total = int(opening.headers["Content-Range"].rsplit("/", 1)[1])
    except HTTPError as error:
        ydl.close()
        return Response(status=error.status if error.status in (403, 416) else 502)
    except Exception:
        ydl.close()
        return Response(status=502)

    def pour():
        answer, at, size = opening, first, FIRST_PART
        try:
            while True:
                before = at
                while data := answer.read(1 << 16):
                    at += len(data)
                    yield data
                answer.close()
                if at >= total or at == before or stopped():
                    return
                size = min(size * 2, LARGEST_PART)
                answer = part(at, size)
        finally:
            answer.close()
            ydl.close()

    return Response(pour(), status=206, content_type=content_type, headers={
        "Accept-Ranges": "bytes",
        "Content-Range": f"bytes {first}-{total - 1}/{total}",
        "Content-Length": str(total - first),
    })


@app.get("/api/jobs/<job_id>/video")
def job_video(job_id):
    job = find(jobs, job_id)
    if job["online"]:
        try:
            preview = preview_of(job["_key"], lookup(job["_key"])[job["_index"]])
        except Exception:
            abort(404)
        if SITE:  # YouTube's addresses only work for the computer that asked for them
            return relay(preview, "video/mp4")
        answer = redirect(preview["url"])
        answer.headers.update({"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})
        return answer
    if not job["_file"]:
        abort(404)
    return send_file(job["_file"], conditional=True, max_age=0)


@app.get("/api/jobs/<job_id>/thumb/<int:index>")
def job_thumb(job_id, index):
    job = find(jobs, job_id)
    if not (job["_file"] or job["online"]) or index >= THUMBS:
        abort(404)
    target = CACHE / job["id"] / f"thumb{index}.jpg"
    if not target.exists():
        at = job["duration"] * (index + 0.5) / THUMBS
        source, crop = ["-ss", f"{at:.3f}", "-i", str(job["_file"])], ""
        if job["online"]:
            try:
                source, crop = filmstrip_source(job["_key"], lookup(job["_key"])[job["_index"]], at)
            except Exception:
                abort(404)
        with thumb_slots:
            subprocess.run(
                [FFMPEG, "-loglevel", "error", "-nostdin", "-y", *source,
                 "-frames:v", "1", "-vf", f"{crop}scale=-2:120", "-q:v", "4", str(target)],
                creationflags=NO_WINDOW, timeout=30)
    if not target.exists():
        abort(404)
    return send_file(target, max_age=3600)


@app.post("/api/jobs/<job_id>/clips")
def start_clip(job_id):
    job = find(jobs, job_id)
    if job["state"] != "ready":
        return fail("The video is still downloading.")
    data = body()
    kind = data.get("kind")
    exact = data.get("exact", True) is not False
    try:
        start, end = float(data.get("start")), float(data.get("end"))
    except (TypeError, ValueError):
        return fail("Set a start and an end first.")
    duration = job["duration"]
    if kind not in ("mp4", "mp3") or not (0 <= start < end <= duration + 0.5):
        return fail("The start has to come before the end, and both have to be inside the video.")
    if kind == "mp3" and not job["sound"]:
        return fail("This video has no sound, so there's no MP3 to save.")
    end = min(end, duration)
    if end - start < MIN_CLIP - 0.001:
        return fail("Make the clip at least 0.1 seconds long.")

    whole = start <= 0.05 and end >= duration - 0.05
    source = job["_file"]
    untouched = source is not None and whole and kind == "mp4" and source.suffix == ".mp4"
    title = sanitize_filename(job["title"])[:120].strip() or "video"
    clip_id = uuid.uuid4().hex
    clip = {
        "id": clip_id, "state": "ready" if untouched else "working",
        "progress": 1 if untouched else 0, "error": None, "wait": 0,
        "name": f"{title}.{kind}" if whole else f"{title} ({stamp(start)}-{stamp(end)}).{kind}",
        "size": source.stat().st_size if untouched else 0,
        "_file": source if untouched else CACHE / job["id"] / f"clip-{clip_id}.{kind}",
        "_cancel": False, "_process": None, "_streams": [],
    }
    clips[clip_id] = clip
    if job["online"]:
        # The whole video needs no cutting, so don't re-encode it.
        work = lambda: cut_online(clip, job, start, end - start, kind, exact and not whole)
    else:
        work = lambda: cut_file(clip, source, start, end - start, kind, exact)
    if not untouched:
        threading.Thread(target=run_clip, args=(clip, work), daemon=True).start()
    return jsonify(public(clip)), 201


@app.get("/api/clips/<clip_id>")
def clip_status(clip_id):
    return jsonify(public(find(clips, clip_id)))


@app.delete("/api/clips/<clip_id>")
def cancel_clip(clip_id):
    clip = find(clips, clip_id)
    if clip["state"] == "working":
        clip["_cancel"] = True
        if clip["_process"]:
            clip["_process"].kill()
    return "", 204


@app.get("/api/clips/<clip_id>/stream/<int:n>")
def clip_stream(clip_id, n):
    """Hand ffmpeg part of an online video."""
    clip = find(clips, clip_id)
    if clip["state"] != "working" or n >= len(clip["_streams"]):
        abort(404)
    return relay(clip["_streams"][n], "application/octet-stream", lambda: clip["_cancel"])


@app.get("/api/clips/<clip_id>/file")
def clip_file(clip_id):
    clip = find(clips, clip_id)
    if clip["state"] != "ready":
        abort(404)
    return send_file(clip["_file"], as_attachment=True, download_name=clip["name"], max_age=0)


if __name__ == "__main__":
    from waitress import serve

    address = f"http://localhost:{PORT}"
    with socket.socket() as probe_socket:
        probe_socket.settimeout(1)
        if probe_socket.connect_ex(("127.0.0.1", PORT)) == 0:
            print(f"Offcut looks like it's already running, so just use {address}")
            if "--open" in sys.argv:
                webbrowser.open(address)
            sys.exit()
    clear_old_cache()
    load_state()
    print(f"Offcut is running at {address}  (close this window to stop it)", flush=True)
    if "--open" in sys.argv:
        threading.Timer(1, webbrowser.open, [address]).start()
    # The small send buffer keeps an online clip from fetching far more video than it uses.
    serve(app, host="127.0.0.1", port=PORT, threads=32 if SITE else 16, outbuf_high_watermark=1 << 20)
