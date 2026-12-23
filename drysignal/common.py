"""The show folder, its config, and small file helpers.

The engine never stores anything inside itself. Everything a show owns (config.yaml, feeds.yaml, SHOW.md, its memory,
work files, archive and site) lives in one show folder: the one named by --show or DRYSIGNAL_SHOW, else the current
directory."""
import json, os, re, sys
from pathlib import Path
import yaml


def _show_dir():
    d = os.environ.get("DRYSIGNAL_SHOW")
    root = Path(d).expanduser().resolve() if d else Path.cwd()
    if not (root / "config.yaml").exists():
        raise SystemExit(f"{root} is not a show folder (no config.yaml). Run inside one, or pass --show DIR.")
    return root


ROOT = _show_dir()
CFG = yaml.safe_load((ROOT / "config.yaml").read_text())
P = {k: ROOT / v for k, v in CFG["paths"].items()}
SHOW_NAME = CFG["show"].get("name") or CFG.get("site", {}).get("title") or "the show"


def read_json(path, default=None):
    path = Path(path)
    return json.loads(path.read_text()) if path.exists() else default


def write_text(path, text):
    """Write atomically, so an interrupted run never leaves half a file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def write_json(path, data):
    write_text(path, json.dumps(data, ensure_ascii=False, indent=1))


class Loader(yaml.SafeLoader):
    """Dates stay strings, quoted or not, so hand edits cannot change their type."""


Loader.yaml_implicit_resolvers = {k: [r for r in v if r[0] != "tag:yaml.org,2002:timestamp"]
                                  for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()}


def load_yaml(name, key):
    path = ROOT / name
    return ((yaml.load(path.read_text(), Loader) or {}).get(key) or []) if path.exists() else []


def save_yaml(name, key, value):
    write_text(ROOT / name, yaml.safe_dump({key: value}, sort_keys=False, allow_unicode=True, width=100))


_warned = set()


def spec(*names):
    """Cut sections out of SHOW.md by heading prefix, e.g. spec("## 0.", "### Step D").
    A section the show's rulebook leaves out is skipped with a warning, so a short rulebook still works."""
    text, out = (ROOT / "SHOW.md").read_text(), []
    for name in names:
        level = name.split(" ")[0]
        m = re.search(rf"^{re.escape(name)}.*?(?=^#{{1,{len(level)}}} |\Z)", text, re.S | re.M)
        if not m:
            if name not in _warned:
                _warned.add(name)
                print(f"SHOW.md has no section starting with {name!r}; skipped", file=sys.stderr)
            continue
        out.append(m.group(0).strip().rstrip("-").strip())
    return "\n\n".join(out)
