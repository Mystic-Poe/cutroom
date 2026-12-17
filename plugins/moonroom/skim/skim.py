#!/usr/bin/env python3
"""moonroom skim: turn a project folder of footage, audio and notes into a shot index,
then into storyboard options, rough cuts and HyperFrames compositions.

Everything it writes goes under <project>/skim/. Source media is only ever read.
Needs ffmpeg/ffprobe. Optional: opencv-python + numpy (quality scores, contact sheets),
faster-whisper (transcripts), a running Ollama with a vision model (shot descriptions).

Subcommands:
  init        write skim/config.json with defaults
  scan        shots, quality, stills, audio events, transcripts, notes -> skim/index.json
  describe    fill each kept shot's "looks" (ollama | sheets for Claude | --import JSON)
  emotion     tone per line: voice features (openSMILE/Parselmouth), optional models, Claude worksheet; flags sarcasm/deadpan
  learn       train your personal voice-tone model from the lines you and Claude have labelled
  search      keyword search over the index
  storyboard  render skim/storyboard.html from skim/options.json
  cut         ffmpeg rough cut of one option -> skim/out/<id>-rough.mp4
  hyperframes HyperFrames composition of one option -> skim/hyperframes/<id>/index.html
  status      what has been done so far
"""
import argparse
import base64
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

MEDIA_EXT = {".mp4", ".mov", ".mkv", ".m4v", ".avi", ".webm", ".mts", ".mxf"}
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".flac", ".aac", ".ogg"}
NOTE_EXT = {".md", ".txt"}
SKIP_DIRS = {"skim", ".git", "node_modules", "renders", "out"}

DEFAULTS = {
    "media_dirs": ["raw", "clips", "."],
    "notes_dirs": ["notes"],
    "scene_threshold": 10.0,
    "min_shot_sec": 1.0,
    "max_shot_sec": 12.0,
    "stills_per_shot": 3,
    "still_width": 640,
    "quality": {"min_sharpness": 60.0, "min_brightness": 25.0, "max_brightness": 235.0, "max_shake": 18.0},
    "silence_db": -35,
    "silence_min_sec": 0.8,
    "spike_lu": 8.0,
    "transcribe": True,
    "whisper_model": "small",
    "vision": {"backend": "ollama", "ollama_url": "http://127.0.0.1:11434", "model": "qwen2.5vl:7b"},
    "sheet": {"cols": 4, "rows": 3, "cell_width": 480},
    "export": {"fps": 30, "format": "16:9"},
    "emotion": {"voice_model": "iic/emotion2vec_plus_base", "face_model": "enet_b0_8_best_afew"},
}
FORMATS = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080), "4:5": (1080, 1350)}
LAUGH_RE = re.compile(r"(\[(laughter|laughs?|laughing)\]|\((laughs?|laughing|laughter)\)|\b(ha){2,}\b|\bhaha+\b|\blol\b)", re.I)

# ---------- small helpers ----------

def log(msg):
    print(msg, file=sys.stderr, flush=True)


def die(msg, code=1):
    log(f"skim: {msg}")
    sys.exit(code)


def run(cmd, check=True):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed ({r.returncode}): {r.stderr.strip()[-400:]}")
    return r


def need(tool):
    if not shutil.which(tool):
        die(f"{tool} not found on PATH")


def try_import(name):
    try:
        return __import__(name)
    except Exception:
        return None


def tc(sec):
    sec = max(0.0, float(sec))
    m, s = divmod(sec, 60)
    h, m = divmod(int(m), 60)
    return f"{h}:{m:02d}:{s:05.2f}" if h else f"{m}:{s:05.2f}"


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def read_json(path, fallback=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return fallback


def deep_merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = deep_merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


class Project:
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.skim = os.path.join(self.root, "skim")
        self.config = deep_merge(DEFAULTS, read_json(self.p("config.json"), {}))

    def p(self, *parts):
        return os.path.join(self.skim, *parts)

    def rel(self, path):
        return os.path.relpath(path, self.root)

    def index(self):
        idx = read_json(self.p("index.json"))
        if not idx:
            die("no skim/index.json yet; run `moonroom-skim scan` first")
        return idx

    def progress(self, stage, done, total, current=""):
        write_json(self.p("progress.json"), {"stage": stage, "done": done, "total": total, "current": current, "ts": time.time()})
        log(f"[{stage}] {done}/{total} {current}")

# ---------- probing ----------

def probe(path):
    r = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path])
    data = json.loads(r.stdout)
    v = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    fmt = data.get("format", {})
    dur = float(fmt.get("duration") or (v or a or {}).get("duration") or 0)
    fps = None
    vfr = False
    if v:
        def ratio(x):
            try:
                n, d = x.split("/")
                return float(n) / float(d) if float(d) else None
            except Exception:
                return None
        r_fr, avg = ratio(v.get("r_frame_rate", "0/0")), ratio(v.get("avg_frame_rate", "0/0"))
        fps = avg or r_fr
        vfr = bool(r_fr and avg and abs(r_fr - avg) > 0.01)
    created = (fmt.get("tags") or {}).get("creation_time") or ((v or {}).get("tags") or {}).get("creation_time")
    return {
        "duration": round(dur, 3),
        "fps": round(fps, 3) if fps else None,
        "vfr": vfr,
        "width": v.get("width") if v else None,
        "height": v.get("height") if v else None,
        "has_video": bool(v),
        "has_audio": bool(a),
        "created": created,
    }


def find_media(proj):
    seen, out = set(), []
    for d in proj.config["media_dirs"]:
        base = os.path.normpath(os.path.join(proj.root, d))
        if not os.path.isdir(base):
            continue
        walker = [(base, [], [f for f in os.listdir(base) if os.path.isfile(os.path.join(base, f))])] if d == "." else os.walk(base)
        for dirpath, dirnames, files in walker:
            dirnames[:] = [x for x in dirnames if x not in SKIP_DIRS and not x.startswith(".")]
            for name in sorted(files):
                ext = os.path.splitext(name)[1].lower()
                full = os.path.realpath(os.path.join(dirpath, name))
                if (ext in MEDIA_EXT or ext in AUDIO_EXT) and full not in seen:
                    seen.add(full)
                    out.append(os.path.join(dirpath, name))
    return out


def clip_id(path, used):
    stem = re.sub(r"[^A-Za-z0-9]+", "_", os.path.splitext(os.path.basename(path))[0]).strip("_") or "clip"
    cid, n = stem, 2
    while cid in used:
        cid, n = f"{stem}_{n}", n + 1
    used.add(cid)
    return cid

# ---------- shots ----------

def detect_cuts(path, threshold):
    r = run(["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-an",
             "-vf", f"scale=320:-2,scdet=threshold={threshold},metadata=print:key=lavfi.scd.time",
             "-f", "null", "-"], check=False)
    cuts = sorted({float(m.group(1)) for m in re.finditer(r"lavfi\.scd\.time=([0-9.]+)", r.stderr)})
    return cuts


def make_shots(cuts, duration, min_len, max_len):
    bounds = [0.0] + [c for c in cuts if 0 < c < duration] + [duration]
    raw = [(a, b) for a, b in zip(bounds, bounds[1:]) if b > a]
    # Fold flash-frames and stutters into a neighbour: the previous shot, or the next one for the first.
    i = 0
    while len(raw) > 1 and i < len(raw):
        a, b = raw[i]
        if b - a >= min_len:
            i += 1
        elif i == 0:
            raw[0:2] = [(a, raw[1][1])]
        else:
            raw[i - 1:i + 1] = [(raw[i - 1][0], b)]
            i -= 1
    shots = []
    for a, b in raw:
        n = max(1, math.ceil((b - a) / max_len))
        step = (b - a) / n
        for i in range(n):
            shots.append((round(a + i * step, 3), round(a + (i + 1) * step, 3)))
    return shots

# ---------- stills and quality ----------

def extract_still(path, t, out, width):
    if os.path.exists(out):
        return True
    os.makedirs(os.path.dirname(out), exist_ok=True)
    r = run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-n", "-ss", f"{t:.3f}", "-i", path,
             "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "3", out], check=False)
    return r.returncode == 0 and os.path.exists(out)


def quality(stills, cv2, np):
    """Sharpness (variance of Laplacian), brightness (mean luma), shake (mean frame-to-frame shift in px)."""
    if not cv2 or not stills:
        return {"sharpness": None, "brightness": None, "shake": None}
    grays = [g for g in (cv2.imread(s, cv2.IMREAD_GRAYSCALE) for s in stills) if g is not None]
    if not grays:
        return {"sharpness": None, "brightness": None, "shake": None}
    sharp = float(np.median([cv2.Laplacian(g, cv2.CV_64F).var() for g in grays]))
    bright = float(np.mean([g.mean() for g in grays]))
    shake = None
    if len(grays) > 1:
        shifts = []
        for a, b in zip(grays, grays[1:]):
            if a.shape != b.shape:
                continue
            (dx, dy), _ = cv2.phaseCorrelate(np.float32(a), np.float32(b))
            shifts.append(math.hypot(dx, dy))
        shake = float(np.mean(shifts)) if shifts else None
    return {"sharpness": round(sharp, 1), "brightness": round(bright, 1), "shake": round(shake, 2) if shake is not None else None}


def judge(q, rules):
    reasons = []
    if q["sharpness"] is not None and q["sharpness"] < rules["min_sharpness"]:
        reasons.append("soft")
    if q["brightness"] is not None and q["brightness"] < rules["min_brightness"]:
        reasons.append("dark")
    if q["brightness"] is not None and q["brightness"] > rules["max_brightness"]:
        reasons.append("blown out")
    # Movement between stills is only a hint (pans and action move frames too), so it flags but never drops a shot.
    flags = ["moving"] if q["shake"] is not None and q["shake"] > rules["max_shake"] else []
    return {"keep": not reasons, "why_not": reasons, "flags": flags}

# ---------- audio ----------

def audio_events(path, cfg):
    events = []
    r = run(["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-vn",
             "-af", f"silencedetect=noise={cfg['silence_db']}dB:d={cfg['silence_min_sec']},ebur128=framelog=verbose",
             "-f", "null", "-"], check=False)
    start = None
    for line in r.stderr.splitlines():
        m = re.search(r"silence_start: ([0-9.]+)", line)
        if m:
            start = float(m.group(1))
            continue
        m = re.search(r"silence_end: ([0-9.]+)", line)
        if m and start is not None:
            events.append({"type": "silence", "start": round(start, 2), "end": round(float(m.group(1)), 2)})
            start = None
    loud = [(float(m.group(1)), float(m.group(2))) for m in re.finditer(r"t:\s*([0-9.]+).*?S:\s*(-?[0-9.]+)", r.stderr)]
    vals = sorted(v for _, v in loud if v > -70)
    if vals:
        base = vals[len(vals) // 2]
        last = -10.0
        for t, v in loud:
            if v > -70 and v - base >= cfg["spike_lu"] and t - last > 2.0:
                events.append({"type": "spike", "start": round(t, 2), "lu_over": round(v - base, 1)})
                last = t
    return sorted(events, key=lambda e: e["start"])

# ---------- transcripts ----------

def parse_srt_like(text):
    segs = []
    pat = re.compile(r"(\d+:)?(\d{1,2}):(\d{2})[.,](\d{1,3})\s*-->\s*(\d+:)?(\d{1,2}):(\d{2})[.,](\d{1,3})")
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = pat.search(lines[i])
        if m:
            def secs(h, mm, ss, ms):
                return (int(h[:-1]) if h else 0) * 3600 + int(mm) * 60 + int(ss) + int(ms.ljust(3, "0")) / 1000
            a = secs(*m.group(1, 2, 3, 4))
            b = secs(*m.group(5, 6, 7, 8))
            body = []
            i += 1
            while i < len(lines) and lines[i].strip():
                body.append(lines[i].strip())
                i += 1
            segs.append({"start": round(a, 2), "end": round(b, 2), "text": " ".join(body)})
        i += 1
    return segs


def sidecar_transcript(path, proj):
    stem = os.path.splitext(path)[0]
    base = os.path.splitext(os.path.basename(path))[0]
    candidates = [stem + e for e in (".json", ".srt", ".vtt")] + [proj.p("transcripts", base + e) for e in (".json", ".srt", ".vtt")]
    for c in candidates:
        if not os.path.exists(c):
            continue
        if c.endswith(".json"):
            data = read_json(c, {})
            segs = data.get("segments") if isinstance(data, dict) else data
            if isinstance(segs, list):
                return [{"start": round(float(s["start"]), 2), "end": round(float(s["end"]), 2), "text": str(s.get("text", "")).strip()} for s in segs if "start" in s]
        else:
            with open(c, errors="replace") as f:
                return parse_srt_like(f.read())
    return None


def whisper_transcript(path, model_name, _cache={}):
    fw = try_import("faster_whisper")
    if not fw:
        return None
    if model_name not in _cache:
        _cache[model_name] = fw.WhisperModel(model_name, device="auto", compute_type="auto")
    segments, _ = _cache[model_name].transcribe(path, vad_filter=True)
    return [{"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()} for s in segments]

# ---------- notes ----------

NOTE_CLOCK = re.compile(r"^\s*[-*]?\s*\[?(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(am|pm)?\]?\s*[-–:]?\s*(.+)$", re.I)
NOTE_AT = re.compile(r"^\s*[-*]?\s*([\w.\-]+\.(?:mp4|mov|mkv|m4v|wav|mp3|m4a))\s*@\s*(\d+):(\d{2}(?:\.\d+)?)\s*[-–:]?\s*(.+)$", re.I)
NOTE_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def read_notes(proj):
    """Two forms: `clip.mp4 @ 1:23 text` (position in a clip) and `14:32 text` (wall clock, matched by recording time;
    the day comes from a YYYY-MM-DD in the file name or a heading, else the file's mtime)."""
    notes = []
    for d in proj.config["notes_dirs"]:
        base = os.path.join(proj.root, d)
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base)):
            if os.path.splitext(name)[1].lower() not in NOTE_EXT:
                continue
            path = os.path.join(base, name)
            m = NOTE_DATE.search(name)
            day = m.group(1) if m else datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d")
            with open(path, errors="replace") as f:
                for line in f:
                    h = NOTE_DATE.search(line) if line.lstrip().startswith("#") else None
                    if h:
                        day = h.group(1)
                        continue
                    m = NOTE_AT.match(line)
                    if m:
                        notes.append({"file": name, "clip_name": m.group(1), "pos": int(m.group(2)) * 60 + float(m.group(3)), "text": m.group(4).strip()})
                        continue
                    m = NOTE_CLOCK.match(line)
                    if m:
                        hh, mm, ss, ampm, text = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), (m.group(4) or "").lower(), m.group(5).strip()
                        if ampm == "pm" and hh < 12:
                            hh += 12
                        if ampm == "am" and hh == 12:
                            hh = 0
                        try:
                            local = datetime.strptime(f"{day} {hh:02d}:{mm:02d}:{ss:02d}", "%Y-%m-%d %H:%M:%S")
                        except ValueError:
                            continue
                        notes.append({"file": name, "wall": local.astimezone().isoformat(), "text": text})
    return notes


def attach_notes(clips, notes):
    for n in notes:
        target, pos = None, None
        if "clip_name" in n:
            target = next((c for c in clips if os.path.basename(c["file"]).lower() == n["clip_name"].lower()), None)
            pos = n["pos"]
        else:
            t = datetime.fromisoformat(n["wall"])
            for c in clips:
                if not c.get("created"):
                    continue
                try:
                    start = datetime.fromisoformat(c["created"].replace("Z", "+00:00"))
                except ValueError:
                    continue
                if start <= t <= start + timedelta(seconds=c["duration"] + 5):
                    target, pos = c, (t - start).total_seconds()
                    break
        if not target:
            n["unmatched"] = True
            continue
        if not target["shots"]:
            n["unmatched"] = True
            continue
        inside = [s for s in target["shots"] if s["in"] <= pos < s["out"]]
        shot = inside[0] if inside else min(target["shots"], key=lambda s: min(abs(pos - s["in"]), abs(pos - s["out"])))
        shot.setdefault("notes", []).append(n["text"])
    return [n for n in notes if n.get("unmatched")]

# ---------- scan ----------

def cmd_init(args):
    proj = Project(args.project)
    path = proj.p("config.json")
    if os.path.exists(path) and not args.force:
        print(f"{proj.rel(path)} already exists")
        return
    write_json(path, DEFAULTS)
    print(f"wrote {proj.rel(path)}")


def cmd_scan(args):
    need("ffmpeg")
    need("ffprobe")
    proj = Project(args.project)
    cfg = proj.config
    cv2, np = try_import("cv2"), try_import("numpy")
    if not cv2:
        log("opencv not installed: quality scores skipped (pip install opencv-python-headless numpy)")
    old = read_json(proj.p("index.json"), {}) if not args.force else {}
    old_clips = {c["file"]: c for c in old.get("clips", [])}
    media = find_media(proj)
    if not media:
        die(f"no media found in {', '.join(cfg['media_dirs'])} under {proj.root}")
    used, clips = set(), []
    for i, path in enumerate(media, 1):
        rel = proj.rel(path)
        proj.progress("scan", i - 1, len(media), rel)
        info = probe(path)
        prev = old_clips.get(rel)
        if prev and prev.get("mtime") == os.path.getmtime(path) and not args.force:
            used.add(prev["id"])
            clips.append(prev)
            continue
        cid = clip_id(path, used)
        clip = {"id": cid, "file": rel, "mtime": os.path.getmtime(path), **info, "shots": [], "audio": [], "transcript": []}
        if info["vfr"]:
            log(f"{rel}: variable frame rate (avg {info['fps']}); cut and export conform to {cfg['export']['fps']} fps")
        spans = make_shots(detect_cuts(path, cfg["scene_threshold"]) if info["has_video"] else [], info["duration"], cfg["min_shot_sec"], cfg["max_shot_sec"])
        for n, (a, b) in enumerate(spans, 1):
            sid = f"{cid}_s{n:03d}"
            shot = {"id": sid, "in": a, "out": b, "dur": round(b - a, 3), "stills": [], "looks": None, "kind": [], "said": "", "audio": [], "notes": []}
            if info["has_video"]:
                k = max(1, cfg["stills_per_shot"])
                for j in range(k):
                    t = a + (b - a) * (j + 1) / (k + 1)
                    out = proj.p("stills", cid, f"{sid}_{j + 1}.jpg")
                    if extract_still(path, t, out, cfg["still_width"]):
                        shot["stills"].append(proj.rel(out))
                q = quality([os.path.join(proj.root, s) for s in shot["stills"]], cv2, np)
                shot["quality"] = {**q, **judge(q, cfg["quality"])}
            else:
                shot["quality"] = {"keep": True, "why_not": [], "flags": []}
                shot["kind"] = ["audio"]
            clip["shots"].append(shot)
        if info["has_audio"]:
            clip["audio"] = audio_events(path, cfg)
            segs = sidecar_transcript(path, proj)
            if segs is None and cfg["transcribe"]:
                segs = whisper_transcript(path, cfg["whisper_model"])
                if segs is None:
                    log(f"{rel}: no transcript (add a .srt/.json sidecar or pip install faster-whisper)")
            clip["transcript"] = segs or []
            for s in clip["transcript"]:
                if LAUGH_RE.search(s["text"]):
                    clip["audio"].append({"type": "laughter", "start": s["start"], "source": "transcript"})
        for shot in clip["shots"]:
            shot["said"] = " ".join(s["text"] for s in clip["transcript"] if s["end"] > shot["in"] and s["start"] < shot["out"]).strip()
            shot["audio"] = [e["type"] for e in clip["audio"] if shot["in"] <= e["start"] < shot["out"]]
            if "laughter" in shot["audio"] and "funny" not in shot["kind"]:
                shot["kind"].append("funny")
        clips.append(clip)
    proj.progress("scan", len(media), len(media), "notes")
    for c in clips:
        for s in c["shots"]:
            s["notes"] = []
    unmatched = attach_notes(clips, read_notes(proj))
    for c in clips:
        for s in c["shots"]:
            s["score"] = score(s)
    idx = {"version": 1, "project": proj.root, "scanned": datetime.now(timezone.utc).isoformat(), "clips": clips, "unmatched_notes": unmatched}
    write_json(proj.p("index.json"), idx)
    proj.progress("scan", len(media), len(media), "done")
    shots = [s for c in clips for s in c["shots"]]
    kept = [s for s in shots if s["quality"]["keep"]]
    print(f"{len(clips)} clips, {len(shots)} shots, {len(kept)} kept, {sum(1 for s in shots if s['notes'])} with notes"
          + (f", {len(unmatched)} notes unmatched" if unmatched else "") + f" -> {proj.rel(proj.p('index.json'))}")


def score(s):
    """Rough 0..1 usefulness: quality gate, then notes, laughs, speech and descriptions push it up."""
    if not s["quality"]["keep"]:
        return 0.0
    v = 0.3
    q = s["quality"]
    if q.get("sharpness"):
        v += min(q["sharpness"], 400) / 400 * 0.2
    if s.get("notes"):
        v += 0.25
    if "laughter" in s.get("audio", []):
        v += 0.15
    if (s.get("emotion") or {}).get("flags"):
        v += 0.1  # mismatches (sarcasm, deadpan) are often the best bits
    if s.get("said"):
        v += 0.05
    if s.get("looks"):
        v += 0.05
    return round(min(v, 1.0), 3)


def all_shots(idx, kept_only=False):
    for c in idx["clips"]:
        for s in c["shots"]:
            if not kept_only or s["quality"]["keep"]:
                yield c, s


def shot_by_id(idx):
    return {s["id"]: (c, s) for c, s in all_shots(idx)}

# ---------- describe ----------

DESCRIBE_PROMPT = ("You are logging footage for a video editor. Describe this frame in JSON only: "
                   '{"looks": "<one line: shot size, subject, action, light, camera move, mood>", '
                   '"kind": [<any of "a-roll","b-roll","establishing","detail","people","nature","tech","funny","text-on-screen">]}')


def ollama_describe(cfg, image_path):
    with open(image_path, "rb") as f:
        img = base64.b64encode(f.read()).decode()
    body = json.dumps({"model": cfg["model"], "prompt": DESCRIBE_PROMPT, "images": [img], "stream": False, "format": "json",
                       "options": {"temperature": 0.2}}).encode()
    req = urllib.request.Request(cfg["ollama_url"].rstrip("/") + "/api/generate", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        text = json.loads(r.read().decode()).get("response", "")
    try:
        data = json.loads(text)
    except ValueError:
        data = {"looks": text.strip()[:240], "kind": []}
    return str(data.get("looks", "")).strip(), [str(k) for k in data.get("kind", []) if isinstance(k, str)]


def make_sheets(proj, idx, shots, cv2, np):
    sc = proj.config["sheet"]
    per = sc["cols"] * sc["rows"]
    out_dir = proj.p("sheets")
    os.makedirs(out_dir, exist_ok=True)
    manifest = []
    for n in range(0, len(shots), per):
        batch = shots[n:n + per]
        name = f"sheet_{n // per + 1:03d}.jpg"
        cw = sc["cell_width"]
        ch = cw * 9 // 16
        rows_used = math.ceil(len(batch) / sc["cols"])
        canvas = np.zeros((ch * rows_used, cw * sc["cols"], 3), dtype=np.uint8)
        for k, (_, s) in enumerate(batch):
            img = cv2.imread(os.path.join(proj.root, s["stills"][len(s["stills"]) // 2])) if s["stills"] else None
            r_, c_ = divmod(k, sc["cols"])
            if img is not None:
                h, w = img.shape[:2]
                scale = min(cw / w, ch / h)
                img = cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
                y0 = r_ * ch + (ch - img.shape[0]) // 2
                x0 = c_ * cw + (cw - img.shape[1]) // 2
                canvas[y0:y0 + img.shape[0], x0:x0 + img.shape[1]] = img
            label = f"{k + 1}: {s['id']}"
            cv2.rectangle(canvas, (c_ * cw, r_ * ch), (c_ * cw + 12 + 11 * len(label), r_ * ch + 26), (0, 0, 0), -1)
            cv2.putText(canvas, label, (c_ * cw + 6, r_ * ch + 19), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (90, 200, 255), 1, cv2.LINE_AA)
        cv2.imwrite(os.path.join(out_dir, name), canvas, [cv2.IMWRITE_JPEG_QUALITY, 85])
        manifest.append({"sheet": proj.rel(os.path.join(out_dir, name)), "cells": [s["id"] for _, s in batch]})
    return manifest


def cmd_describe(args):
    proj = Project(args.project)
    idx = proj.index()
    by_id = shot_by_id(idx)
    if args.import_file:
        data = read_json(args.import_file)
        if not isinstance(data, dict):
            die(f"{args.import_file}: expected {{shot_id: {{looks, kind}}}}")
        n = 0
        for sid, d in data.items():
            if sid in by_id:
                _, s = by_id[sid]
                s["looks"] = str(d.get("looks", "")).strip() if isinstance(d, dict) else str(d)
                if isinstance(d, dict):
                    s["kind"] = sorted(set(s["kind"]) | {str(k) for k in d.get("kind", [])})
                s["score"] = score(s)
                n += 1
        write_json(proj.p("index.json"), idx)
        print(f"imported {n} descriptions ({len(data) - n} unknown ids ignored)")
        return
    todo = [(c, s) for c, s in all_shots(idx, kept_only=True) if s["stills"] and (args.redo or not s.get("looks"))]
    if args.limit:
        todo = todo[: args.limit]
    if not todo:
        print("nothing to describe")
        return
    backend = args.backend or proj.config["vision"]["backend"]
    if backend == "sheets":
        cv2, np = try_import("cv2"), try_import("numpy")
        if not cv2:
            die("contact sheets need opencv-python-headless and numpy")
        manifest = make_sheets(proj, idx, todo, cv2, np)
        write_json(proj.p("sheets", "manifest.json"), manifest)
        print(f"{len(manifest)} contact sheets for {len(todo)} shots -> {proj.rel(proj.p('sheets'))}/")
        print("Read each sheet, then write {shot_id: {looks, kind}} to a JSON file and run: moonroom-skim describe --import <file>")
        return
    if backend != "ollama":
        die(f"unknown backend {backend}")
    vcfg = proj.config["vision"]
    try:
        urllib.request.urlopen(vcfg["ollama_url"].rstrip("/") + "/api/tags", timeout=5).read()
    except Exception as e:
        die(f"Ollama not reachable at {vcfg['ollama_url']} ({e}); start it or use --backend sheets")
    for i, (c, s) in enumerate(todo, 1):
        proj.progress("describe", i - 1, len(todo), s["id"])
        still = os.path.join(proj.root, s["stills"][len(s["stills"]) // 2])
        try:
            s["looks"], kinds = ollama_describe(vcfg, still)
            s["kind"] = sorted(set(s["kind"]) | set(kinds))
            s["score"] = score(s)
        except Exception as e:
            log(f"{s['id']}: describe failed: {e}")
        if i % 10 == 0:
            write_json(proj.p("index.json"), idx)
    write_json(proj.p("index.json"), idx)
    proj.progress("describe", len(todo), len(todo), "done")
    print(f"described {len(todo)} shots with {vcfg['model']}")

# ---------- emotion ----------
# Three readings per transcript segment: words (what's said), voice (how it sounds), face (how it looks).
# Agreement makes a solid tag; disagreement between a positive and a negative reading is the sarcasm/irony hint.
# Claude alone covers words + faces (contact sheets) + CPU prosody; local models add real voice tone and better faces.

POSITIVE = {"happy", "joy", "amused", "amusement", "excited", "excitement", "love", "admiration", "approval", "gratitude",
            "optimism", "pride", "relief", "playful", "warm", "delighted", "content"}
NEGATIVE = {"angry", "anger", "annoyed", "annoyance", "sad", "sadness", "disgusted", "disgust", "fearful", "fear",
            "disappointed", "disappointment", "disapproval", "frustrated", "grief", "nervous", "contempt", "bored", "irritated"}
NEUTRALISH = {"neutral", "calm", "flat", "deadpan", "other", "unknown", "<unk>"}
# emotion2vec labels look like "生气/angry"; keep the English half.
VOICE_ALIASES = {"angry": "angry", "happy": "happy", "sad": "sad", "neutral": "neutral", "fearful": "fearful",
                 "surprised": "surprised", "disgusted": "disgusted", "other": "other", "unknown": "unknown"}


def valence(label):
    if not label:
        return 0
    label = str(label).lower().split("/")[-1].strip()
    if label in POSITIVE:
        return 1
    if label in NEGATIVE:
        return -1
    return 0


def seg_key(clip, seg):
    return f"{clip['id']}@{seg['start']:.2f}"


def segment_pcm(path, start, end, rate=16000):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{max(0.05, end - start):.3f}",
                        "-i", path, "-vn", "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"], capture_output=True)
    return r.stdout if r.returncode == 0 else b""


def prosody(pcm, text, dur, np, rate=16000):
    """Cheap, CPU-only tone hints: loudness, loudness swing, pitch and pitch swing, words per second.
    'flat' means little pitch and loudness movement: deadpan, tired, or reading."""
    words = len(re.findall(r"\w+", text))
    out = {"wps": round(words / dur, 2) if dur > 0 else None, "db": None, "db_swing": None, "pitch": None, "pitch_swing": None, "style": None}
    if not np or len(pcm) < rate // 5 * 2:
        return out
    x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    hop, win = rate // 100, rate // 25  # 10 ms hop, 40 ms window
    frames = np.lib.stride_tricks.sliding_window_view(x, win)[::hop]
    rms = np.sqrt((frames ** 2).mean(axis=1) + 1e-12)
    db = 20 * np.log10(rms)
    voiced = db > (db.max() - 30)
    pitches = []
    lo, hi = rate // 500, rate // 70  # 70..500 Hz
    for f in frames[voiced][::3]:
        f = f - f.mean()
        ac = np.correlate(f, f, mode="full")[win - 1:]
        if ac[0] <= 0:
            continue
        seg = ac[lo:hi]
        k = int(np.argmax(seg))
        if seg[k] / ac[0] > 0.35:
            pitches.append(rate / (lo + k))
    out["db"] = round(float(np.median(db[voiced])), 1) if voiced.any() else None
    out["db_swing"] = round(float(np.percentile(db[voiced], 90) - np.percentile(db[voiced], 10)), 1) if voiced.sum() > 5 else None
    if len(pitches) >= 5:
        p = np.array(pitches)
        out["pitch"] = round(float(np.median(p)), 1)
        out["pitch_swing"] = round(float(np.std(np.log2(p)) * 12), 2)  # semitones
    if out["pitch_swing"] is not None and out["db_swing"] is not None:
        if out["pitch_swing"] < 1.2 and out["db_swing"] < 9:
            out["style"] = "flat"
        elif out["pitch_swing"] > 3.0 or out["db_swing"] > 18:
            out["style"] = "animated"
        else:
            out["style"] = "normal"
    return out


def models_available():
    return {"voice": bool(try_import("funasr")), "face": bool(try_import("hsemotion"))}


def voice_model(cfg, _cache={}):
    if "m" not in _cache:
        funasr = try_import("funasr")
        _cache["m"] = funasr.AutoModel(model=cfg.get("voice_model", "iic/emotion2vec_plus_base"), disable_update=True) if funasr else None
    return _cache["m"]


def voice_emotion(cfg, wav_path):
    m = voice_model(cfg)
    if not m:
        return None
    res = m.generate(wav_path, granularity="utterance", extract_embedding=False)
    if not res:
        return None
    labels, scores = res[0].get("labels", []), res[0].get("scores", [])
    if not labels:
        return None
    k = max(range(len(scores)), key=lambda i: scores[i])
    label = str(labels[k]).split("/")[-1].strip().lower()
    return {"label": VOICE_ALIASES.get(label, label), "score": round(float(scores[k]), 3), "by": "emotion2vec"}


def face_emotion(cfg, still, cv2, _cache={}):
    hs = try_import("hsemotion")
    if not hs or not cv2:
        return None
    if "rec" not in _cache:
        from hsemotion.facial_emotions import HSEmotionRecognizer
        _cache["rec"] = HSEmotionRecognizer(model_name=cfg.get("face_model", "enet_b0_8_best_afew"), device="cpu")
        _cache["det"] = cv2.CascadeClassifier(os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml"))
    img = cv2.imread(still)
    if img is None:
        return None
    faces = _cache["det"].detectMultiScale(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), 1.1, 5, minSize=(48, 48))
    if len(faces) == 0:
        return None
    x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
    label, scores = _cache["rec"].predict_emotions(cv2.cvtColor(img[y:y + h, x:x + w], cv2.COLOR_BGR2RGB), logits=False)
    return {"label": str(label).lower(), "score": round(float(max(scores)), 3), "by": "hsemotion"}


def fuse(reading):
    """reading: {words, voice, face, prosody, laugh} -> tags and flags."""
    labels = {k: (reading.get(k) or {}).get("label") if isinstance(reading.get(k), dict) else reading.get(k) for k in ("words", "voice", "face")}
    vals = {k: valence(v) for k, v in labels.items() if v}
    tags = sorted({str(v).lower().split("/")[-1] for v in labels.values() if v and str(v).lower() not in NEUTRALISH})
    flags = []
    style = (reading.get("prosody") or {}).get("style")
    pos = [k for k, v in vals.items() if v > 0]
    neg = [k for k, v in vals.items() if v < 0]
    if pos and neg:
        flags.append(f"mismatch: {'+'.join(pos)} positive vs {'+'.join(neg)} negative (sarcasm/irony?)")
    elif vals.get("words", 0) > 0 and style == "flat" and not reading.get("laugh"):
        flags.append("mismatch: positive words, flat delivery (deadpan/sarcasm?)")
    if flags:
        tags.append("possible-sarcasm")
    if style == "flat" and not tags:
        tags.append("deadpan")
    if style == "animated":
        tags.append("animated")
    agree = len(vals) >= 2 and (len(set(vals.values())) == 1)
    return {"labels": {k: v for k, v in labels.items() if v}, "tags": sorted(set(tags)), "flags": flags,
            "confidence": "high" if agree and len(vals) >= 2 else ("low" if len(vals) <= 1 else "mixed")}


EMO_KINDS = {"angry", "possible-sarcasm", "deadpan", "sad", "excited", "amused", "happy", "surprised", "annoyed", "animated"}


def roll_up(idx):
    for c in idx["clips"]:
        for s in c["shots"]:
            segs = [g for g in c.get("transcript", []) if g["end"] > s["in"] and g["start"] < s["out"] and g.get("emotion")]
            face = s.get("face")
            tags, flags = set(), []
            for g in segs:
                tags |= set(g["emotion"]["tags"])
                flags += g["emotion"]["flags"]
            if face and face.get("label") and face["label"] not in NEUTRALISH:
                tags.add(face["label"])
            s["kind"] = [k for k in s["kind"] if k not in EMO_KINDS]  # re-derived every time, never stale
            if segs or face:
                s["emotion"] = {"tags": sorted(tags), "flags": flags[:4]}
                s["kind"] += [t for t in sorted(tags) if t in EMO_KINDS]


def cmd_emotion(args):
    need("ffmpeg")
    proj = Project(args.project)
    idx = proj.index()
    by_key = {seg_key(c, g): (c, g) for c in idx["clips"] for g in c.get("transcript", [])}
    if args.import_file:
        data = read_json(args.import_file)
        if not isinstance(data, dict):
            die(f"{args.import_file}: expected {{segment_key: {{words, face, voice?}}}}")
        shots = shot_by_id(idx)
        n = 0
        labelled = []
        for key, d in data.items():
            if key in shots and isinstance(d, dict) and d.get("face"):
                shots[key][1]["face"] = {"label": str(d["face"]).lower(), "by": "claude"}
                n += 1
                continue
            if key not in by_key or not isinstance(d, dict):
                continue
            c, g = by_key[key]
            for k in ("words", "voice", "face", "tone"):
                if d.get(k):
                    g.setdefault("reading", {})[k] = {"label": str(d[k]).lower(), "by": "claude"}
            labelled.append(key)
            if d.get("note"):
                g.setdefault("reading", {})["note"] = str(d["note"])[:160]
            n += 1
        idx = _fuse_all(idx)
        write_json(proj.p("index.json"), idx)
        learned = record_labels(proj, idx, labelled, args.speaker)
        print(f"imported {n} readings; {learned} tone labels added to the '{args.speaker}' voice training set")
        return

    np, cv2 = try_import("numpy"), try_import("cv2")
    have = models_available()
    backend = args.backend
    if backend == "auto":
        backend = "models" if have["voice"] or have["face"] else "claude"
    if backend == "models" and not (have["voice"] or have["face"]):
        die("no emotion models installed (pip install funasr for voice, hsemotion for faces); use --backend claude")
    ecfg = proj.config.get("emotion", {})
    segs = [(c, g) for c in idx["clips"] for g in c.get("transcript", []) if args.redo or "prosody" not in g]
    tmp = proj.p("tmp")
    os.makedirs(tmp, exist_ok=True)
    for i, (c, g) in enumerate(segs, 1):
        proj.progress("emotion", i - 1, len(segs), seg_key(c, g))
        src = os.path.join(proj.root, c["file"])
        pcm = segment_pcm(src, g["start"], g["end"])
        g["prosody"] = prosody(pcm, g["text"], g["end"] - g["start"], np)
        prev = [x for x in c.get("transcript", []) if x["end"] <= g["start"]]
        g["voice"] = voice_features(pcm, g["text"], g["end"] - g["start"], (g["start"] - prev[-1]["end"]) if prev else None, np)
        g["laugh"] = bool(LAUGH_RE.search(g["text"]))
        if backend == "models" and have["voice"] and pcm:
            wav = os.path.join(tmp, "seg.wav")
            with open(wav, "wb") as f:
                f.write(_wav_header(len(pcm)) + pcm)
            try:
                v = voice_emotion(ecfg, wav)
                if v:
                    g.setdefault("reading", {})["voice"] = v
            except Exception as e:
                log(f"{seg_key(c, g)}: voice model failed: {e}")
    if backend == "models" and have["face"]:
        for c, s in all_shots(idx, kept_only=True):
            if s["stills"] and (args.redo or not s.get("face")):
                try:
                    f = face_emotion(ecfg, os.path.join(proj.root, s["stills"][len(s["stills"]) // 2]), cv2)
                    if f:
                        s["face"] = f
                except Exception as e:
                    log(f"{s['id']}: face model failed: {e}")
    shutil.rmtree(tmp, ignore_errors=True)
    if np:
        base = _baseline(idx, np)
        model = read_json(_model_path(args.speaker))
        for c in idx["clips"]:
            for g in c.get("transcript", []):
                if g.get("voice"):
                    g["voice"]["summary"] = voice_summary(g["voice"], base)
                    pred = personal_predict(model, g["voice"], np)
                    if not pred or pred["score"] < 0.5:
                        continue
                    r = g.setdefault("reading", {})
                    by = str((r.get("voice") or {}).get("by", ""))
                    # Never overwrite a label you or Claude gave. Replace the generic model only once yours is proven.
                    if not by or by.startswith("personal") or (by == "emotion2vec" and (model.get("cv_accuracy") or 0) >= 0.6):
                        r["voice"] = pred
        if model:
            log(f"personal voice model '{args.speaker}' used ({model['n']} lines, cv accuracy {model['cv_accuracy']})")
    idx = _fuse_all(idx)
    write_json(proj.p("index.json"), idx)
    proj.progress("emotion", len(segs), len(segs), "done")

    # What Claude still has to read: words always; faces when no face model ran; voice it can't hear, so prosody stands in.
    todo = []
    for c in idx["clips"]:
        for g in c.get("transcript", []):
            r = g.get("reading", {})
            if args.redo or "words" not in r:
                shot = next((s for s in c["shots"] if s["in"] <= g["start"] < s["out"]), None)
                todo.append({"key": seg_key(c, g), "text": g["text"], "start": g["start"], "end": g["end"],
                             "delivery": (g.get("voice") or {}).get("summary") or (g.get("prosody") or {}).get("style"),
                             "voice_model": r.get("voice"), "shot": shot["id"] if shot else None,
                             "face_needed": bool(shot and shot["stills"] and not shot.get("face"))})
    write_json(proj.p("emotion_todo.json"), {"segments": todo})
    print(f"prosody for {len(segs)} segments; models: voice={'on' if backend == 'models' and have['voice'] else 'off'}, "
          f"face={'on' if backend == 'models' and have['face'] else 'off'}; {len(todo)} segments left for Claude -> skim/emotion_todo.json")
    if todo:
        print("Fill {key: {words, tone, face?, voice?, note?}} (and {shot_id: {face}} for faces) and run: moonroom-skim emotion --import <file>")
        print("`tone` is your overall call for how the line is delivered; it is what the personal voice model learns from.")


def _wav_header(n, rate=16000):
    import struct
    return b"RIFF" + struct.pack("<I", 36 + n) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16) + b"data" + struct.pack("<I", n)


def _fuse_all(idx):
    for c in idx["clips"]:
        shots = c["shots"]
        for g in c.get("transcript", []):
            r = dict(g.get("reading", {}))
            shot = next((s for s in shots if s["in"] <= g["start"] < s["out"]), None)
            if shot and shot.get("face") and "face" not in r:
                r["face"] = shot["face"]
            if not r and not g.get("prosody"):
                continue
            g["emotion"] = fuse({**r, "prosody": g.get("prosody"), "laugh": g.get("laugh")})
    roll_up(idx)
    for _, s in all_shots(idx):
        s["score"] = score(s)
    return idx

# ---------- voice features and the personal voice model ----------
# Claude can't hear, but it can read measurements. openSMILE (eGeMAPS, 88 standard voice features) and Parselmouth (Praat)
# turn each line into numbers, and a short readable summary relative to the speaker's own baseline goes in the worksheet.
# Every labelled line becomes a training example in ~/.moonroom/voice_labels.jsonl; `learn` fits a small per-speaker model.

CONTOUR_KEYS = ["pitch_st", "pitch_range_st", "pitch_change_st", "end_slope_st", "loud_db", "loud_range_db",
                "wps", "pause_before", "pause_inside", "voiced_frac"]


def moonroom_home():
    return os.environ.get("MOONROOM_HOME") or os.path.join(os.path.expanduser("~"), ".moonroom")


def _smile(_cache={}):
    if "s" not in _cache:
        osm = try_import("opensmile")
        _cache["s"] = osm.Smile(feature_set=osm.FeatureSet.eGeMAPSv02, feature_level=osm.FeatureLevel.Functionals) if osm else None
    return _cache["s"]


def voice_features(pcm, text, dur, pause_before, np, rate=16000):
    """-> {"contour": {...}, "egemaps": {...} | None}. Contour uses Parselmouth if installed, else the built-in pitch tracker."""
    if not np or len(pcm) < rate // 5 * 2:
        return None
    x = np.frombuffer(pcm, dtype=np.int16).astype(np.float64) / 32768.0
    pm = try_import("parselmouth")
    hop = 0.01
    if pm:
        snd = pm.Sound(x, rate)
        f0 = snd.to_pitch(time_step=hop, pitch_floor=70, pitch_ceiling=500).selected_array["frequency"]
        inten = snd.to_intensity(time_step=hop).values[0]
    else:
        win = rate // 25
        frames = np.lib.stride_tricks.sliding_window_view(x, win)[:: rate // 100]
        inten = 20 * np.log10(np.sqrt((frames ** 2).mean(axis=1) + 1e-12)) + 94
        f0 = np.zeros(len(frames))
        lo, hi = rate // 500, rate // 70
        for i, fr in enumerate(frames):
            fr = fr - fr.mean()
            ac = np.correlate(fr, fr, mode="full")[win - 1:]
            if ac[0] > 0:
                k = int(np.argmax(ac[lo:hi]))
                if ac[lo + k] / ac[0] > 0.45:
                    f0[i] = rate / (lo + k)
    voiced = f0 > 0
    c = {k: None for k in CONTOUR_KEYS}
    c["wps"] = round(len(re.findall(r"\w+", text)) / dur, 2) if dur > 0 else None
    c["pause_before"] = round(pause_before, 2) if pause_before is not None else None
    c["voiced_frac"] = round(float(voiced.mean()), 2) if len(f0) else None
    if voiced.sum() >= 8:
        st = 12 * np.log2(f0[voiced] / 27.5)
        c["pitch_st"] = round(float(np.median(st)), 2)
        c["pitch_range_st"] = round(float(np.percentile(st, 90) - np.percentile(st, 10)), 2)
        third = max(1, len(st) // 3)
        c["pitch_change_st"] = round(float(np.median(st[-third:]) - np.median(st[:third])), 2)
        tail = st[-max(4, len(st) // 5):]
        c["end_slope_st"] = round(float(np.polyfit(np.arange(len(tail)) * hop, tail, 1)[0]), 2) if len(tail) >= 4 else None
    if len(inten):
        loud = inten[inten > inten.max() - 30]
        c["loud_db"] = round(float(np.median(loud)), 1)
        c["loud_range_db"] = round(float(np.percentile(loud, 90) - np.percentile(loud, 10)), 1) if len(loud) > 5 else None
        quiet = inten < inten.max() - 25
        longest = run_ = 0
        started = False
        for q in quiet:  # longest silence after speech starts and before it ends
            if not q:
                started = True
                longest = max(longest, run_)
                run_ = 0
            elif started:
                run_ += 1
        c["pause_inside"] = round(longest * hop, 2)
    eg = None
    sm = _smile()
    if sm:
        try:
            df = sm.process_signal(x.astype(np.float32), rate)
            eg = {k: round(float(v), 4) for k, v in df.iloc[0].items()}
        except Exception as e:
            log(f"openSMILE failed: {e}")
    return {"contour": c, "egemaps": eg}


def _baseline(idx, np):
    vals = {k: [] for k in CONTOUR_KEYS + ["jitter", "shimmer", "hnr", "hammarberg"]}
    for c in idx["clips"]:
        for g in c.get("transcript", []):
            vf = g.get("voice") or {}
            for k, v in (vf.get("contour") or {}).items():
                if v is not None and k in vals:
                    vals[k].append(v)
            for k, src in (("jitter", "jitterLocal_sma3nz_amean"), ("shimmer", "shimmerLocaldB_sma3nz_amean"),
                           ("hnr", "HNRdBACF_sma3nz_amean"), ("hammarberg", "hammarbergIndexV_sma3nz_amean")):
                v = (vf.get("egemaps") or {}).get(src)
                if v is not None:
                    vals[k].append(v)
    return {k: (float(np.median(v)), float(np.std(v)) or 1.0) for k, v in vals.items() if len(v) >= 3}


def voice_summary(vf, base):
    """Plain words for what the numbers say, relative to this project's usual delivery."""
    if not vf:
        return ""
    c, eg = vf.get("contour") or {}, vf.get("egemaps") or {}
    out = []

    def rel(key, value, hi_word, lo_word, z=1.0):
        if value is None or key not in base:
            return
        m, sd = base[key]
        if value > m + z * sd:
            out.append(hi_word)
        elif value < m - z * sd:
            out.append(lo_word)

    if c.get("pitch_change_st") is not None and abs(c["pitch_change_st"]) >= 2:
        out.append(f"pitch {'rises' if c['pitch_change_st'] > 0 else 'falls'} {abs(c['pitch_change_st']):.1f} st across the line")
    if c.get("end_slope_st") is not None and abs(c["end_slope_st"]) >= 6:
        out.append("ends on an upturn (question/tease)" if c["end_slope_st"] > 0 else "ends dropping hard (final/dismissive)")
    rel("pitch_st", c.get("pitch_st"), "pitched higher than usual", "pitched lower than usual")
    rel("pitch_range_st", c.get("pitch_range_st"), "very melodic", "monotone")
    rel("loud_db", c.get("loud_db"), "louder than usual", "quieter than usual")
    rel("wps", c.get("wps"), "fast", "slow/drawn out")
    if c.get("pause_before") is not None and c["pause_before"] >= 0.8:
        out.append(f"{c['pause_before']:.1f} s pause before")
    if c.get("pause_inside") is not None and c["pause_inside"] >= 0.5:
        out.append(f"{c['pause_inside']:.1f} s pause inside")
    rel("jitter", eg.get("jitterLocal_sma3nz_amean"), "shaky voice", "steady voice", 1.5)
    rel("hnr", eg.get("HNRdBACF_sma3nz_amean"), "clear voice", "breathy/rough voice", 1.5)
    rel("hammarberg", eg.get("hammarbergIndexV_sma3nz_amean"), "soft/relaxed", "tense/strained", 1.5)
    return "; ".join(out) or "ordinary delivery for this speaker"


def feature_vector(vf, names):
    eg, c = (vf or {}).get("egemaps") or {}, (vf or {}).get("contour") or {}
    row = []
    for n in names:
        v = eg.get(n) if n in eg else c.get(n)
        row.append(float(v) if v is not None else float("nan"))
    return row


def record_labels(proj, idx, keys, speaker):
    """Append labelled lines (features + tone) to the personal training set. Re-labelling a line replaces it at learn time."""
    path = os.path.join(moonroom_home(), "voice_labels.jsonl")
    os.makedirs(os.path.dirname(path), exist_ok=True, mode=0o700)
    by_key = {seg_key(c, g): g for c in idx["clips"] for g in c.get("transcript", [])}
    n = 0
    with open(path, "a") as f:
        os.chmod(path, 0o600)
        for k in keys:
            g = by_key.get(k)
            tone = ((g or {}).get("reading") or {}).get("tone")
            if not g or not tone or not g.get("voice"):
                continue
            f.write(json.dumps({"ts": time.time(), "project": proj.root, "key": k, "speaker": speaker, "tone": tone["label"],
                                "contour": g["voice"].get("contour"), "egemaps": g["voice"].get("egemaps")}) + "\n")
            n += 1
    return n


def _model_path(speaker):
    return os.path.join(moonroom_home(), "voice-models", re.sub(r"[^\w-]+", "_", speaker) + ".json")


def cmd_learn(args):
    np, sk = try_import("numpy"), try_import("sklearn")
    if not np or not sk:
        die("learn needs numpy and scikit-learn (pip install scikit-learn)")
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import cross_val_score, StratifiedKFold
    path = os.path.join(moonroom_home(), "voice_labels.jsonl")
    rows = {}
    try:
        with open(path) as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("speaker") == args.speaker:
                    rows[(r["project"], r["key"])] = r  # latest label wins
    except OSError:
        pass
    rows = list(rows.values())
    counts = {}
    for r in rows:
        counts[r["tone"]] = counts.get(r["tone"], 0) + 1
    keep = {t for t, n in counts.items() if n >= args.min_per_class}
    rows = [r for r in rows if r["tone"] in keep]
    if len(keep) < 2 or len(rows) < args.min_total:
        die(f"not enough labelled lines for '{args.speaker}' yet: {len(rows)} usable, tones {counts} "
            f"(need >= {args.min_total} lines and >= 2 tones with >= {args.min_per_class} each). Keep labelling via `emotion --import`.")
    use_eg = all(r.get("egemaps") for r in rows)
    names = sorted(rows[0]["egemaps"]) if use_eg else []
    names += CONTOUR_KEYS
    X = np.array([feature_vector({"egemaps": r.get("egemaps"), "contour": r.get("contour")}, names) for r in rows])
    y = np.array([r["tone"] for r in rows])
    mean = np.nanmean(X, axis=0)
    mean = np.where(np.isnan(mean), 0.0, mean)
    X = np.where(np.isnan(X), mean, X)
    sd = X.std(axis=0)
    sd[sd == 0] = 1.0
    Xs = (X - mean) / sd
    clf = LogisticRegression(max_iter=2000, C=0.5, class_weight="balanced")
    folds = min(5, min(np.unique(y, return_counts=True)[1]))
    acc = float(np.mean(cross_val_score(clf, Xs, y, cv=StratifiedKFold(folds, shuffle=True, random_state=0)))) if folds >= 2 else None
    clf.fit(Xs, y)
    model = {"speaker": args.speaker, "trained": datetime.now(timezone.utc).isoformat(), "n": len(rows), "classes": clf.classes_.tolist(),
             "features": names, "mean": mean.tolist(), "sd": sd.tolist(), "coef": clf.coef_.tolist(), "intercept": clf.intercept_.tolist(),
             "cv_accuracy": round(acc, 3) if acc is not None else None, "chance": round(1 / len(keep), 3)}
    write_json(_model_path(args.speaker), model)
    print(f"voice model for '{args.speaker}': {len(rows)} lines, tones {sorted(keep)}, "
          f"cross-validated accuracy {model['cv_accuracy']} (chance {model['chance']}) -> {_model_path(args.speaker)}")


def personal_predict(model, vf, np):
    """Stored as plain numbers (no pickle), so loading a model can never run code."""
    if not model or not vf:
        return None
    if any("_sma3" in n for n in model["features"]) and not vf.get("egemaps"):
        return None
    x = np.array(feature_vector(vf, model["features"]))
    mean, sd = np.array(model["mean"]), np.array(model["sd"])
    x = np.where(np.isnan(x), mean, x)
    z = (x - mean) / sd
    coef, b = np.array(model["coef"]), np.array(model["intercept"])
    if len(model["classes"]) == 2:
        p1 = 1 / (1 + np.exp(-(coef[0] @ z + b[0])))
        probs = np.array([1 - p1, p1])
    else:
        s = coef @ z + b
        probs = np.exp(s - s.max())
        probs /= probs.sum()
    k = int(np.argmax(probs))
    return {"label": model["classes"][k], "score": round(float(probs[k]), 3), "by": f"personal:{model['speaker']}"}

# ---------- search ----------

def cmd_search(args):
    proj = Project(args.project)
    idx = proj.index()
    terms = [t for t in re.findall(r"\w+", args.query.lower()) if len(t) > 1]
    hits = []
    for c, s in all_shots(idx, kept_only=not args.all):
        if args.kind and args.kind not in s["kind"]:
            continue
        fields = {"looks": (s.get("looks") or "").lower(), "said": s.get("said", "").lower(),
                  "notes": " ".join(s.get("notes", [])).lower(), "kind": " ".join(s["kind"]).lower(),
                  "feel": " ".join((s.get("emotion") or {}).get("tags", [])).lower()}
        weights = {"looks": 3, "notes": 3, "kind": 2, "said": 1, "feel": 3}
        sc = sum(weights[f] * text.count(t) for t in terms for f, text in fields.items())
        if sc or not terms:
            hits.append((sc + s["score"], c, s))
    hits.sort(key=lambda h: -h[0])
    rows = [{"shot": s["id"], "file": c["file"], "in": s["in"], "out": s["out"], "score": s["score"], "kind": s["kind"],
             "emotion": (s.get("emotion") or {}).get("tags", []),
             "looks": s.get("looks"), "said": s.get("said", "")[:120], "notes": s.get("notes", [])} for _, c, s in hits[: args.limit]]
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    for r in rows:
        print(f"{r['shot']:<28} {tc(r['in'])}-{tc(r['out'])}  {r['score']:.2f}  {','.join(r['kind']) or '-':<18} {r['looks'] or r['said'] or ''}")
    if not rows:
        print("no matches")

# ---------- options ----------

def load_options(proj, idx):
    path = proj.p("options.json")
    data = read_json(path)
    if not data or not isinstance(data.get("options"), list):
        die("skim/options.json missing or has no \"options\" list (Claude writes it in the story pass)")
    by_id = shot_by_id(idx)
    errors = []
    for o in data["options"]:
        if not o.get("id"):
            errors.append("an option has no id")
            continue
        for k, b in enumerate(o.get("beats", []), 1):
            if b.get("shot") and b["shot"] not in by_id:
                errors.append(f"{o['id']} beat {k}: unknown shot {b['shot']}")
            if not b.get("shot") and not (b.get("clip") and "in" in b and "out" in b):
                errors.append(f"{o['id']} beat {k}: needs a shot id, or clip + in + out")
            for br in b.get("broll", []):
                if (br if isinstance(br, str) else br.get("shot")) not in by_id:
                    errors.append(f"{o['id']} beat {k}: unknown b-roll shot {br}")
    if errors:
        die("options.json problems:\n  " + "\n  ".join(errors))
    return data["options"], by_id


def resolve_beat(proj, idx, by_id, b):
    """-> (clip, in, out). Beats may trim inside a shot with in/out offsets relative to the clip."""
    if b.get("shot"):
        c, s = by_id[b["shot"]]
        a = float(b.get("in", s["in"]))
        z = float(b.get("out", s["out"]))
        return c, a, z
    c = next((x for x in idx["clips"] if x["file"] == b["clip"] or x["id"] == b["clip"]), None)
    if not c:
        die(f"unknown clip {b['clip']}")
    return c, float(b["in"]), float(b["out"])


def broll_list(by_id, b, main_len):
    """B-roll cutaways laid over a beat: each is a shot id or {shot, at, dur} with at/dur in beat time."""
    out, cursor = [], 0.0
    for br in b.get("broll", []):
        if isinstance(br, str):
            br = {"shot": br}
        c, s = by_id[br["shot"]]
        dur = float(br.get("dur", min(s["dur"], 3.0)))
        at = float(br.get("at", cursor if cursor else min(1.0, main_len / 4)))
        dur = max(0.2, min(dur, main_len - at, s["dur"]))
        if at >= main_len or dur <= 0.2:
            continue
        out.append({"clip": c, "shot": s, "at": at, "dur": dur, "media_in": s["in"] + float(br.get("media_in", 0))})
        cursor = at + dur + 0.5
    return out

# ---------- storyboard ----------

STYLE = """
:root{--bg:#0b0a08;--panel:#15130f;--brass:#b08d57;--gold:#e3c27a;--blue:#4fb3ff;--earth:#6b5b45;--text:#ece6da;--dim:#9a917f}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 system-ui,sans-serif}
header{padding:20px 28px;border-bottom:1px solid #2a251d}h1{margin:0;font-size:20px;color:var(--gold);letter-spacing:.04em}
header p{margin:4px 0 0;color:var(--dim)}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:20px;padding:24px 28px}
section{background:var(--panel);border:1px solid #2a251d;border-radius:10px;overflow:hidden}
section h2{margin:0;padding:14px 16px;font-size:16px;color:var(--gold);border-bottom:1px solid #2a251d}
section h2 span{color:var(--blue);margin-right:8px}.brief{padding:10px 16px;color:var(--dim);font-size:13px;border-bottom:1px solid #2a251d}
.beat{display:grid;grid-template-columns:150px 1fr;gap:12px;padding:12px 16px;border-bottom:1px solid #201c16}
.beat img{width:150px;aspect-ratio:16/9;object-fit:cover;border-radius:6px;border:1px solid #2a251d;background:#000}
.t{font:12px ui-monospace,monospace;color:var(--blue)}.said{margin:4px 0;font-style:italic}.why{color:var(--brass);font-size:13px}
.br{display:flex;gap:6px;margin-top:6px}.br img{width:72px;border-color:var(--earth)}.txt{color:var(--gold);font-size:13px}
footer{padding:16px 28px;color:var(--dim);font-size:12px}
"""


def cmd_storyboard(args):
    proj = Project(args.project)
    idx = proj.index()
    options, by_id = load_options(proj, idx)
    esc = html.escape

    def img(s, small=False):
        if not s["stills"]:
            return '<img alt="">'
        src = os.path.relpath(os.path.join(proj.root, s["stills"][len(s["stills"]) // 2]), proj.skim)
        return f'<img src="{esc(src)}" alt="{esc(s["id"])}" title="{esc(s.get("looks") or s["id"])}">'

    cols = []
    for o in options:
        t = 0.0
        beats = []
        for b in o.get("beats", []):
            c, a, z = resolve_beat(proj, idx, by_id, b)
            if b.get("shot"):
                s = by_id[b["shot"]][1]
                said = b.get("said") or s.get("said", "")
            else:  # a trimmed range: show the shot it starts in, and only the words inside the range
                s = next((x for x in c["shots"] if x["in"] <= a < x["out"]), {"stills": [], "id": c["id"]})
                s = {**s, "id": f'{c["id"]} {tc(a)}'}
                said = b.get("said") or " ".join(t["text"] for t in c["transcript"] if t["end"] > a and t["start"] < z)
            brs = "".join(img(x["shot"], True) for x in broll_list(by_id, b, z - a))
            beats.append(
                f'<div class="beat">{img(s)}<div><div class="t">{tc(t)} · {esc(s["id"])} · {z - a:.1f}s</div>'
                + (f'<div class="said">“{esc(said[:220])}”</div>' if said else "")
                + (f'<div class="txt">on screen: {esc(b["text"])}</div>' if b.get("text") else "")
                + f'<div class="why">{esc(b.get("why", ""))}</div>'
                + (f'<div class="br">{brs}</div>' if brs else "") + "</div></div>")
            t += z - a
        cols.append(f'<section><h2><span>{esc(o["id"])}</span>{esc(o.get("title", ""))} · {tc(t)} · {esc(o.get("format", proj.config["export"]["format"]))}</h2>'
                    + (f'<div class="brief">{esc(o.get("brief", ""))}</div>' if o.get("brief") else "") + "".join(beats) + "</section>")
    name = os.path.basename(proj.root)
    page = (f"<!doctype html><html><head><meta charset='utf-8'><title>Storyboard · {esc(name)}</title><style>{STYLE}</style></head><body>"
            f"<header><h1>{esc(name)}</h1><p>{len(options)} options · scanned {esc(idx.get('scanned', '')[:16])}</p></header>"
            f"<main>{''.join(cols)}</main><footer>moonroom skim · pick, mix, or ask for another pass</footer></body></html>")
    out = proj.p("storyboard.html")
    with open(out, "w") as f:
        f.write(page)
    print(f"storyboard: {out}")

# ---------- exports ----------

def pick_option(options, oid):
    o = next((x for x in options if str(x["id"]).lower() == str(oid).lower()), None)
    if not o:
        die(f"no option {oid}; have {', '.join(str(x['id']) for x in options)}")
    if not o.get("beats"):
        die(f"option {oid} has no beats")
    return o


def cmd_cut(args):
    need("ffmpeg")
    proj = Project(args.project)
    idx = proj.index()
    options, by_id = load_options(proj, idx)
    o = pick_option(options, args.option)
    fmt = args.format or o.get("format") or proj.config["export"]["format"]
    W, H = FORMATS.get(fmt, FORMATS["16:9"])
    fps = proj.config["export"]["fps"]
    out = proj.p("out", f"{o['id']}-{fmt.replace(':', 'x')}-rough.mp4")
    if os.path.exists(out):
        die(f"{proj.rel(out)} already exists; delete or rename it first (never overwritten)")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    inputs, filters, labels = [], [], []
    vfit = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,fps={fps},format=yuv420p"
    n = 0
    for b in o["beats"]:
        c, a, z = resolve_beat(proj, idx, by_id, b)
        dur = z - a
        src = os.path.join(proj.root, c["file"])
        inputs += ["-ss", f"{a:.3f}", "-t", f"{dur:.3f}", "-i", src]
        main = n
        n += 1
        if c["has_video"]:
            filters.append(f"[{main}:v]{vfit},setpts=PTS-STARTPTS[v{main}]")
        else:
            filters.append(f"color=c=black:s={W}x{H}:r={fps}:d={dur:.3f},format=yuv420p[v{main}]")
        vlabel = f"v{main}"
        for k, br in enumerate(broll_list(by_id, b, dur)):
            inputs += ["-ss", f"{br['media_in']:.3f}", "-t", f"{br['dur']:.3f}", "-i", os.path.join(proj.root, br["clip"]["file"])]
            bi = n
            n += 1
            filters.append(f"[{bi}:v]{vfit},setpts=PTS-STARTPTS+{br['at']:.3f}/TB[b{bi}]")
            filters.append(f"[{vlabel}][b{bi}]overlay=eof_action=pass:enable='between(t,{br['at']:.3f},{br['at'] + br['dur']:.3f})'[o{bi}]")
            vlabel = f"o{bi}"
        if c["has_audio"]:
            filters.append(f"[{main}:a]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS,apad,atrim=0:{dur:.3f}[a{main}]")
        else:
            filters.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{dur:.3f}[a{main}]")
        labels.append(f"[{vlabel}][a{main}]")
    filters.append(f"{''.join(labels)}concat=n={len(labels)}:v=1:a=1[vout][aout]")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-n", *inputs, "-filter_complex", ";".join(filters),
           "-map", "[vout]", "-map", "[aout]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out]
    proj.progress("cut", 0, 1, o["id"])
    run(cmd)
    proj.progress("cut", 1, 1, "done")
    print(f"rough cut: {proj.rel(out)} ({fmt}, {fps} fps)")


def cmd_hyperframes(args):
    proj = Project(args.project)
    idx = proj.index()
    options, by_id = load_options(proj, idx)
    o = pick_option(options, args.option)
    fmt = args.format or o.get("format") or proj.config["export"]["format"]
    W, H = FORMATS.get(fmt, FORMATS["16:9"])
    comp_dir = proj.p("hyperframes", f"{o['id']}-{fmt.replace(':', 'x')}")
    out = os.path.join(comp_dir, "index.html")
    if os.path.exists(out) and not args.force:
        die(f"{proj.rel(out)} exists; pass --force to rewrite it (it is generated, your edits would be lost)")
    assets = os.path.join(comp_dir, "assets")
    os.makedirs(assets, exist_ok=True)

    def asset(c):
        name = c["id"] + os.path.splitext(c["file"])[1].lower()
        link = os.path.join(assets, name)
        if not os.path.lexists(link):
            os.symlink(os.path.join(proj.root, c["file"]), link)
        return f"assets/{name}"

    esc = html.escape
    els, t = [], 0.0
    for k, b in enumerate(o["beats"], 1):
        c, a, z = resolve_beat(proj, idx, by_id, b)
        dur = round(z - a, 3)
        if c["has_video"]:
            els.append(f'    <video id="beat-{k}" data-start="{t:.3f}" data-duration="{dur}" data-media-start="{a:.3f}" '
                       f'data-track-index="0" data-volume="1" src="{asset(c)}" playsinline></video>')
        else:
            els.append(f'    <audio id="beat-{k}-audio" data-start="{t:.3f}" data-duration="{dur}" data-media-start="{a:.3f}" '
                       f'data-track-index="3" data-volume="1" src="{asset(c)}"></audio>')
        for j, br in enumerate(broll_list(by_id, b, dur), 1):
            els.append(f'    <video id="beat-{k}-broll-{j}" data-start="{t + br["at"]:.3f}" data-duration="{br["dur"]:.3f}" '
                       f'data-media-start="{br["media_in"]:.3f}" data-track-index="1" data-volume="0" muted '
                       f'src="{asset(br["clip"])}" playsinline></video>')
        if b.get("text"):
            els.append(f'    <div id="beat-{k}-text" class="clip caption" data-start="{t:.3f}" data-duration="{dur}" '
                       f'data-track-index="2">{esc(b["text"])}</div>')
        t += dur
    page = f"""<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>{esc(o.get('title', o['id']))}</title>
  <!-- Generated by moonroom skim from skim/options.json option {esc(str(o['id']))}. Lint: npx hyperframes lint index.html -->
  <style>
    html, body {{ margin: 0; background: #000; }}
    #stage {{ position: relative; width: {W}px; height: {H}px; overflow: hidden; background: #000; }}
    #stage video {{ position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; }}
    .caption {{ position: absolute; left: 6%; right: 6%; bottom: 9%; text-align: center; color: #ece6da;
               font: 700 {max(36, W // 28)}px/1.15 system-ui, sans-serif; text-shadow: 0 2px 12px rgba(0,0,0,.8); }}
  </style>
</head>
<body>
  <div id="stage" data-composition-id="{esc(re.sub(r'[^a-z0-9-]+', '-', (str(o['id']) + '-' + o.get('title', '')).lower()).strip('-'))}"
       data-start="0" data-width="{W}" data-height="{H}">
{chr(10).join(els)}
  </div>
</body>
</html>
"""
    with open(out, "w") as f:
        f.write(page)
    print(f"hyperframes: {proj.rel(out)} ({fmt}, {tc(t)}). Preview: npx hyperframes preview {proj.rel(out)}")

# ---------- status ----------

def cmd_status(args):
    proj = Project(args.project)
    idx = read_json(proj.p("index.json"))
    if not idx:
        print("not scanned yet")
        return
    shots = [s for _, s in all_shots(idx)]
    kept = [s for s in shots if s["quality"]["keep"]]
    looked = [s for s in kept if s.get("looks")]
    opts = read_json(proj.p("options.json"), {}).get("options", [])
    print(f"clips {len(idx['clips'])} · shots {len(shots)} · kept {len(kept)} · described {len(looked)}/{len(kept)} · "
          f"funny {sum('funny' in s['kind'] for s in kept)} · feel-tagged {sum(bool((s.get('emotion') or {}).get('tags')) for s in kept)} · noted {sum(bool(s.get('notes')) for s in kept)} · options {len(opts)}")
    for c in idx["clips"]:
        flags = " VFR" if c.get("vfr") else ""
        print(f"  {c['file']}: {tc(c['duration'])}, {len(c['shots'])} shots, {len(c['transcript'])} transcript segments{flags}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="moonroom-skim", description=__doc__.split("\n")[0])
    ap.add_argument("-C", "--project", default=".", help="project folder (default: current)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("init")
    s.add_argument("--force", action="store_true")
    s = sub.add_parser("scan")
    s.add_argument("--force", action="store_true", help="rescan every clip")
    s = sub.add_parser("describe")
    s.add_argument("--backend", choices=["ollama", "sheets"])
    s.add_argument("--import", dest="import_file")
    s.add_argument("--redo", action="store_true")
    s.add_argument("--limit", type=int)
    s = sub.add_parser("search")
    s.add_argument("query", nargs="?", default="")
    s.add_argument("--kind")
    s.add_argument("--limit", type=int, default=15)
    s.add_argument("--all", action="store_true", help="include shots the quality filter dropped")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("emotion")
    s.add_argument("--backend", choices=["auto", "models", "claude"], default="auto")
    s.add_argument("--import", dest="import_file")
    s.add_argument("--redo", action="store_true")
    s.add_argument("--speaker", default="me", help="whose voice model to use / train (default: me)")
    s = sub.add_parser("learn")
    s.add_argument("--speaker", default="me")
    s.add_argument("--min-total", type=int, default=30)
    s.add_argument("--min-per-class", type=int, default=5)
    sub.add_parser("storyboard")
    for name in ("cut", "hyperframes"):
        s = sub.add_parser(name)
        s.add_argument("option")
        s.add_argument("--format", choices=sorted(FORMATS))
        if name == "hyperframes":
            s.add_argument("--force", action="store_true")
    sub.add_parser("status")
    args = ap.parse_args(argv)
    try:
        {"init": cmd_init, "scan": cmd_scan, "describe": cmd_describe, "search": cmd_search, "storyboard": cmd_storyboard,
         "cut": cmd_cut, "hyperframes": cmd_hyperframes, "status": cmd_status, "emotion": cmd_emotion, "learn": cmd_learn}[args.cmd](args)
    except RuntimeError as e:
        die(str(e))


if __name__ == "__main__":
    main()
