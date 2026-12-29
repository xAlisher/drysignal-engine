"""The daily run. Every step writes its result to work/<date>/ and is skipped if that file exists."""
import copy, re, shutil, subprocess, traceback
from datetime import date as Date, timedelta
from concurrent.futures import ThreadPoolExecutor
from . import agents, cast, checks, common, cover, fetch, page_reader, prompts as pr, schemas as sc, site, voice
from .common import CFG, P, load_yaml, read_json, save_yaml, write_json, write_text

SHOW = CFG["show"]
APOLOGY = SHOW.get("apology") or "Silence."


def notify(title, msg):
    """A desktop notification where one is available; never fails the run."""
    if not SHOW.get("notify", True):
        return
    try:
        subprocess.run(["notify-send", title, msg], check=False, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def say(msg):
    print(msg, flush=True)


class Run:
    def __init__(self, date):
        self.date, self.work, self.log, self.voice_notes = date, P["work"] / date, [], {}
        self.work.mkdir(parents=True, exist_ok=True)

    def step(self, name, fn):
        path = self.work / f"{name}.json"
        if path.exists():
            say(f"{name}: already done")
            return read_json(path)
        say(f"{name}: running")
        out = fn()
        write_json(path, out)
        return out

    def agent(self, role, system, task, schema, web=False, **data):
        task = task.replace("{date}", self.date)
        return agents.call(role, system, f"{task}\n\n{pr.data(**data)}", schema, web, self.work / "agents.jsonl")


def archive_summaries(before, limit=30):
    eps = [read_json(p) for p in sorted(P["archive"].glob("*/episode.json"))]
    return [{"date": e["date"], "title": e["title"], "summary": e["summary"]} for e in eps if e["date"] < before][-limit:]


def recent_gags(date):
    week = (Date.fromisoformat(date) - timedelta(days=7)).isoformat()
    return [g for g in load_yaml("gags.yaml", "gags") if week <= str(g["date"]) < date]


def fetcher_ledger(rundown, items):
    """Without research, the feeds are all we may claim."""
    by_id, claims = {i["id"]: i for i in items}, []
    for s in rundown["stories"]:
        for i in filter(None, map(by_id.get, s["item_ids"])):
            claims.append({"id": f"c{len(claims) + 1}", "story_id": s["id"], "source_url": i["url"], "source_name": i["source"],
                           "claim": f"{i['source']} reports: {i['title']}. {i['summary']}", "found_by": "both", "confidence": "vendor"})
    return {"claims": claims, "disagreements": [], "settled": [], "dropped": []}


def real_sources(found, log):
    """Replace search redirect links with the address they lead to; drop facts whose link leads nowhere."""
    urls = {f["source_url"] for s in found["stories"] for f in s["facts"]}
    with ThreadPoolExecutor(8) as pool:
        real = dict(zip(urls, pool.map(page_reader.resolve, urls)))
    fixed = sum(1 for u, v in real.items() if v and v != u)
    lost = [u for u, v in real.items() if not v]
    for s in found["stories"]:
        s["facts"] = [{**f, "source_url": real[f["source_url"]]} for f in s["facts"] if real[f["source_url"]]]
    if fixed or lost:
        log.append(f"Research sources: {fixed} redirect links resolved to real addresses, {len(lost)} unresolvable and dropped.")
    return found


def research(r, rundown, threads, past):
    def lane(host):
        extra = {"threads": threads, "archive": past} if cast.BY_ID[host].get("archive") else {}
        return r.step(f"research-{host}", lambda: real_sources(
            r.agent(host, pr.RESEARCHER(host), pr.RESEARCH_TASK, sc.RESEARCH, web=True, rundown=rundown["stories"], **extra), r.log))
    with ThreadPoolExecutor(2) as pool:
        jobs = {h: pool.submit(lane, h) for h in cast.LANES}
    found = {}
    for h, j in jobs.items():
        try:
            found[h] = j.result()
        except agents.AgentError as e:
            r.log.append(f"Research lane failed: {e}")
    return found


def studio(r, rundown, ledger, threads, past):
    """The studio table: the two researching hosts open blind (round 1), the challenger answers the lead (round 2),
    the lead answers back (round 3), then each guest chair reads the whole exchange (round 4 on)."""
    A, B = cast.LEAD, cast.CHALLENGER
    weekday = Date.fromisoformat(r.date).strftime("%A")
    base = dict(rundown=rundown["stories"], ledger=ledger, threads=threads, archive=past, recent_gags=recent_gags(r.date))

    def turn(key, host, task, **extra):
        return r.step(f"studio-{key.rsplit('_', 1)[1]}-{host}", lambda: r.agent(
            f"{host}_studio", pr.STUDIO_HOST(host), task.replace("{weekday}", weekday), sc.STUDIO_ROUND, **base, **extra))

    tape = {}
    with ThreadPoolExecutor(2) as pool:
        jobs = {h: pool.submit(turn, f"{h}_r1", h, pr.studio_r1(h)) for h in (A, B)}
    for h, j in jobs.items():
        try:
            tape[f"{h}_r1"] = j.result()
        except agents.AgentError as e:
            r.log.append(f"Studio round 1 failed for {cast.name(h)}: {e}")
    if len(tape) < 2:
        return tape
    try:
        tape[f"{B}_r2"] = turn(f"{B}_r2", B, pr.STUDIO_R2_TASK, **tape)
    except agents.AgentError as e:
        r.log.append(f"Studio round 2 failed for {cast.name(B)}: {e}")
        return guest_chairs(r, tape, turn)
    try:
        tape[f"{A}_r3"] = turn(f"{A}_r3", A, pr.STUDIO_R3_TASK, **tape)
    except agents.AgentError as e:
        r.log.append(f"Studio round 3 failed for {cast.name(A)}: {e}")
    return guest_chairs(r, tape, turn)


def guest_chairs(r, tape, turn):
    """Rounds 4 on: each guest reads everything said so far and comes in from outside it. No web access."""
    if not SHOW.get("guest_chairs", True):
        return tape
    for i, g in enumerate(cast.GUESTS):
        key = f"{g}_r{4 + i}"
        try:
            tape[key] = turn(key, g, pr.studio_guest(g, list(tape)), **tape)
        except agents.AgentError as e:
            r.log.append(f"Studio round {4 + i} failed for {cast.name(g)}, the show goes on without it: {e}")
    return tape


def write_and_check(r, rundown, ledger, threads, past, fetcher_only):
    show = common.CFG["show"]
    floor = show["words_floor"] if rundown["thin_day"] else show["words_min"]
    if fetcher_only:
        floor = 0
    thin = pr.FETCHER_ONLY if fetcher_only else ("It is a thin news day: go shorter rather than pad, but not under "
                                                 f"{floor} words." if rundown["thin_day"] else "")
    task = (pr.WRITE_TASK.replace("{lo}", str(floor or 900)).replace("{hi}", str(show["words_max"])).replace("{thin}", thin)
            .replace("{weekday}", Date.fromisoformat(r.date).strftime("%A")))
    base = dict(rundown=rundown["stories"], ledger=ledger, threads=threads, archive=past, recent_gags=recent_gags(r.date))
    studio_tape = {}
    if not fetcher_only and show.get("studio", True):
        studio_tape = studio(r, rundown, ledger, threads, past)
    if studio_tape:
        task += pr.STUDIO_ASSEMBLY_NOTE
        base["studio_tape"] = studio_tape

    def draft(name, problems=None, previous=None):
        extra = {"first_draft": previous, "problems": problems} if problems else {}
        return r.step(name, lambda: r.agent("writer", pr.WRITER(), task + (pr.REVISE_TASK if problems else ""),
                                            sc.SCRIPT, **base, **extra))

    def lint(s):
        return checks.lint(s, ledger, floor, not past)

    def factcheck(name, s):
        numbered, i = [], 0
        for sec in s["sections"]:
            for l in sec["lines"]:
                i += 1
                numbered.append({"line": i, "section": sec["title"], **l})
        out = r.step(name, lambda: r.agent("factcheck", pr.CHECKER(), pr.CHECK_TASK, sc.FACTCHECK, web=True,
                                           script=numbered, ledger=ledger, rundown=rundown["stories"]))
        bad = len({(p["line"], p["sentence"]) for p in out["problems"]}) / max(1, out["factual_sentences"])
        say(f"{name}: {len(out['problems'])} problems in {out['factual_sentences']} factual sentences ({bad:.0%})")
        return out, bad

    def own_voice(n, s):
        """The `own_voice` hosts' models say their lines again in their own words. Rule-breaking rewrites are put back."""
        if fetcher_only:
            return s
        for host in show.get("own_voice", []):
            if any(l["speaker"] == host for sec in s["sections"] for l in sec["lines"]):
                s = host_voice(f"{host}-voice-{n}", s, host)
        return s

    def host_voice(name, s, host):
        weekday = Date.fromisoformat(r.date).strftime("%A")
        mine = checks.host_lines(s, host)
        task = (pr.HOST_VOICE_TASK.replace("{weekday}", weekday).replace("{host_name}", cast.name(host))
                .replace("{claims_rule}", pr.CLAIMS_RULE[host]).replace("{budget}", str(sum(len(l["text"].split()) for l in mine))))
        try:
            out = r.step(name, lambda: r.agent(f"{host}_voice", pr.STUDIO_HOST(host), task, sc.HOST_VOICE,
                                               host_lines=mine, script=s, ledger=ledger))
        except agents.AgentError as e:
            r.log.append(f"{cast.name(host)}'s own-voice pass failed, the producer's wording stays: {e}")
            return s
        merge = lambda keep: checks.merge_host(copy.deepcopy(s), keep, ledger, host)
        before = set(lint(s))
        keep = list(out["lines"])
        new, changed, refused = merge(keep)
        broke = [p for p in lint(new) if p not in before]
        bad_lines = {int(m.group(1)) for p in broke if (m := re.match(r"line (\d+):", p))}
        if bad_lines:
            refused += [f"broke a rule: {p}" for p in broke if p.startswith("line ")]
            keep = [w for w in keep if w["line"] not in bad_lines]
            new, changed, _ = merge(keep)
        # Over the length cap: put back the lines that grew most, one at a time, until the script fits.
        orig = {l["line"]: len(l["text"].split()) for l in mine}
        growth = sorted(keep, key=lambda w: len(w["text"].split()) - orig.get(w["line"], 0), reverse=True)
        while any(not p.startswith("line ") for p in lint(new) if p not in before) and growth:
            w = growth.pop(0)
            keep.remove(w)
            refused.append(f"line {w['line']}: put back to fit the length limit")
            new, changed, _ = merge(keep)
        model = agents.roster().get(f"{host}_voice", "its model")
        note = f"{cast.name(host)} ({model}) said {len(changed)} of its {len(mine)} lines in its own words; {len(refused)} rewrites refused."
        r.voice_notes[host] = note
        r.log += [f"{cast.name(host)} rewrite refused, {p}" for p in refused[:12]]
        say(f"{name}: {note}")
        return new

    script = draft("draft-1")
    problems = lint(script)
    if problems:
        say(f"draft-1: {len(problems)} rule problems, revising")
        script = draft("draft-2", problems, script)
        r.log += [f"Rule check, not fixed by revision: {p}" for p in lint(script)]
    script = own_voice(1, script)
    check, bad = factcheck("factcheck-1", script)
    if bad > SHOW["factcheck_max_bad"]:
        r.log.append(f"First fact-check found problems in {bad:.0%} of factual sentences; rewritten once.")
        script = draft("draft-3", check["problems"], script)
        r.log += [f"Rule check after rewrite: {p}" for p in lint(script)]
        script = own_voice(2, script)
        check, bad = factcheck("factcheck-2", script)
        if bad > SHOW["factcheck_max_bad"]:
            r.log.append(f"Second fact-check failed too ({bad:.0%}). Script not published.")
            return None, check, ledger
    script, ledger = checks.apply_fixes(script, check["problems"], ledger)
    write_json(r.work / "ledger.json", ledger)
    return script, check, ledger


def update_memory(r, script, ledger):
    """Apply the memory agent's changes to threads.yaml and gags.yaml, once per episode."""
    threads = load_yaml("threads.yaml", "threads")
    mem = r.step("memory", lambda: r.agent("memory", pr.MEMORY(), pr.MEMORY_TASK, sc.MEMORY, script=script, ledger=ledger, threads=threads))
    if (r.work / "memory-applied").exists():
        return mem
    shutil.copy(common.ROOT / "threads.yaml", r.work / "threads-before.yaml")
    by_id, sources = {t["id"]: t for t in threads}, {c["source_url"] for c in ledger["claims"]}

    def events(new):
        return [{**e, "episode": r.date} for e in new if e["source_url"] in sources]
    for u in mem["updates"]:
        t = by_id.get(u["id"])
        if t:
            t.update(summary=u["summary"], status=u["status"], open_questions=u["open_questions"], last_moved=r.date)
            t["timeline"] = t["timeline"] + events(u["new_events"])
            t["episodes"] = sorted({*t.get("episodes", []), r.date})
    for n in mem["new_threads"]:
        if n["id"] not in by_id:
            threads.append({**n, "status": "active", "opened": r.date, "last_moved": r.date, "timeline": events(n["timeline"]),
                            "episodes": [r.date]})
    limit = (Date.fromisoformat(r.date) - timedelta(days=30)).isoformat()
    for t in threads:
        if t["id"] in mem["obituaries_aired"]:
            t["obituary_aired"] = r.date
        if t["status"] == "active" and str(t["last_moved"]) < limit:
            t["status"] = "dormant"
    save_yaml("threads.yaml", "threads", threads)
    save_yaml("gags.yaml", "gags", load_yaml("gags.yaml", "gags") + [{"date": r.date, "gag": g} for g in script["gags"]])
    (r.work / "memory-applied").touch()
    return mem


def report(r, rundown, ledger, check, health, notes, script=None):
    dead = [f"{k}: {v['error']}" for k, v in health.items() if not v["ok"]]
    pacing = []
    if script:
        st = checks.liveliness_stats(script)
        pacing = [
            f"{st['host_turns']} host turns, {st['narrator_lines']} {cast.NARRATOR_NAME} directions",
            f"Average turn: {st['avg_words']} words (longest: {st['longest_turn']}); short volleys (<=15 words): {st['short_volley_pct']}%",
            "Word share: " + " / ".join(f"{cast.name(h)} {st[f'{h}_pct']}%" for h in checks.HOSTS if st[f"{h}_pct"]),
        ]
    parts = [("Stories picked", [f"{s['title']} ({s['kind']}): {s['why']}" for s in rundown["stories"]]),
             ("Stories skipped", [f"{s['title']}: {s['why']}" for s in rundown["skipped"]]),
             ("Fact-check corrections", [f"{p['severity']}: {p['problem']}" for p in check["problems"]]),
             ("Settled while reconciling", [f"{s['question']} {s['answer']}" for s in ledger["settled"]]),
             ("Dropped claims", [f"{d['what']}: {d['why']}" for d in ledger["dropped"]]),
             ("Host models", [f"{k}: {v}" for k, v in agents.roster().items()] + list(r.voice_notes.values())),
             ("Pacing & balance", pacing),
             ("Dead feeds", dead), ("Run notes", r.log + notes)]
    return [{"title": t, "items": i or ["none"]} for t, i in parts]


def seed(date):
    if load_yaml("threads.yaml", "threads"):
        return
    r = Run(date)
    out = r.step("seed", lambda: r.agent("seeder", pr.SEEDER(), pr.SEED_TASK, sc.SEED, web=True))
    save_yaml("threads.yaml", "threads", [{**t, "status": "active", "opened": min([e["date"] for e in t["timeline"]] or [date]),
                                          "last_moved": date, "episodes": []} for t in out["threads"]])


def scout(r, items, threads=()):
    """Optional: one web-searching agent looks for what the feeds missed (show.scout), before the editor picks.
    Its finds join the items as source "scout: <outlet>". A failure only costs the extra items."""
    sc_conf = CFG["show"].get("scout") or {}
    if not sc_conf.get("focus"):
        return []
    if "scout" not in CFG["agents"]["roles"]:
        r.log.append("Scout skipped: show.scout is set but agents.roles has no `scout` role.")
        return []
    days, cap = int(sc_conf.get("days", 2)), int(sc_conf.get("max_items", 12))
    task = pr.SCOUT_TASK.replace("{days}", str(days)).replace("{max}", str(cap))
    try:
        found = r.step("scout", lambda: r.agent("scout", pr.SCOUT(), task, sc.SCOUT, web=True, focus=sc_conf["focus"],
                                                 threads=[{"title": t["title"], "last_moved": str(t.get("last_moved", ""))}
                                                          for t in threads if t.get("status") == "active"],
                                                 known=[i["title"] for i in items]))["items"]
    except agents.AgentError as e:
        r.log.append(f"Scout failed: {e}")
        return []
    seen, oldest, out = {i["url"] for i in items}, (Date.fromisoformat(r.date) - timedelta(days=days + 1)).isoformat(), []
    for f in found[:cap]:
        if not f["url"].startswith(("http://", "https://")) or f["url"] in seen or (f["published"][:10] or "9999") < oldest:
            continue
        seen.add(f["url"])
        out.append({"id": f"i{len(items) + len(out) + 1}", "title": f["title"], "url": f["url"], "source": f"scout: {f['source_name']}",
                    "category": f["category"], "published": f["published"][:10], "summary": f["summary"], "tags": ["scout"]})
    r.log.append(f"Scout added {len(out)} items the feeds missed.")
    return out


def make_cover(r, script, out):
    """Cover art if the show has a cover block. A prompt with {scene} gets one from the `art` role first.
    Never stops the run: a failure is a run note."""
    c = cover.conf()
    if not c:
        return
    if out.exists():
        r.log.append("Cover kept: one already exists for this date.")
        return
    try:
        scene = ""
        if "{scene}" in c["prompt"]:
            if "art" not in CFG["agents"]["roles"]:
                r.log.append("Cover skipped: the cover prompt asks for {scene} but agents.roles has no `art` role.")
                return
            stories = [s["title"] for s in script["sections"] if s["kind"] in ("deep", "medium")]
            scene = r.step("cover-scene", lambda: r.agent("art", pr.ART(), pr.ART_TASK, sc.ART, title=script["title"],
                                                          takeaway=script.get("takeaway", ""), stories=stories))["scene"]
        seed = cover.make(script["title"], out, scene=scene)
        say(f"cover: seed {seed}")
    except Exception as e:
        r.log.append(f"Cover skipped: {type(e).__name__}: {str(e)[:120]}")


def run(date):
    r = Run(date)
    if not (r.work / "fetched").exists():
        items, _ = fetch.run(date)
        say(f"fetch: {len(items)} new items")
        (r.work / "fetched").touch()
    items, health = fetch.load(date), read_json(P["fetcher"] / "health.json")["feeds"]
    threads, past = load_yaml("threads.yaml", "threads"), archive_summaries(date)
    items += scout(r, items, threads)
    inbox = {p.name: p.read_text() for p in sorted(P["inbox"].glob("*.md"))}
    if not items and not inbox:
        raise SystemExit("no items today: every feed failed or nothing is new")

    rundown = r.step("rundown", lambda: r.agent("editor", pr.EDITOR(), pr.EDITOR_TASK, sc.RUNDOWN, items=items, inbox=inbox,
                                                threads=threads, archive=past[-7:]))
    # `threads` may have been updated by an earlier attempt at this same episode; the prompts tolerate that.
    found = research(r, rundown, threads, past)
    if found:
        raw = r.step("ledger-raw", lambda: r.agent("reconciler", pr.RECONCILER(), pr.RECONCILE_TASK, sc.LEDGER, web=True,
                                                   rundown=rundown["stories"], **{f"research_{h}": f for h, f in found.items()}))
    else:
        raw = fetcher_ledger(rundown, items)
    known = {i["url"] for i in items} | {f["source_url"] for d in found.values() for s in d["stories"] for f in s["facts"]}
    ledger, notes = checks.clean_ledger(raw, known)
    write_json(r.work / "ledger.json", ledger)

    script, check, ledger = write_and_check(r, rundown, ledger, threads, past, not found)
    failed = script is None
    if failed:
        script = {"title": "No show today", "callbacks": [], "gags": [], "takeaway": "", "sections": [
            {"kind": "outro", "title": "Apology", "story_ids": [], "lines": [{"speaker": cast.NARRATOR, "text": APOLOGY, "claims": []}]}]}
    write_json(r.work / "script.json", script)
    write_text(r.work / "script.md", checks.to_markdown(script, date))
    lines = [l for s in script["sections"] for l in s["lines"]]
    voice_lines = [{**l, "section_start": idx == 0 and s_idx > 0, "section_kind": s["kind"]}
                   for s_idx, s in enumerate(script["sections"])
                   for idx, l in enumerate(s["lines"])]

    ep_dir, mp3, seconds = P["archive"] / date, None, None
    ep_dir.mkdir(parents=True, exist_ok=True)
    say(f"voice: {len(lines)} lines, {checks.words(script)} words")
    try:
        starts, seconds = voice.make(voice_lines, r.work, ep_dir / "episode.mp3", r.log)
        for l, t in zip(lines, starts):
            l["t"] = t
        mp3 = "episode.mp3"
    except Exception as e:
        traceback.print_exc()
        r.log.append(f"Voice failed: {type(e).__name__}. Published as text only.")
    make_cover(r, script, ep_dir / "cover.jpg")

    if failed:
        summary = ["The script failed its fact-check twice and was not published.", "The notes list what was researched."]
    else:
        try:
            summary = update_memory(r, script, ledger)["summary"]
        except agents.AgentError as e:
            r.log.append(f"Memory update failed: {e}")
            summary = [script["takeaway"]]
    rep = report(r, rundown, ledger, check, health, notes, script)
    write_text(r.work / "report.md", "".join(f"## {s['title']}\n\n" + "".join(f"- {i}\n" for i in s["items"]) + "\n" for s in rep))
    episode = {"date": date, "title": script["title"], "summary": summary, "mp3": mp3, "seconds": seconds,
               "fetcher_only": not found, "failed": failed, "rundown": rundown["stories"], "sections": script["sections"],
               "ledger": ledger, "report": rep}
    write_json(ep_dir / "episode.json", episode)
    for n in ("script.md", "report.md"):
        shutil.copy(r.work / n, ep_dir / n)
    site.build()
    done = P["inbox"] / "done"
    for name in inbox:
        done.mkdir(exist_ok=True)
        shutil.move(P["inbox"] / name, done / f"{date}-{name}")
    say(f"published {date}: {script['title']} ({(seconds or 0) / 60:.1f} min)")
    commit_memory(date)


MEMORY_FILES = ["threads.yaml", "gags.yaml"]


def commit_memory(date):
    """Commit and push the show's memory (if `show.memory_git` is on). Only these two files, only on branch main;
    a failure here never fails the episode."""
    if not SHOW.get("memory_git"):
        return

    def git(*a):
        return subprocess.run(["git", *a], cwd=common.ROOT, capture_output=True, text=True, timeout=120)
    if git("rev-parse", "--git-dir").returncode:
        return
    branch = git("branch", "--show-current").stdout.strip()
    if branch != "main":
        msg = f"checked out on '{branch or 'detached HEAD'}', not main: memory left uncommitted"
        say(f"memory: {msg}")
        notify(f"{common.SHOW_NAME}: memory not pushed", msg)
        return
    if not git("status", "--porcelain", "--", *MEMORY_FILES).stdout.strip():
        say("memory: nothing to commit")
        return
    steps = [("add", "--", *MEMORY_FILES), ("commit", "-m", f"Memory after {date}", "--", *MEMORY_FILES), ("push", "--quiet")]
    for a in steps:
        out = git(*a)
        if out.returncode:
            msg = f"git {a[0]} failed: {(out.stderr or out.stdout).strip()[:200]}"
            say(f"memory: {msg}")
            notify(f"{common.SHOW_NAME}: memory not pushed", msg)
            return
    say(f"memory: committed and pushed ({date})")


def main(args):
    args = args or ["run"]
    date = next((a for a in args if a[:2] == "20"), Date.today().isoformat())
    port = int(args[1]) if args[0] == "serve" and len(args) > 1 else None
    try:
        {"run": lambda: (seed(date), run(date)), "seed": lambda: seed(date), "fetch": lambda: fetch.run(date),
         "site": site.build, "serve": lambda: site.serve(port)}[args[0]]()
    except Exception as e:
        notify(f"{common.SHOW_NAME} failed", str(e)[:200])
        raise
