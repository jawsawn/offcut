"use strict";

const $ = (id) => document.getElementById(id);
const MIN_CLIP = 0.1;
const POLL_MS = 400;
// On GitHub Pages this page has no server of its own, so it uses the Offcut app running on this computer.
const HOSTED = location.hostname.endsWith(".github.io");
const ON_THIS_PC = HOSTED || ["localhost", "127.0.0.1"].includes(location.hostname);
const APP = HOSTED ? "http://127.0.0.1:5077" : "";

const video = $("video");
let found = null;     // the post that was looked up, with one or more videos
let picked = null;    // the video chosen from it
let job = null;       // the download
let clipId = null;    // the clip being saved
let duration = 0;
let start = 0;
let end = 0;
let playingClip = false;
let lookupTurn = 0;   // ignores answers to an older lookup

// ---------- small helpers ----------

const local = (address) => (address.startsWith("/") ? APP + address : address);

async function api(path, method = "GET", data) {
  let response;
  try {
    response = await fetch(local(path), {
      method,
      headers: data ? { "Content-Type": "application/json" } : {},
      body: data ? JSON.stringify(data) : undefined,
    });
  } catch {
    connect();
    throw new Error(ON_THIS_PC ? "Offcut isn't running. Open start.bat, then try again."
      : "Can't reach the Offcut server. Try again in a minute.");
  }
  if (response.status === 204) return null;
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(answer.error || "Something went wrong. Try again.");
    error.wait = answer.wait || 0;
    throw error;
  }
  return answer;
}

const waitText = (message, seconds) => `${message} Offcut will try again by itself in ${clock(seconds, 0)}.`;

// When a site turns Offcut away, wait as long as the server says and then ask again, with nothing to press.
async function patiently(ask, wanted) {
  try {
    for (;;) {
      try {
        return await ask();
      } catch (error) {
        if (!error.wait || !wanted()) throw error;
        const until = Date.now() + error.wait * 1000;
        while (Date.now() < until && wanted()) {
          $("waiting").hidden = false;
          $("waiting-text").textContent = waitText(error.message, Math.ceil((until - Date.now()) / 1000));
          await wait(500);
        }
        if (!wanted()) return null;
        $("waiting-text").textContent = "Trying again…";
      }
    }
  } finally {
    if (wanted()) $("waiting").hidden = true;
  }
}

// On the hosted page, shows how to start the app until it answers.
let connecting = false;
async function connect() {
  if (!HOSTED || connecting) return;
  connecting = true;
  for (;;) {
    const answer = await fetch(local("/api/hello")).then((r) => r.json()).catch(() => null);
    if (answer?.app === "offcut") break;
    $("setup").hidden = false;
    await wait(2000);
  }
  $("setup").hidden = true;
  $("find-problem").textContent = "";
  connecting = false;
}

const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const clamp = (n, low, high) => Math.min(high, Math.max(low, n));

function clock(seconds, decimals = 1) {
  const unit = 10 ** decimals;
  const ticks = Math.round(Math.max(0, seconds) * unit);
  const whole = Math.floor(ticks / unit);
  const h = Math.floor(whole / 3600);
  const m = Math.floor((whole % 3600) / 60);
  const s = String(whole % 60).padStart(2, "0");
  const rest = decimals ? "." + String(ticks % unit).padStart(decimals, "0") : "";
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}${rest}` : `${m}:${s}${rest}`;
}

// Reads "83.4", "1:23.4" or "1:02:03".
function parseClock(text) {
  const parts = text.trim().replace(",", ".").split(":");
  if (parts.length > 3 || !parts.every((p) => /^\d+(\.\d+)?$/.test(p))) return null;
  return parts.reduce((total, part) => total * 60 + Number(part), 0);
}

function megabytes(bytes) {
  const mb = bytes / 1e6;
  return mb >= 1000 ? `${(mb / 1000).toFixed(1)} GB` : `${mb.toFixed(mb < 10 ? 1 : 0)} MB`;
}

function setBar(bar, fraction) {
  const percent = Math.round(fraction * 100);
  bar.firstElementChild.style.width = `${percent}%`;
  bar.setAttribute("aria-valuenow", percent);
}

function setHash(value) {
  history.replaceState(null, "", value ? `#${value}` : location.pathname);
}

// ---------- step 1: find and download ----------

$("find").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (job) return;
  const turn = ++lookupTurn;
  const wanted = () => turn === lookupTurn;
  const button = $("find-button");
  $("waiting").hidden = true;
  $("find-problem").textContent = "";
  $("found").hidden = true;
  if (!$("url").value.trim()) {
    $("find-problem").textContent = "Paste a video link first.";
    $("url").focus();
    return;
  }
  button.disabled = true;
  button.textContent = "Finding…";
  try {
    const url = $("url").value;
    const answer = await patiently(() => {
      button.disabled = true;
      button.textContent = "Finding…";
      return api("/api/info", "POST", { url }).catch((error) => {
        if (wanted()) resetFind();  // another link can be tried during a wait
        throw error;
      });
    }, wanted);
    if (answer && wanted()) showFound(answer);
  } catch (error) {
    if (wanted()) $("find-problem").textContent = error.message;
  } finally {
    if (wanted()) resetFind();
  }
});

function resetFind() {
  $("find-button").disabled = false;
  $("find-button").textContent = "Find video";
}

$("stop-waiting").addEventListener("click", () => {
  lookupTurn++;
  $("waiting").hidden = true;
  resetFind();
});

// A pasted link needs no extra click.
$("url").addEventListener("paste", () => {
  setTimeout(() => {
    if (/(youtu\.?be|twitter\.com|\bx\.com|tiktok\.com|instagram\.com)\/./i.test($("url").value)) $("find").requestSubmit();
  });
});

function choice(name, value, text, checked) {
  const label = document.createElement("label");
  const input = document.createElement("input");
  const shown = document.createElement("span");
  input.type = "radio";
  input.name = name;
  input.value = value;
  input.checked = checked;
  shown.textContent = text;
  label.append(input, shown);
  return label;
}

function showFound(post) {
  found = post;
  $("post-videos").hidden = post.videos.length < 2;
  $("post-choices").replaceChildren(...post.videos.map((_, n) => choice("which", n, `Video ${n + 1}`, n === 0)));
  showPicked(post.videos[0]);
  $("download-problem").textContent = "";
  $("download").hidden = false;
  $("progress").hidden = true;
  $("found").hidden = false;
}

function showPicked(details) {
  picked = details;
  const image = $("found-image");
  image.style.visibility = "";
  image.classList.toggle("whole", found.site !== "YouTube");
  image.src = local(details.cover);
  $("found-title").textContent = details.title;
  $("found-meta").textContent = [
    [details.channel, found.site].filter(Boolean).join(" on "),
    details.duration ? clock(details.duration, 0) : "",
  ].filter(Boolean).join(", ");

  // Start on 1080p or the next size down, in a format that plays everywhere.
  const small = details.qualities.filter((q) => parseInt(q.label, 10) <= 1080);
  const preferred = small.find((q) => !q.hevc) || small[0] || details.qualities[0];
  $("quality-choices").replaceChildren(...details.qualities.map((q) => {
    const text = [q.label, q.fps > 30 ? `${q.fps} fps` : "", q.hevc ? "HEVC" : ""].filter(Boolean).join(" ");
    return choice("res", q.res, text, q === preferred);
  }));
  $("hevc-hint").hidden = !details.qualities.some((q) => q.hevc);

  const canTrimFirst = Boolean(details.trim_first);
  $("trim-first").hidden = !canTrimFirst;
  $("trim-hint").hidden = !canTrimFirst;
  $("download-whole").textContent = canTrimFirst ? "Download whole video" : "Download";
  $("download-whole").classList.toggle("plain", canTrimFirst);
}

$("found-image").addEventListener("error", (event) => { event.target.style.visibility = "hidden"; });
$("post-choices").addEventListener("change", (event) => showPicked(found.videos[Number(event.target.value)]));

$("download").addEventListener("submit", async (event) => {
  event.preventDefault();
  const res = Number(new FormData(event.target).get("res"));
  const trimFirst = Boolean(picked.trim_first) && event.submitter !== $("download-whole");
  const buttons = [$("trim-first"), $("download-whole")];
  $("download-problem").textContent = "";
  for (const button of buttons) button.disabled = true;
  try {
    const turn = lookupTurn;
    const order = { id: found.id, index: picked.index, res, trim_first: trimFirst };
    const started = await patiently(() => api("/api/jobs", "POST", order), () => turn === lookupTurn);
    if (!started) return;
    job = started;
    setHash(job.id);
    followDownload();
  } catch (error) {
    $("download-problem").textContent = error.message;
  } finally {
    for (const button of buttons) button.disabled = false;
  }
});

async function followDownload() {
  const id = job.id;
  $("find-button").disabled = true;
  $("download").hidden = true;
  $("progress").hidden = false;
  try {
    while (job && job.id === id) {
      setBar($("bar"), job.progress);
      $("progress-text").textContent = downloadText(job);
      if (job.state === "ready") return openEditor();
      if (job.state === "error") throw new Error(job.error);
      if (job.state === "cancelled") throw new Error("");
      await wait(POLL_MS);
      const latest = await api(`/api/jobs/${id}`);
      if (job && job.id === id) job = latest;
    }
  } catch (error) {
    job = null;
    setHash("");
    // After a reload the quality list is gone, so go back to the link instead.
    const canRetry = picked.qualities.length > 0;
    $(canRetry ? "download-problem" : "find-problem").textContent = error.message;
    $("found").hidden = !canRetry;
    $("download").hidden = false;
    $("progress").hidden = true;
  } finally {
    $("find-button").disabled = false;
  }
}

function downloadText(state) {
  if (state.wait) return waitText(`${state.site} is turning Offcut away for now.`, state.wait);
  if (state.state === "queued" || (state.state === "downloading" && !state.progress)) return "Starting…";
  if (state.state === "joining") return "Joining picture and sound…";
  const parts = [`${Math.round(state.progress * 100)}%`];
  if (state.speed) parts.push(`${megabytes(state.speed)}/s`);
  if (state.eta) parts.push(`${clock(state.eta, 0)} left`);
  return parts.join(", ");
}

$("cancel-download").addEventListener("click", () => {
  if (!job) return;
  $("progress-text").textContent = "Cancelling…";
  api(`/api/jobs/${job.id}`, "DELETE").catch(() => {});
});

// ---------- step 2: trim ----------

function openEditor() {
  duration = job.duration;
  start = 0;
  end = duration;
  $("start").hidden = true;
  $("edit").hidden = false;
  $("again").hidden = false;
  $("edit-title").textContent = job.title;
  document.title = `${job.title} – Offcut`;
  $("save-problem").textContent = "";
  $("save-done").textContent = "";
  $("frames").replaceChildren(...Array.from({ length: job.thumbs }, (_, index) => {
    const image = new Image();
    image.alt = "";
    image.draggable = false;
    image.src = local(`/api/jobs/${job.id}/thumb/${index}`);
    return image;
  }));
  $("edit-note").hidden = !job.online;
  $("edit-note").textContent = `Low-quality preview. Your clip saves in ${job.quality || "full quality"}.`;
  video.src = local(`/api/jobs/${job.id}/video`);
  $("kind-mp3").hidden = !job.sound;
  if (!job.sound) document.querySelector("[name=kind][value=mp4]").checked = true;
  describeCut();
  draw();
  $("edit-title").focus({ preventScroll: true });
}

function draw() {
  const left = (start / duration) * 100;
  const right = (end / duration) * 100;
  $("handle-start").style.left = `${left}%`;
  $("handle-end").style.left = `${right}%`;
  $("shade-left").style.width = `${left}%`;
  $("shade-right").style.width = `${100 - right}%`;
  $("keep").style.left = `${left}%`;
  $("keep").style.width = `${right - left}%`;
  for (const [name, value] of [["start", start], ["end", end]]) {
    const field = $(`${name}-time`);
    if (document.activeElement !== field) field.value = clock(value);
    field.removeAttribute("aria-invalid");
    const handle = $(`handle-${name}`);
    handle.setAttribute("aria-valuemax", duration.toFixed(1));
    handle.setAttribute("aria-valuenow", value.toFixed(1));
    handle.setAttribute("aria-valuetext", clock(value));
  }
  // Subtract the times as shown, so the length always adds up on screen.
  $("length").textContent = clock((Math.round(end * 10) - Math.round(start * 10)) / 10);
}

function drawPlayhead() {
  $("playhead").style.left = `${clamp(video.currentTime / duration, 0, 1) * 100}%`;
  $("now").textContent = clock(video.currentTime);
}

// Seeking on every pointer move floods the decoder, so keep only the newest request.
let wantedTime = null;
function seek(time) {
  wantedTime = clamp(time, 0, Math.max(0, duration - 0.04));
  if (!video.seeking) applySeek();
}
function applySeek() {
  if (wantedTime === null) return;
  const time = wantedTime;
  wantedTime = null;
  video.currentTime = time;
}
video.addEventListener("seeked", () => { applySeek(); drawPlayhead(); });

function moveMark(which, time) {
  $("save-done").textContent = "";
  if (which === "start") start = clamp(time, 0, end - MIN_CLIP);
  else end = clamp(time, start + MIN_CLIP, duration);
  draw();
}

function timeAt(clientX) {
  const box = $("strip").getBoundingClientRect();
  return clamp((clientX - box.left) / box.width, 0, 1) * duration;
}

function drag(element, onMove) {
  element.addEventListener("pointerdown", (event) => {
    if (event.button) return;
    event.stopPropagation();
    pause();
    element.setPointerCapture(event.pointerId);
    onMove(event, true);
    const move = (e) => onMove(e, false);
    const stop = () => {
      element.removeEventListener("pointermove", move);
      element.removeEventListener("pointerup", stop);
      element.removeEventListener("pointercancel", stop);
    };
    element.addEventListener("pointermove", move);
    element.addEventListener("pointerup", stop);
    element.addEventListener("pointercancel", stop);
  });
}

for (const which of ["start", "end"]) {
  const handle = $(`handle-${which}`);
  let grabbedAt = 0;  // keeps the mark from jumping to the pointer when first grabbed
  drag(handle, (event, first) => {
    const value = which === "start" ? start : end;
    if (first) {
      grabbedAt = event.clientX - handle.parentElement.getBoundingClientRect().left
        - (value / duration) * handle.parentElement.clientWidth;
    } else {
      moveMark(which, timeAt(event.clientX - grabbedAt));
    }
    seek(which === "start" ? start : end);
  });
  handle.addEventListener("keydown", (event) => {
    const value = which === "start" ? start : end;
    const step = event.shiftKey ? 1 : 0.1;
    const next = {
      ArrowLeft: value - step, ArrowDown: value - step,
      ArrowRight: value + step, ArrowUp: value + step,
      PageDown: value - 10, PageUp: value + 10,
      Home: 0, End: duration,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    event.stopPropagation();
    pause();
    moveMark(which, next);
    seek(which === "start" ? start : end);
  });

  const field = $(`${which}-time`);
  field.addEventListener("input", () => {
    const time = parseClock(field.value);
    const valid = time !== null && (which === "start" ? time <= end - MIN_CLIP : time >= start + MIN_CLIP && time <= duration + 0.1);
    if (valid) {
      moveMark(which, time);
      seek(which === "start" ? start : end);
    } else {
      field.setAttribute("aria-invalid", "true");
    }
  });
  field.addEventListener("blur", draw);
  field.addEventListener("keydown", (event) => { if (event.key === "Enter") field.blur(); });

  $(`set-${which}`).addEventListener("click", () => markHere(which));
}

function markHere(which) {
  const time = video.currentTime;
  // Marking past the other end means a new selection, so move that end out of the way.
  if (which === "start" && time > end - MIN_CLIP) end = duration;
  if (which === "end" && time < start + MIN_CLIP) start = 0;
  moveMark(which, time);
}

drag($("strip"), (event) => seek(timeAt(event.clientX)));

// ---------- playback ----------

function pause() { video.pause(); }

function togglePlay() {
  if (!video.paused) return pause();
  // Start over from the clip's beginning when the playhead is outside it.
  if (video.currentTime < start - 0.05 || video.currentTime >= end - 0.05) video.currentTime = start;
  playingClip = true;
  video.play().catch((error) => { if (error.name === "NotSupportedError") cannotPlay(); });
}

function cannotPlay() {
  if (!job) return;
  $("save-problem").textContent = job.online
    ? "The preview won't play. You can still trim by time, or choose New video and download the whole video instead."
    : "This browser can't play this video, but you can still trim it by time and save it.";
}
video.addEventListener("error", cannotPlay);

function stopAtEnd() {
  if (playingClip && video.currentTime >= end) {
    pause();
    video.currentTime = Math.min(end, duration - 0.04);
  }
  drawPlayhead();
}

function tick() {
  stopAtEnd();
  if (!video.paused) requestAnimationFrame(tick);
}

video.addEventListener("play", () => { $("play").textContent = "Pause"; requestAnimationFrame(tick); });
video.addEventListener("pause", () => { $("play").textContent = "Play clip"; playingClip = false; });
// Repaints stop while the window is covered, so the video's own clock has to check too.
video.addEventListener("timeupdate", stopAtEnd);
video.addEventListener("click", togglePlay);
$("play").addEventListener("click", togglePlay);

document.addEventListener("keydown", (event) => {
  if ($("edit").hidden || event.ctrlKey || event.metaKey || event.altKey) return;
  const key = event.key.toLowerCase();
  // Leave keys alone where the focused control already uses them.
  if (event.target.matches("input[type=text]")) return;
  if (event.target.matches("button") && key === " ") return;
  if (event.target.matches("[type=radio]") && (key === " " || key.startsWith("arrow"))) return;
  if (key === "i") markHere("start");
  else if (key === "o") markHere("end");
  else if (key === " ") togglePlay();
  else if (key === "arrowleft" || key === "arrowright") {
    pause();
    seek(video.currentTime + (key === "arrowleft" ? -1 : 1) * (event.shiftKey ? 5 : 1));
  } else return;
  event.preventDefault();
});

// ---------- save ----------

function describeCut() {
  const choice = new FormData($("save"));
  const audio = choice.get("kind") === "mp3";
  $("cut").hidden = audio;
  $("cut-hint").textContent = audio ? ""
    : choice.get("cut") === "exact" ? "Starts and ends right on your marks. Long clips take a while."
    : "Done in seconds with no quality loss, but may include a few extra seconds at the start.";
}
$("save").addEventListener("change", describeCut);
describeCut();

$("save").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (clipId) return;
  const choice = new FormData(event.target);
  $("save-problem").textContent = "";
  $("save-done").textContent = "";
  $("save-button").disabled = true;
  pause();
  try {
    let clip = await api(`/api/jobs/${job.id}/clips`, "POST", {
      start, end, kind: choice.get("kind"), exact: choice.get("cut") === "exact",
    });
    clipId = clip.id;
    while (clip.state === "working") {
      $("save-progress").hidden = false;
      setBar($("save-bar"), clip.progress);
      $("save-text").textContent = clip.wait
        ? waitText(`${job.site} is turning Offcut away for now.`, clip.wait)
        : `${job.online ? "Downloading" : "Making"} your clip, ${Math.round(clip.progress * 100)}%`;
      await wait(POLL_MS);
      clip = await api(`/api/clips/${clip.id}`);
    }
    if (clip.state === "error") throw new Error(clip.error);
    if (clip.state === "ready") {
      const link = document.createElement("a");
      link.href = local(`/api/clips/${clip.id}/file`);
      link.download = clip.name;
      document.body.append(link);
      link.click();
      link.remove();
      $("save-done").textContent = `Saved to your downloads: ${clip.name} (${megabytes(clip.size)})`;
    }
  } catch (error) {
    $("save-problem").textContent = error.message;
  } finally {
    clipId = null;
    $("save-progress").hidden = true;
    $("save-button").disabled = false;
  }
});

$("cancel-save").addEventListener("click", () => {
  if (clipId) api(`/api/clips/${clipId}`, "DELETE").catch(() => {});
});

// ---------- starting over and reloading ----------

$("again").addEventListener("click", () => {
  if (clipId) api(`/api/clips/${clipId}`, "DELETE").catch(() => {});
  pause();
  video.removeAttribute("src");
  video.load();
  job = null;
  found = null;
  setHash("");
  document.title = "Offcut";
  $("edit").hidden = true;
  $("again").hidden = true;
  $("found").hidden = true;
  $("start").hidden = false;
  $("url").value = "";
  $("url").focus();
});

connect();

// Reloading the page brings back the video that was open.
(async () => {
  const id = location.hash.slice(1);
  if (!/^[0-9a-f]{32}$/.test(id)) return;
  try {
    const saved = await api(`/api/jobs/${id}`);
    if (saved.state === "error" || saved.state === "cancelled") return setHash("");
    job = saved;
    if (job.state === "ready") return openEditor();
    showFound({
      id: null, site: "",
      videos: [{ title: job.title, channel: "", duration: job.duration, cover: job.cover, qualities: [] }],
    });
    followDownload();
  } catch {
    setHash("");
  }
})();
