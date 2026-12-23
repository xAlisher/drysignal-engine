"""RSS fetcher and page watcher. Writes fetcher/out/<date>.jsonl, health.json, watch/*.json."""
import calendar, concurrent.futures, hashlib, html, json, re, time, urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin
import feedparser, yaml
from .common import CFG, P, ROOT, read_json, write_json, write_text

UA = {"User-Agent": "Mozilla/5.0 (compatible; rss-reader)"}


def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return r.read(8_000_000)


def clean(s, n=600):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()[:n]


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.href, self.buf = {}, None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href, self.buf = dict(attrs).get("href"), []

    def handle_data(self, data):
        if self.href:
            self.buf.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            text = clean(" ".join(self.buf), 200)
            if len(text) > 15:
                self.links[self.href] = text
            self.href = None


def parse_feed(name, category, raw, now, seen):
    cutoff, items = now - CFG["fetch"]["lookback_hours"] * 3600, []
    feed, skipped = feedparser.parse(raw), 0
    if not feed.entries:
        raise ValueError("no entries")
    known_feed = f"feed:{name}" in seen
    for e in feed.entries:
        url = e.get("link", "")
        stamp = e.get("published_parsed") or e.get("updated_parsed")
        ts = calendar.timegm(stamp) if stamp else None
        key = hashlib.sha1((e.get("id") or url).encode()).hexdigest()[:16]
        if key in seen or not url.startswith("http"):
            continue
        # An undated item is only news if the feed was already known without it.
        if (ts is not None and ts < cutoff) or (ts is None and not known_feed):
            if ts is None:
                seen[key] = now
            continue
        seen[key] = now
        if len(items) >= CFG["fetch"]["max_per_feed"]:
            skipped += 1  # over the cap: counted in health.json, not carried into a later run
            continue
        items.append({"title": clean(e.get("title"), 300), "url": url, "source": name, "category": category,
                      "published": datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None,
                      "summary": clean(e.get("summary")), "tags": [t.term for t in e.get("tags", []) if t.get("term")][:8]})
    seen[f"feed:{name}"] = now
    return items, skipped


def run(date):
    out = P["fetcher"]
    (out / "watch").mkdir(parents=True, exist_ok=True)
    src = yaml.safe_load((ROOT / "feeds.yaml").read_text())
    now, seen = time.time(), read_json(out / "seen.json", {})
    health, items = {}, []

    def fetch(entry):
        name, (category, url) = entry
        try:
            return name, category, url, get(url), None
        except Exception as e:
            return name, category, url, None, f"{type(e).__name__}: {e}"[:200]

    with concurrent.futures.ThreadPoolExecutor(12) as pool:
        feeds, pages = list(pool.map(fetch, src["feeds"].items())), list(pool.map(fetch, src["watch"].items()))
    for name, category, url, raw, err in feeds:
        new, skipped = [], 0
        try:
            if not err:
                new, skipped = parse_feed(name, category, raw, now, seen)
        except Exception as e:
            err = f"{type(e).__name__}: {e}"[:200]
        items += new
        health[name] = {"ok": not err, "error": err, "new": len(new), "over_cap": skipped, "url": url}
    for name, category, url, raw, err in pages:
        snap, links = out / "watch-state" / f"{name}.json", {}
        if not err:
            p = Links()
            p.feed(raw.decode("utf-8", "replace"))
            links = {urljoin(url, h): t for h, t in p.links.items()}
            err = None if links else "no links found"
        old = read_json(snap)
        added = [{"title": t, "url": u} for u, t in links.items() if old is not None and u not in old]
        if links:
            write_json(snap, {**(old or {}), **links})
        prev = read_json(out / "watch" / f"{name}.json", {})
        if prev.get("date") == date:  # a second run today keeps this morning's diff
            added = prev["added"] + added
        write_json(out / "watch" / f"{name}.json", {"date": date, "page": url, "category": category,
                                                   "baseline": old is None, "added": added[:40]})
        health[f"watch:{name}"] = {"ok": not err, "error": err, "new": len(added), "url": url}

    path = out / f"{date}.jsonl"
    before = path.read_text() if path.exists() else ""
    write_text(path, before + "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items))
    write_json(out / "seen.json", {k: t for k, t in seen.items() if k.startswith("feed:") or now - t < 60 * 86400})
    write_json(out / "health.json", {"date": date, "feeds": health})
    return items, health


def load(date):
    """Everything the editor may pick from, as one list."""
    path = P["fetcher"] / f"{date}.jsonl"
    items = [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []
    for w in sorted((P["fetcher"] / "watch").glob("*.json")):
        d = read_json(w)
        if d["date"] == date:
            items += [{"title": a["title"], "url": a["url"], "source": f"watch:{w.stem}", "category": d["category"],
                       "published": None, "summary": "", "tags": []} for a in d["added"]]
    return [{"id": f"i{n}", **i} for n, i in enumerate(items, 1)]
