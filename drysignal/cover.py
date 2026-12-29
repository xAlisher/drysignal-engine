"""Optional cover art from a ComfyUI server.

The show folder holds the ComfyUI workflow (exported in API format) and a prompt template. The engine fills in the
episode title and, if the caller wrote one, a scene; sends the workflow; waits for the first saved image; and writes
it as archive/<date>/cover.jpg.
A cover is a nice-to-have: any failure is reported to the caller, which logs it and publishes without one."""
import json, random, subprocess, tempfile, time, urllib.parse, urllib.request
from pathlib import Path

from .common import CFG, ROOT

TOKENS = ("$PROMPT", "$SEED")


def conf():
    """The show's cover block, or None when covers are off."""
    c = CFG.get("cover")
    return c if c and c.get("workflow") and c.get("prompt") else None


def fill(node, values):
    """Put the prompt and seed into every string in the workflow that is exactly a token."""
    if isinstance(node, dict):
        return {k: fill(v, values) for k, v in node.items()}
    if isinstance(node, list):
        return [fill(v, values) for v in node]
    return values.get(node, node) if isinstance(node, str) else node


def _call(url, body=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data, {"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _json(url, body=None):
    return json.loads(_call(url, body))


def make(title, out, c=None, scene=""):
    """Generate the cover for `title` and write it to `out` (a .jpg). Returns the seed used."""
    c = c or conf()
    api = c.get("url", "http://127.0.0.1:8188").rstrip("/")
    seed = c.get("seed")
    seed = random.randrange(2**31) if seed in (None, "random") else int(seed)
    workflow = json.loads((ROOT / c["workflow"]).read_text())
    if not any(t in json.dumps(workflow) for t in TOKENS):
        raise ValueError(f"{c['workflow']} has no $PROMPT or $SEED token to fill in")
    graph = fill(workflow, {"$PROMPT": c["prompt"].replace("{title}", title).replace("{scene}", scene), "$SEED": seed})

    pid = _json(f"{api}/prompt", {"prompt": graph})["prompt_id"]
    deadline = time.time() + c.get("timeout", 300)
    while True:
        hist = _json(f"{api}/history/{pid}").get(pid)
        if hist:
            status = hist.get("status", {})
            if status.get("status_str") == "error":
                raise RuntimeError("ComfyUI reported an error running the workflow")
            images = [img for o in hist.get("outputs", {}).values() for img in o.get("images", [])]
            if images:
                break
        if time.time() > deadline:
            raise TimeoutError(f"no image after {c.get('timeout', 300)} s")
        time.sleep(2)

    img = images[0]
    q = urllib.parse.urlencode({k: img[k] for k in ("filename", "subfolder", "type")})
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "cover.png"
        src.write_bytes(_call(f"{api}/view?{q}", timeout=60))
        size = int(c.get("size", 1400))
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp_out = out.with_name(out.name + ".tmp.jpg")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", f"scale={size}:{size}:flags=lanczos",
                        "-q:v", "3", str(tmp_out)], check=True)
        tmp_out.replace(out)
    return seed
