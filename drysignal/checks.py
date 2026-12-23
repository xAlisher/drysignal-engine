"""Rules a program can check, so they are not left to a model's word."""
import re
from . import cast, common
from .cast import NARRATOR

STATION_ID = common.CFG["show"].get("station_id") or ""
V = common.CFG["show"].get("verdict", "Verdict") or ""
QUOTE = re.compile(r'["“]([^"“”]+)["”]')
CLICHE = re.compile(
    r"\b("
    r"that'?s a great point|let'?s unpack|let'?s dive in|at the end of the day|"
    r"it'?s worth noting|delve into|in a world where|raises an important question"
    r")\b",
    re.I,
)


def words(script):
    return sum(len(l["text"].split()) for s in script["sections"] for l in s["lines"])


def norm(s):
    return re.sub(r"[^\w ]+", "", s.lower()).strip()


def clean_ledger(ledger, known_urls):
    """Drop malformed claims. Returns (ledger, notes). URLs nobody had seen before are flagged, not trusted silently."""
    notes, claims, ids, quoted = [], [], set(), set()
    for c in ledger["claims"]:
        if c["id"] in ids or not c["source_url"].startswith(("http://", "https://")):
            notes.append(f"dropped {c['id']}: duplicate id or no source URL")
            continue
        ids.add(c["id"])
        q = c.get("short_quote")
        if q and (len(q.split()) >= 15 or c["source_url"] in quoted):
            notes.append(f"{c['id']}: quote removed (too long, or a second one from the same source)")
            c.pop("short_quote")
        elif q:
            quoted.add(c["source_url"])
        if c["source_url"] not in known_urls:
            notes.append(f"{c['id']}: source added while reconciling: {c['source_url']}")
        claims.append(c)
    return {**ledger, "claims": claims}, notes


def liveliness_stats(script):
    """Summary pacing and balance metrics for production notes."""
    lines = [l for s in script["sections"] for l in s["lines"]]
    host = [l for l in lines if l["speaker"] in HOSTS]
    counts = [len(l["text"].split()) for l in host]
    w = {h: sum(len(l["text"].split()) for l in host if l["speaker"] == h) for h in HOSTS}
    total_w = max(1, sum(w.values()))
    short = sum(1 for c in counts if c <= 15)
    return {
        "host_turns": len(host),
        "narrator_lines": sum(1 for l in lines if l["speaker"] == NARRATOR),
        "avg_words": round(sum(counts) / max(1, len(counts)), 1),
        "longest_turn": max(counts, default=0),
        "short_volley_pct": round(100 * short / max(1, len(counts))),
        **{f"{h}_pct": round(100 * w[h] / total_w) for h in HOSTS},
    }


HOSTS = cast.IDS


def host_lines(script, host):
    """One host's lines, numbered across the whole script the way lint and the fact-checker number them."""
    lines = [l for sec in script["sections"] for l in sec["lines"]]
    return [{"line": i, "text": l["text"], "claims": l["claims"], **({"pace": l["pace"]} if l.get("pace") else {}),
             "before": lines[i - 2]["text"] if i > 1 else "", "after": lines[i]["text"] if i < len(lines) else ""}
            for i, l in enumerate(lines, 1) if l["speaker"] == host]


def merge_host(script, rewrites, ledger, host):
    """Put a host's own model's wording into its lines. A rewrite is refused, and the line kept as it was, if it
    is not that host's line, cites a claim the host may not use (a guest chair may use any), grows much longer, loses its "Verdict." opening,
    or carries a URL or markup. Returns (script, numbers of the lines changed, reasons for refusals)."""
    show = common.CFG["show"]
    who = cast.name(host)
    lane = {c["id"]: c["found_by"] for c in ledger["claims"]}
    lines = [l for sec in script["sections"] for l in sec["lines"]]
    changed, refused = [], []
    for rw in rewrites:
        i = rw["line"]
        if not 1 <= i <= len(lines) or lines[i - 1]["speaker"] != host:
            refused.append(f"line {i}: not a {who} line")
            continue
        old, text = lines[i - 1], rw["text"].strip()
        n_old, n_new = len(old["text"].split()), len(text.split())
        bad_claims = [c for c in rw["claims"] if c not in lane
                      or not (host in cast.GUESTS or lane[c] in (host, "both") or c in old["claims"])]
        why = (f"claims {bad_claims} not {who}'s to cite" if bad_claims
               else f"{n_new} words for {n_old}" if n_new > max(n_old * 1.4, n_old + 15) or n_new > show.get("max_turn_words", 160)
               else "lost its verdict opening" if V and old["text"].startswith(V) and not text.startswith(V)
               else "URL or markup" if re.search(r"https?://|www\.|[*_#`\[\]]", text)
               else "empty" if not text else "")
        if why:
            refused.append(f"line {i}: {why}")
            continue
        if text != old["text"]:
            old.update(text=text, claims=rw["claims"], **({"pace": rw["pace"]} if rw.get("pace") else {}))
            changed.append(i)
    return script, changed, refused


def lint(script, ledger, floor, archive_empty):
    show = common.CFG["show"]
    claims = {c["id"]: c for c in ledger["claims"]}
    quotes = [norm(c["short_quote"]) for c in claims.values() if c.get("short_quote")]
    out, lines, n = [], [l for s in script["sections"] for l in s["lines"]], words(script)
    max_turn = show.get("max_turn_words", 160)
    if n < floor:
        out.append(f"too short: {n} words, need at least {floor}")
    if n > show["words_max"] * 1.03:
        out.append(f"too long: {n} words, limit {show['words_max']}")
    if STATION_ID and not any(l["speaker"] == NARRATOR and norm(l["text"]) == norm(STATION_ID)
                              for l in script["sections"][0]["lines"]):
        out.append("the station ID is missing from the cold open")
    if len(script["callbacks"]) > 3:
        out.append("more than 3 callbacks")
    if archive_empty and script["callbacks"]:
        out.append("callbacks to earlier episodes, but there are none")
    for i, l in enumerate(lines, 1):
        for c in l["claims"]:
            if c not in claims:
                out.append(f"line {i}: claim {c} is not in the ledger")
        if re.search(r"https?://|www\.|[*_#`\[\]]", l["text"]):
            out.append(f"line {i}: URL or markup in spoken text")
        if l["speaker"] in HOSTS:
            if m := CLICHE.search(l["text"]):
                out.append(f"line {i}: AI-podcast cliché ({m.group(0)!r}); rewrite in plain spoken English")
            wc = len(l["text"].split())
            if max_turn and wc > max_turn:
                out.append(f"line {i}: monologue too long ({wc} words, keep turns under {max_turn} words)")
        for q in QUOTE.findall(l["text"]):
            if len(q.split()) >= 15:
                out.append(f"line {i}: quote of 15 words or more")
            elif len(q.split()) >= 4 and not any(norm(q) in k or k in norm(q) for k in quotes):
                out.append(f"line {i}: quoted words are not a ledger quote: {q}")
    for s in script["sections"]:
        if V and s["kind"] in ("deep", "medium") and not any(l["text"].startswith(V) for l in s["lines"]):
            out.append(f"section {s['title']!r} has no line starting with \"{V}.\"")
    return out


def apply_fixes(script, problems, ledger):
    """Put the checker's corrections in. Facts it brought along join the ledger, so every line stays sourced."""
    fixes = {p["line"]: p["replacement_line"].strip() for p in problems}
    wrong = {c for p in problems for c in p.get("wrong_claims", [])}
    claims, new = list(ledger["claims"]), {}
    line_story = [s["story_ids"][0] if s["story_ids"] else "" for s in script["sections"] for _ in s["lines"]]
    for p in problems:
        for f in p.get("new_facts", []):
            if fixes[p["line"]] and f["source_url"].startswith(("http://", "https://")) and 0 < p["line"] <= len(line_story):
                claims.append({**f, "id": f"f{len(claims) + 1}", "story_id": line_story[p["line"] - 1], "found_by": "both"})
                new.setdefault(p["line"], []).append(claims[-1]["id"])
    i, sections = 0, []
    for s in script["sections"]:
        kept = []
        for l in s["lines"]:
            i += 1
            text = fixes.get(i, l["text"])
            if text:
                kept.append({**l, "text": text, "claims": [c for c in l["claims"] if c not in wrong] + new.get(i, [])})
        if kept:
            sections.append({**s, "lines": kept})
    return {**script, "sections": sections}, {**ledger, "claims": [c for c in claims if c["id"] not in wrong]}


def to_markdown(script, date):
    out = [f"# {script['title']}", f"{common.SHOW_NAME}, {date}"]
    for s in script["sections"]:
        out.append(f"## {s['title']}")
        out += [f"**[{l['text']}]**" if l["speaker"] == NARRATOR else f"**{cast.name(l['speaker'])}:** {l['text']}"
                for l in s["lines"]]
    return "\n\n".join(out) + "\n"
