"""Static site. Everything in site/ is rebuilt from archive/ and threads.yaml."""
import http.server, io, os, re, shutil
from datetime import date as Date, datetime, time as Time, timezone
from email.utils import format_datetime
from html import escape as h
from . import cast
from .common import CFG, P, load_yaml, read_json, write_text

S = CFG["site"]
VERDICT = CFG["show"].get("verdict", "Verdict") or ""
GUID = re.sub(r"[^a-z0-9]+", "-", S["title"].lower()).strip("-") or "episode"
# Each host's name in the transcript gets its own colour, from cast `color` or this calm palette, in cast order.
PALETTE = ["var(--dim)", "var(--link)", "#b9a7d6", "#a7c4a0", "#d6a7a7", "#c9b98f"]
HOST_CSS = "".join(f".{hid} .who{{color:{cast.BY_ID[hid].get('color') or PALETTE[i % len(PALETTE)]}}}"
                   for i, hid in enumerate(cast.IDS) if re.fullmatch(r"[a-z][a-z0-9-]*", hid))
CSS = """
:root{--bg:#14171a;--panel:#1b1f23;--ink:#d9dcd8;--dim:#8d959a;--line:#2b3136;--signal:#e0a458;--link:#9cc3c9;
--mono:ui-monospace,"JetBrains Mono","DejaVu Sans Mono",Menlo,monospace;color-scheme:dark}
*{box-sizing:border-box}html{background:var(--bg);color:var(--ink);font:18px/1.6 Charter,"Bitstream Charter","Source Serif 4",Georgia,serif;
-webkit-text-size-adjust:100%}body{margin:0 auto;max-width:44rem;padding:1.5rem 1.25rem 5rem}
a{color:var(--link);text-underline-offset:.2em;text-decoration-thickness:1px}a:focus-visible,button:focus-visible,summary:focus-visible{outline:2px solid var(--signal);outline-offset:3px}
header{display:flex;justify-content:space-between;align-items:baseline;gap:1rem;padding-bottom:1rem;border-bottom:1px solid var(--line)}
header a{color:var(--ink);text-decoration:none;font-weight:700}nav a{color:var(--dim);font-weight:400;margin-left:1rem}
h1{font-size:clamp(1.8rem,6vw,2.6rem);line-height:1.12;margin:2.2rem 0 .6rem;text-wrap:balance}h1 a{color:inherit;text-decoration:none}
h2{font-size:1.3rem;margin:2.8rem 0 .6rem;line-height:1.25}h3{font-size:1.05rem;margin:1.8rem 0 .3rem}
p{margin:.6rem 0}ul,ol{padding-left:1.2rem}li{margin:.35rem 0}.dim,.meta{color:var(--dim)}
.meta,time,.src,.t,.k{font-family:var(--mono);font-size:.72rem;letter-spacing:0}.src{overflow-wrap:anywhere}
audio{width:100%;margin:1rem 0}.archive{list-style:none;padding:0}.archive li{display:grid;grid-template-columns:7rem 1fr;gap:0 1rem;padding:.8rem 0;border-top:1px solid var(--line);align-items:baseline}
.archive p{grid-column:2;margin:.2rem 0 0;color:var(--dim);font-size:.92rem}
.line{display:grid;grid-template-columns:4.6rem 1fr;gap:0 .9rem;margin:.7rem 0}.line>div{min-width:0}.who{font-weight:700;display:block;font-size:.8rem;color:var(--dim)}
.dir{color:var(--signal);font-style:italic}
.t{background:none;border:0;padding:.35rem 0;color:var(--dim);cursor:pointer;text-align:left}.t:hover,.now .t{color:var(--signal)}
.verdict{border-top:1px solid var(--line);border-bottom:1px solid var(--line);padding:.6rem 0;margin:1.2rem 0}
.k{color:var(--dim)}.k.vendor,.k.rumor,.k.guess{color:var(--signal)}details{margin-top:3rem;border-top:1px solid var(--line);padding-top:1rem}summary{cursor:pointer;color:var(--dim)}details{font-size:.9rem}
.notice{background:var(--panel);padding:.8rem 1rem}
.tag{font-family:var(--mono);font-size:.72rem;vertical-align:middle;padding:.12rem .42rem;border:1px solid var(--signal);color:var(--signal);border-radius:3px;margin-left:.5rem}
@media(max-width:34rem){html{font-size:17px}.archive li{grid-template-columns:1fr}.archive p{grid-column:1}.line{grid-template-columns:1fr}.t{padding:.2rem 0}}
"""
JS = """const a=document.querySelector('audio'),L=[...document.querySelectorAll('.line[data-t]')];
if(a){L.forEach(l=>l.querySelector('.t').onclick=()=>{a.currentTime=+l.dataset.t;a.play()});let c;
a.ontimeupdate=()=>{let n=null;for(const l of L){if(+l.dataset.t<=a.currentTime+.05)n=l;else break}
if(n!==c){c&&c.classList.remove('now');n&&n.classList.add('now');c=n}}}"""


def clock(s):
    s = int(s or 0)
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60}:{s % 60:02}"


def nice(d):
    d = Date.fromisoformat(str(d))
    return f"{d:%A}, {d.day} {d:%B %Y}"


def link(url, text):
    return f'<a href="{h(url)}" rel="noreferrer">{h(text)}</a>' if url.startswith(("http://", "https://")) else h(text)


def page(title, body, up=""):
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{h(title)}</title><link rel="stylesheet" href="{up}style.css"><link rel="icon" href="data:,">'
            f'<link rel="alternate" type="application/rss+xml" title="{h(S["title"])}" href="{up}feed.xml"></head><body>'
            f'<header><a href="{up}index.html">{h(S["title"])}</a><nav><a href="{up}threads/index.html">Threads</a><a href="{up}feed.xml">Podcast feed</a></nav></header>'
            f'<main>{body}</main><script src="{up}player.js"></script></body></html>\n')


def player(e, base):
    if not e["mp3"]:
        return '<p class="notice">The voices failed today, so this one is text only. The transcript and notes are complete.</p>'
    return f'<audio controls preload="metadata" src="{base}episode.mp3"></audio>'


def meta(e):
    return f'<p class="meta">{h(nice(e["date"]))}{", " + clock(e["seconds"]) if e["seconds"] else ""}</p>'


def tag_badge(e):
    return f'<span class="tag">{h(e["tag"])}</span>' if e.get("tag") else ""


def title_text(e):
    return f'[{e["tag"]}] {e["title"]}' if e.get("tag") else e["title"]


def episode_page(e, threads):
    n_t = {t["id"]: t for t in threads}
    out = [f'<h1>{h(e["title"])}{tag_badge(e)}</h1>', meta(e), player(e, "")]
    if e["fetcher_only"]:
        out.append('<p class="notice">Research tools failed today. Every story here is fetcher-only: it rests on the feeds alone.</p>')
    out += [f'<p>{h(s)}</p>' for s in e["summary"]]
    out.append("<h2>Rundown</h2><ol>" + "".join(f'<li>{h(s["title"])}</li>' for s in e["rundown"]) + "</ol>")
    touched = [t for t in threads if e["date"] in map(str, t.get("episodes", []))]
    if touched:
        out.append("<h2>Threads</h2><ul>" + "".join(f'<li><a href="../../threads/{h(t["id"])}.html">{h(t["title"])}</a></li>' for t in touched) + "</ul>")
    out.append("<h2>The facts behind the jokes</h2>")
    used = {c for s in e["sections"] for l in s["lines"] for c in l["claims"]}
    for s in e["rundown"]:
        facts = [c for c in e["ledger"]["claims"] if c["story_id"] == s["id"] and (c["id"] in used or e["failed"])]
        if facts:
            out.append(f'<h3>{h(s["title"])}</h3><ul>' + "".join(
                f'<li>{h(c["claim"])} <span class="src">{link(c["source_url"], c["source_name"])}</span> <span class="k {c["confidence"]}">{c["confidence"]}</span></li>'
                for c in facts) + "</ul>")
    out.append("<h2>Transcript</h2>")
    for s in e["sections"]:
        out.append(f'<h3>{h(s["title"])}</h3>')
        for l in s["lines"]:
            t = l.get("t")
            stamp = f'<button class="t" aria-label="Play from {clock(t)}">{clock(t)}</button>' if t is not None else "<span></span>"
            text = f'<span class="dir">[{h(l["text"])}]</span>' if l["speaker"] == cast.NARRATOR else f'<span class="who">{h(cast.name(l["speaker"]))}</span>{h(l["text"])}'
            out.append(f'<div class="line {l["speaker"]}{" verdict" if VERDICT and l["text"].startswith(VERDICT) else ""}"{f" data-t={t}" if t is not None else ""}>{stamp}<div>{text}</div></div>')
    out.append("<details><summary>Production notes</summary>" + "".join(
        f'<h3>{h(r["title"])}</h3><ul>' + "".join(f"<li>{h(i)}</li>" for i in r["items"]) + "</ul>" for r in e["report"]) + "</details>")
    return page(f'{e["title"]}, {S["title"]}', "".join(out), "../../")


def thread_page(t, eps):
    rows = "".join(f'<li><time>{h(str(x["date"]))}</time><div>{h(x["event"])} <span class="src">{link(x["source_url"], "source")}</span>'
                   + (f' <a href="../episodes/{x["episode"]}/index.html">episode</a>' if x.get("episode") in eps else "") + "</div></li>"
                   for x in sorted(t["timeline"], key=lambda x: str(x["date"]), reverse=True))
    ep = "".join(f'<li><a href="../episodes/{d}/index.html">{h(eps[d]["title"])}</a> <time>{d}</time></li>' for d in map(str, t.get("episodes", [])) if d in eps)
    return page(f'{t["title"]}, {S["title"]}', f'<h1>{h(t["title"])}</h1><p class="meta">{h(t["status"])}, opened {h(str(t["opened"]))}</p><p>{h(t["summary"])}</p>'
                f'<h2>Open questions</h2><ul>{"".join(f"<li>{h(q)}</li>" for q in t["open_questions"]) or "<li>None left.</li>"}</ul>'
                f'<h2>Timeline</h2><ul class="archive">{rows}</ul>' + (f"<h2>Episodes</h2><ul>{ep}</ul>" if ep else ""), "../")


def feed(eps):
    base, items = S["base_url"], []
    for e in eps:
        if not e["mp3"]:
            continue
        url = f'{base}/episodes/{e["date"]}/'
        size = (P["archive"] / e["date"] / "episode.mp3").stat().st_size
        pub = format_datetime(datetime.combine(Date.fromisoformat(e["date"]), Time(7), timezone.utc))
        items.append(f'<item><title>{h(title_text(e))}</title><link>{url}</link><guid isPermaLink="false">{GUID}-{e["date"]}</guid><pubDate>{pub}</pubDate>'
                     f'<description>{h(" ".join(e["summary"]))}</description><enclosure url="{url}episode.mp3" length="{size}" type="audio/mpeg"/>'
                     f'<itunes:duration>{int(e["seconds"])}</itunes:duration></item>')
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>'
            f'<title>{h(S["title"])}</title><link>{base}/</link><description>{h(S.get("description", "A daily show for one listener."))}</description>'
            f'<language>{h(S.get("language", "en"))}</language><itunes:author>{h(cast.and_list([cast.name(i) for i in cast.IDS]))} (AI hosts)</itunes:author><itunes:explicit>false</itunes:explicit>{"".join(items)}</channel></rss>\n')


def build():
    site = P["site"]
    eps = sorted((read_json(p) for p in P["archive"].glob("*/episode.json")), key=lambda e: e["date"], reverse=True)
    threads = load_yaml("threads.yaml", "threads")
    write_text(site / "style.css", CSS + HOST_CSS)
    write_text(site / "player.js", JS)
    for e in eps:
        d = site / "episodes" / e["date"]
        write_text(d / "index.html", episode_page(e, threads))
        if e["mp3"]:
            (d / "episode.mp3").unlink(missing_ok=True)
            try:
                os.link(P["archive"] / e["date"] / "episode.mp3", d / "episode.mp3")
            except OSError:
                shutil.copy(P["archive"] / e["date"] / "episode.mp3", d / "episode.mp3")
    by_date = {e["date"]: e for e in eps}
    for t in threads:
        write_text(site / "threads" / f'{t["id"]}.html', thread_page(t, by_date))
    order = sorted(threads, key=lambda t: ("active", "dormant", "closed").index(t["status"]))
    write_text(site / "threads/index.html", page(f'Threads, {S["title"]}', "<h1>Threads</h1><p>Stories that are not finished yet.</p><ul class=\"archive\">" + "".join(
        f'<li><time>{h(t["status"])}</time><a href="{h(t["id"])}.html">{h(t["title"])}</a><p>{h(t["summary"])}</p></li>' for t in order) + "</ul>", "../"))
    if eps:
        e = eps[0]
        base = f'episodes/{e["date"]}/'
        body = (f'<h1><a href="{base}index.html">{h(e["title"])}</a>{tag_badge(e)}</h1>{meta(e)}{player(e, base)}' + f'<p>{h(e["summary"][0])}</p>'
                + "<ol>" + "".join(f'<li>{h(s["title"])}</li>' for s in e["rundown"]) + f'</ol><p><a href="{base}index.html">Show notes and transcript</a></p>')
        if eps[1:]:
            body += '<h2>Earlier</h2><ul class="archive">' + "".join(
                f'<li><time>{e["date"]}</time><a href="episodes/{e["date"]}/index.html">{h(e["title"])}</a>{tag_badge(e)}<p>{h(e["summary"][0])}</p></li>' for e in eps[1:]) + "</ul>"
    else:
        body = "<h1>Nothing on air yet</h1><p>The first episode appears here after the first run.</p>"
    write_text(site / "index.html", page(S["title"], body))
    write_text(site / "feed.xml", feed(eps))


class Handler(http.server.SimpleHTTPRequestHandler):
    """Static files plus byte ranges (needed for seeking), and feed links on whatever address the client used."""
    protocol_version = "HTTP/1.1"

    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(P["site"]), **k)

    def list_directory(self, path):
        self.send_error(404)

    def send_head(self):
        path = self.translate_path(self.path)
        if path.endswith("feed.xml") and os.path.isfile(path):
            host = self.headers.get("Host", "")
            text = open(path).read()
            if re.fullmatch(r"[A-Za-z0-9.-]+(:\d+)?", host):
                text = text.replace(S["base_url"], f"http://{host}")
            body = text.encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/rss+xml; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return io.BytesIO(body)
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if not m or not any(m.groups()) or not os.path.isfile(path):
            return super().send_head()
        size = os.path.getsize(path)
        lo, hi = m.groups()
        start = int(lo) if lo else max(0, size - int(hi))
        end = min(int(hi), size - 1) if lo and hi else size - 1
        if start > end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        f = open(path, "rb")
        f.seek(start)
        self.left = end - start + 1
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(self.left))
        self.end_headers()
        return f

    def end_headers(self):
        self.send_header("Accept-Ranges", "bytes")
        super().end_headers()

    def copyfile(self, src, dst):
        left, self.left = getattr(self, "left", None), None
        try:
            if left is None:
                return shutil.copyfileobj(src, dst)
            while left and (b := src.read(min(65536, left))):
                dst.write(b)
                left -= len(b)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def log_message(self, *a):
        pass


def serve(port=None):
    http.server.ThreadingHTTPServer(("0.0.0.0", port or S["port"]), Handler).serve_forever()
