import hashlib, json, os, re, subprocess
from pathlib import Path
from . import common
from .cast import NARRATOR
from .common import read_json, write_json


def _v():
    return common.CFG["voice"]


def spoken(text):
    for k, v in _v().get("say", {}).items():
        text = re.sub(rf"(?<!\w){re.escape(k)}(?!\w)", v, text)
    text = re.sub(r"\s*--\s*$", "...", text)
    text = re.sub(r"\s*[—–]\s*", ", ", text)
    return re.sub(r"\s*--\s*", ", ", text)


def line_speed(line, base_speed):
    """Subtle prosodic speed modulation for lively banter; the narrator stays strictly flat."""
    if line["speaker"] == NARRATOR:
        return base_speed
    pace = line.get("pace") or "normal"
    text = line["text"].strip()
    words = len(text.split())
    delta = 0.0
    if pace == "quick" or (pace == "normal" and words <= 10 and text.endswith(("!", "?"))):
        delta = 0.04
    elif pace == "beat" or text.startswith("Verdict"):
        delta = -0.04
    return round(min(1.15, max(0.84, base_speed + delta)), 3)


def _jitter(idx, text, amp):
    if amp <= 0:
        return 0
    b = hashlib.sha1(f"{idx}:{text}".encode()).digest()[0]
    return int(round((b / 255.0 * 2 - 1) * amp))


def gap_after(cur, nxt, idx, v=None):
    """Context-aware pause (ms) after *cur* before *nxt*."""
    v = v or _v()
    if nxt is None:
        return 250
    if nxt.get("section_start"):
        return v.get("gap_section_ms", 1050)
    if cur["speaker"] == NARRATOR:
        return v.get("gap_after_narrator_ms", 700)
    if nxt["speaker"] == NARRATOR:
        return v.get("gap_before_narrator_ms", 320)

    base = v.get("gap_ms", 280)
    text = cur["text"].strip()
    if cur.get("pace") == "beat" or text.startswith("Verdict"):
        gap = int(base * 1.45)
    elif cur["speaker"] == nxt["speaker"]:
        gap = v.get("gap_same_ms", 200)
    elif (cur.get("pace") == "quick" or nxt.get("pace") == "quick"
          or len(text.split()) <= 12 or text.endswith(("?", "!", "--", "…", "..."))):
        gap = v.get("gap_fast_ms", 140)
    else:
        gap = base
    return max(60, gap + _jitter(idx, text, v.get("gap_jitter_ms", 35)))


def build_job(lines, work):
    v = _v()
    out_lines = []
    for i, cur in enumerate(lines):
        nxt = lines[i + 1] if i + 1 < len(lines) else None
        cast = v["cast"][cur["speaker"]]
        out_lines.append({
            "text": spoken(cur["text"]),
            "voice": cast["voice"],
            "lang": cast["lang"],
            "speed": line_speed(cur, cast["speed"]),
            "gap_ms": gap_after(cur, nxt, i, v),
        })
    return {
        "threads": v["threads"],
        "model": os.path.expanduser(v["model"]),
        "voices": os.path.expanduser(v["voices"]),
        "wav": str(work / "episode.wav"),
        "times": str(work / "times.json"),
        "trim_silence": v.get("trim_silence", True),
        "trim_db": v.get("trim_db", -42),
        "trim_margin_ms": v.get("trim_margin_ms", 18),
        "chunk_gap_ms": v.get("chunk_gap_ms", 95),
        "lines": out_lines,
    }


def make(lines, work, mp3):
    """Voice the lines into mp3. Returns (start seconds per line, total seconds)."""
    v = _v()
    job = build_job(lines, work)
    write_json(work / "tts-job.json", job)
    n = v["threads"]
    subprocess.run(["nice", "-n", "10", os.path.expanduser(v["python"]),
                    str(Path(__file__).with_name("tts_worker.py")), str(work / "tts-job.json")],
                   check=True, timeout=7200, env={**os.environ, "OMP_NUM_THREADS": str(n)})
    # Two passes: measure the loudness, then apply one constant gain.
    target = f"loudnorm=I={v['lufs']}:TP=-1.5:LRA=11"
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", job["wav"], "-af", target + ":print_format=json",
                        "-f", "null", "-"], check=True, capture_output=True, text=True)
    m = json.loads(r.stderr[r.stderr.rindex("{"):r.stderr.rindex("}") + 1])
    measured = (f":measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}"
                f":measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", job["wav"], "-af", target + measured,
                    "-ar", "44100", "-ac", "1", "-b:a", v["bitrate"], str(mp3)], check=True)
    os.unlink(job["wav"])
    t = read_json(work / "times.json")
    return t["starts"], t["seconds"]
