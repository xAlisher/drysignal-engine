"""Runs in the Kokoro venv: job.json -> one 24 kHz mono WAV, plus the start time of every line.
`tts_worker.py pan job.json` turns that mono WAV into stereo, each stretch at its own position."""
import json, re, sys, wave

SR = 24000


def chunks(text, limit=280):
    cur = ""
    for s in re.split(r"(?<=[.!?])\s+", text):
        if cur and len(cur) + len(s) > limit:
            yield cur
            cur = ""
        cur = f"{cur} {s}".strip()
    if cur:
        yield cur


def trim_audio(samples, sr=SR, db=-42, margin_ms=18):
    """Trim leading and trailing near-silence added by Kokoro, with a tiny fade to avoid clicks."""
    import numpy as np

    if len(samples) == 0:
        return samples
    thresh = 10 ** (db / 20.0)
    loud = np.flatnonzero(np.abs(samples) >= thresh)
    if len(loud) == 0:
        return samples
    margin = int(sr * margin_ms / 1000)
    lo = max(0, int(loud[0]) - margin)
    hi = min(len(samples), int(loud[-1]) + 1 + margin)
    out = samples[lo:hi].copy()
    fade = min(int(sr * 0.005), len(out) // 4)
    if fade > 1:
        ramp = np.linspace(0.0, 1.0, fade, dtype=out.dtype)
        if lo > 0:
            out[:fade] *= ramp
        if hi < len(samples):
            out[-fade:] *= ramp[::-1]
    return out


def main():
    import numpy as np
    import onnxruntime as ort
    from kokoro_onnx import Kokoro

    job = json.load(open(sys.argv[1]))
    # Left alone, onnxruntime takes every core and overrides taskset. Cap the threads here.
    opts = ort.SessionOptions()
    opts.intra_op_num_threads, opts.inter_op_num_threads = job["threads"], 1
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = ort.InferenceSession(job["model"], opts, providers=["CPUExecutionProvider"])
    kok = Kokoro.from_session(session, job["voices"])

    do_trim = job.get("trim_silence", True)
    trim_db = job.get("trim_db", -42)
    trim_margin = job.get("trim_margin_ms", 18)
    chunk_gap = int(job.get("chunk_gap_ms", 95) * SR / 1000)

    t, starts = 0, []
    with wave.open(job["wav"], "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(SR)
        for l in job["lines"]:
            starts.append(round(t / SR, 2))
            parts = list(chunks(l["text"]))
            for idx, c in enumerate(parts):
                a, sr = kok.create(c, voice=l["voice"], speed=l["speed"], lang=l["lang"])
                assert sr == SR
                if do_trim:
                    a = trim_audio(a, SR, db=trim_db, margin_ms=trim_margin)
                w.writeframes((np.clip(a, -1, 1) * 32767).astype("<i2").tobytes())
                t += len(a)
                if idx + 1 < len(parts) and chunk_gap > 0:
                    w.writeframes(b"\0\0" * chunk_gap)
                    t += chunk_gap
            gap = int(l["gap_ms"] * SR / 1000)
            if gap > 0:
                w.writeframes(b"\0\0" * gap)
                t += gap
    json.dump({"starts": starts, "seconds": round(t / SR, 2)}, open(job["times"], "w"))


def pan(job):
    """Constant-power pan per stretch: {"wav": mono in, "out": stereo out, "segments": [[start seconds, pan -1..1], ...]}.
    Centre is 0.707 per channel, so a centred voice is as loud as the mono original and nothing can clip."""
    import numpy as np

    with wave.open(job["wav"]) as r:
        sr, x = r.getframerate(), np.frombuffer(r.readframes(r.getnframes()), "<i2").astype(np.float32)
    gains = np.empty((len(x), 2), np.float32)
    segs = sorted(job["segments"]) or [[0, 0]]
    bounds = [min(len(x), max(0, int(round(t * sr)))) for t, _ in segs] + [len(x)]
    bounds[0] = 0
    for (_, p), a, b in zip(segs, bounds, bounds[1:]):
        th = (max(-1.0, min(1.0, float(p))) + 1) * np.pi / 4
        gains[a:b] = (np.cos(th), np.sin(th))
    y = np.clip(np.round(x[:, None] * gains), -32768, 32767).astype("<i2")
    with wave.open(job["out"], "wb") as w:
        w.setnchannels(2), w.setsampwidth(2), w.setframerate(sr)
        w.writeframes(y.tobytes())


if __name__ == "__main__":
    if sys.argv[1] == "pan":
        pan(json.load(open(sys.argv[2])))
    else:
        main()
