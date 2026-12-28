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


STING_BEFORE = ("deep", "medium", "threads", "quick")
MIX_RATE = 44100


def music_plan(lines, m, station_id=""):
    """Where the cues go, as (index of the line they play before, cue). An index of len(lines) means after the last line.
    ident: after the spoken station ID. sting: before each story section. outro: after the last line."""
    out = []
    sid = (station_id or "").strip()
    for i, l in enumerate(lines):
        if m.get("sting") and i > 0 and l.get("section_start") and l.get("section_kind") in m.get("sting_before", STING_BEFORE):
            out.append((i, "sting"))
        if m.get("ident") and sid and l["speaker"] == NARRATOR and l["text"].strip() == sid and not any(k == "ident" for _, k in out):
            out.append((i + 1, "ident"))
    if m.get("outro") and lines:
        out.append((len(lines), "outro"))
    return sorted(out)


def _probe(path, channels=False):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=sample_rate,channels", "-of", "json", str(path)],
                       check=True, capture_output=True, text=True)
    d = json.loads(r.stdout)
    out = float(d["format"]["duration"]), int(d["streams"][0]["sample_rate"])
    return out + (int(d["streams"][0]["channels"]),) if channels else out


def pans(lines, v=None):
    """[[start, pan]] per line from voice.cast.<speaker>.pan; empty when every voice is centred."""
    cast = (v or _v())["cast"]
    if not any(c.get("pan") for c in cast.values()):
        return []
    return [[i, float(cast.get(l["speaker"], {}).get("pan") or 0)] for i, l in enumerate(lines)]


def place_voices(wav, lines, starts, v=None):
    """Seat the hosts slightly apart in stereo (voice.cast.<speaker>.pan, -1 left .. 1 right). Replaces wav; False if all centred."""
    v = v or _v()
    p = pans(lines, v)
    if not p:
        return False
    job = Path(str(wav) + ".pan.json")
    out = Path(str(wav) + ".stereo.wav")
    write_json(job, {"wav": str(wav), "out": str(out), "segments": [[starts[i], x] for i, x in p]})
    subprocess.run([os.path.expanduser(v["python"]), str(Path(__file__).with_name("tts_worker.py")), "pan", str(job)], check=True, timeout=600)
    os.replace(out, wav)
    job.unlink()
    return True


def _loudness(path, above_hz=0, pre=""):
    """Integrated loudness (LUFS), optionally only above a frequency: what a phone speaker or earbud actually plays."""
    hp = (pre + "," if pre else "") + (f"highpass=f={above_hz}:poles=2," if above_hz else "")
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", hp + "loudnorm=print_format=json", "-f", "null", "-"],
                       check=True, capture_output=True, text=True)
    return float(json.loads(r.stderr[r.stderr.rindex("{"):r.stderr.rindex("}") + 1])["input_i"])


def add_music(wav, lines, starts, seconds, m, station_id=""):
    """Splice the show's music cues into the voice track, level-matched to the voices (m['under_db'] below them).
    Returns new (starts, seconds); the voice wav is replaced in place. Nothing is mixed under a voice."""
    plan = music_plan(lines, m, station_id)
    if not plan:
        return starts, seconds
    root = common.ROOT
    files = {k: Path(os.path.expanduser(m[k])) for k in ("ident", "sting", "outro") if m.get(k)}
    files = {k: (f if f.is_absolute() else root / f) for k, f in files.items()}
    missing = [str(f) for f in files.values() if not f.is_file()]
    if missing:
        raise FileNotFoundError(", ".join(missing))
    # Level-match where people hear it: bass-heavy music measures loud but sounds quiet on small speakers.
    hz = m.get("match_above_hz", 150)
    stereo_voice = _probe(wav, channels=True)[2] == 2
    # A mono voice goes into both channels in full, which reads 3 LU louder than the mono file it was measured as.
    voice_i, under, pad = _loudness(wav, hz) + (0 if stereo_voice else 3.01), float(m.get("under_db", 4)), m.get("pad_ms", 400) / 1000
    # A gentle low shelf keeps the kick and sub bass from booming on headphones once the cue is matched above `hz`.
    eq = f"bass=g={float(m['bass_db'])}:f={m.get('bass_hz', 120)}" if m.get("bass_db") else ""
    info = {k: (_probe(f)[0], voice_i - under - _loudness(f, hz, eq)) for k, f in files.items()}
    args, chain, parts, prev = ["ffmpeg", "-v", "error", "-y", "-i", str(wav)], [], [], 0.0
    # The mix is 44.1 kHz stereo: the voices sit in the centre, the music keeps its width and its top end.
    sr = MIX_RATE
    vfmt = (f"aresample={sr},aformat=sample_fmts=fltp:channel_layouts=stereo" if stereo_voice else
            f"aresample={sr},aformat=sample_fmts=fltp:channel_layouts=mono,pan=stereo|c0=c0|c1=c0")
    fmt = f"aresample={sr},aformat=sample_fmts=fltp:channel_layouts=stereo"
    new_starts, shift, j = [], 0.0, 0
    for n, (idx, cue) in enumerate(plan, 1):
        at = starts[idx] if idx < len(starts) else seconds
        dur, gain = info[cue]
        tail = pad if idx < len(lines) else 0.0
        args += ["-i", str(files[cue])]
        chain.append(f"[0]atrim=start={prev:.4f}:end={at:.4f},asetpts=PTS-STARTPTS,{vfmt}[v{n}]")
        chain.append(f"[{n}]{fmt},{eq + ',' if eq else ''}volume={gain:.2f}dB,alimiter=limit=0.9:level=disabled,afade=t=in:d=0.01,apad=pad_dur={tail:.3f}[c{n}]")
        parts += [f"[v{n}]", f"[c{n}]"]
        while j < len(starts) and j < idx:
            new_starts.append(round(starts[j] + shift, 2)); j += 1
        shift += dur + tail
        prev = at
    while j < len(starts):
        new_starts.append(round(starts[j] + shift, 2)); j += 1
    chain.append(f"[0]atrim=start={prev:.4f},asetpts=PTS-STARTPTS,{vfmt}[vend]")
    parts.append("[vend]")
    chain.append("".join(parts) + f"concat=n={len(parts)}:v=0:a=1[out]")
    out = Path(str(wav) + ".music.wav")
    subprocess.run(args + ["-filter_complex", ";".join(chain), "-map", "[out]", str(out)], check=True)
    os.replace(out, wav)
    return new_starts, _probe(wav)[0]


def make(lines, work, mp3, log=None):
    """Voice the lines into mp3. Returns (start seconds per line, total seconds)."""
    v = _v()
    job = build_job(lines, work)
    write_json(work / "tts-job.json", job)
    n = v["threads"]
    subprocess.run(["nice", "-n", "10", os.path.expanduser(v["python"]),
                    str(Path(__file__).with_name("tts_worker.py")), str(work / "tts-job.json")],
                   check=True, timeout=7200, env={**os.environ, "OMP_NUM_THREADS": str(n)})
    t = read_json(work / "times.json")
    starts, seconds = t["starts"], t["seconds"]
    m = common.CFG.get("music") or {}
    channels, bitrate = "1", v["bitrate"]
    try:
        if place_voices(job["wav"], lines, starts, v):
            channels, bitrate = "2", v.get("stereo_bitrate", "128k")
    except Exception as e:
        if log is not None:
            log.append(f"Stereo seating skipped ({type(e).__name__}); voices are centred.")
    if any(m.get(k) for k in ("ident", "sting", "outro")):
        try:
            starts, seconds = add_music(job["wav"], lines, starts, seconds, m, (common.CFG.get("show") or {}).get("station_id", ""))
            channels, bitrate = "2", v.get("stereo_bitrate", m.get("bitrate", "128k"))
            if log is not None:
                log.append("Music cues: " + ", ".join(sorted({c for _, c in music_plan(lines, m, (common.CFG.get("show") or {}).get("station_id", ""))})) + ".")
        except Exception as e:
            if log is not None:
                log.append(f"Music cues skipped ({type(e).__name__}: {e}); the episode is voices only.")
    # Two passes: measure the loudness, then apply one constant gain.
    target = f"loudnorm=I={v['lufs']}:TP=-1.5:LRA=11"
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", job["wav"], "-af", target + ":print_format=json",
                        "-f", "null", "-"], check=True, capture_output=True, text=True)
    m = json.loads(r.stderr[r.stderr.rindex("{"):r.stderr.rindex("}") + 1])
    measured = (f":measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}"
                f":measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", job["wav"], "-af", target + measured,
                    "-ar", "44100", "-ac", channels, "-b:a", bitrate, str(mp3)], check=True)
    os.unlink(job["wav"])
    return starts, seconds
