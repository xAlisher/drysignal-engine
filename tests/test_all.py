import json, re, threading, time, http.server, urllib.request
import pytest
from drysignal import agents, checks, common, cover, fetch, pipeline, prompts, site, tts_worker, voice

L = {"claims": [
    {"id": "c1", "story_id": "s1", "claim": "x", "source_url": "https://a.example/1", "source_name": "A", "found_by": "tape", "confidence": "solid", "short_quote": "the lattice is galactic in cost"},
    {"id": "c2", "story_id": "s1", "claim": "y", "source_url": "https://a.example/2", "source_name": "B", "found_by": "spring", "confidence": "vendor"}],
    "disagreements": [], "settled": [], "dropped": []}


def script(*lines, kind="cold-open"):
    return {"title": "T", "callbacks": [], "gags": ["g"], "takeaway": "t", "sections": [{"kind": kind, "title": "Open", "story_ids": [],
            "lines": [{"speaker": "deadpan", "text": checks.STATION_ID, "claims": []}] + [{"speaker": a, "text": b, "claims": c} for a, b, c in lines]}]}


def test_every_prompt_finds_its_spec_sections():
    for p in (prompts.EDITOR, prompts.RECONCILER, prompts.WRITER, prompts.CHECKER, prompts.MEMORY, prompts.SEEDER):
        assert "Facts first" in p()
    assert "Step E" not in prompts.WRITER() and "Deadpan" in prompts.WRITER()
    assert "You are Spring's researcher. Your lane is the periphery" in prompts.RESEARCHER("spring")
    assert "Gemini Neon" in prompts.STUDIO_HOST("spring") and "Claude" in prompts.STUDIO_HOST("tape")


def test_lint_accepts_clean_and_catches_each_rule():
    assert checks.lint(script(("tape", 'They call it "the lattice is galactic in cost".', ["c1"])), L, 0, True) == []
    def bad(*l, **k): return " ".join(checks.lint(script(*l), L, k.get("floor", 0), True))
    assert "not in the ledger" in bad(("tape", "x", ["c9"]))
    assert "not a ledger quote" in bad(("tape", 'He said "this was never said at all".', []))
    assert "15 words" in bad(("tape", '"' + "a " * 16 + '"', []))
    assert "URL or markup" in bad(("tape", "see https://x.example", []))
    assert "too short" in bad(("tape", "x", []), floor=50)
    assert "cliché" in bad(("spring", "That's a great point, let's unpack it.", []))
    assert "monologue too long" in bad(("tape", "word " * 170, []))
    assert "station ID" in " ".join(checks.lint({**script(), "sections": [{"kind": "outro", "title": "o", "lines": [{"speaker": "tape", "text": "x", "claims": []}]}]}, L, 0, True))


def test_fixes_replace_and_cut_lines():
    f = {"claim": "z", "source_url": "https://b.example", "source_name": "Z", "confidence": "solid"}
    s, led = checks.apply_fixes(script(("tape", "wrong", ["c1"]), ("spring", "cut me", [])), [{"line": 2, "replacement_line": "right", "wrong_claims": ["c1"], "new_facts": [f, {**f, "source_url": "nope"}]}, {"line": 3, "replacement_line": "", "new_facts": [f]}], L)
    assert s["sections"][0]["lines"][1]["claims"] == ["f3"] and [c["id"] for c in led["claims"]] == ["c2", "f3"]
    assert [l["text"] for l in s["sections"][0]["lines"]] == [checks.STATION_ID, "right"]


def test_ledger_cleaning():
    claims = [L["claims"][0], {**L["claims"][0], "id": "c3"}, {**L["claims"][1], "source_url": "javascript:x"}]
    out, notes = checks.clean_ledger({**L, "claims": [dict(c) for c in claims]}, set())
    assert [c["id"] for c in out["claims"]] == ["c1", "c3"] and "short_quote" not in out["claims"][1] and len(notes) == 4


def test_feed_parsing_dedupes_caps_and_skips_old(monkeypatch):
    monkeypatch.setitem(common.CFG["fetch"], "max_per_feed", 2)
    now = time.time()
    def item(n, age): return f"<item><title>t{n}</title><link>https://x.example/{n}</link><pubDate>{time.strftime('%a, %d %b %Y %H:%M:%S GMT', time.gmtime(now - age))}</pubDate></item>"
    raw = ("<rss version='2.0'><channel>" + item(1, 60) + item(2, 60) + item(3, 60) + item(4, 9e5) + "</channel></rss>").encode()
    seen = {}
    items, skipped = fetch.parse_feed("F", "ai", raw, now, seen)
    assert ([i["title"] for i in items], skipped) == (["t1", "t2"], 1)
    assert fetch.parse_feed("F", "ai", raw, now, seen) == ([], 0)


SHOW_DIR = common.ROOT


@pytest.fixture
def home(tmp_path, monkeypatch):
    for k in ("fetcher", "archive", "inbox", "work", "site"):
        (tmp_path / k).mkdir()
        monkeypatch.setitem(common.P, k, tmp_path / k)
    monkeypatch.setattr(common, "ROOT", tmp_path)
    (tmp_path / "threads.yaml").write_text("threads:\n- {id: old, title: Old, summary: s, status: active, opened: 2026-01-01, last_moved: 2026-01-01, timeline: [], open_questions: [], episodes: []}\n")
    (tmp_path / "gags.yaml").write_text("gags: []\n")
    (tmp_path / "SHOW.md").write_text((SHOW_DIR / "SHOW.md").read_text())
    day = "2026-12-01"
    (tmp_path / "work" / day).mkdir()
    (tmp_path / "work" / day / "fetched").touch()
    (tmp_path / "fetcher" / f"{day}.jsonl").write_text(json.dumps({"title": "<b>N</b>", "url": "https://a.example/1", "source": "A", "category": "ai", "published": None, "summary": "s", "tags": []}) + "\n")
    common.write_json(tmp_path / "fetcher/health.json", {"feeds": {"Dead": {"ok": False, "error": "gone"}}})
    return tmp_path


def fake_agents(monkeypatch, bad_checks=0, research_ok=True, voice_ok=True, studio_fail=None):
    class CallLog(list):
        pass
    calls, prompts_seen = CallLog(), []
    story = {"id": "s1", "kind": "deep", "title": "<b>N</b>", "angle": "", "why": "w", "item_ids": ["i1"], "urls": [], "beat": "ai", "involves_ai_lab": False}
    def studio_turn(speaker, tag):
        return {"cold_open_pitch": [{"speaker": speaker, "text": f"{tag} hook", "claims": []}],
                "stories": [{"story_id": "s1", "lines": [{"speaker": speaker, "text": f"{tag} line", "claims": ["c1"]}], "verdict": f"Verdict. {tag}."}],
                "threads_lines": [], "quick_hits": []}
    def call(role, system, prompt, schema, web, log):
        calls.append(role)
        prompts_seen.append((role, prompt))
        if role in ("tape", "spring"):
            if not research_ok: raise pipeline.agents.AgentError(role)
            return {"stories": [{"facts": [{"source_url": "https://a.example/1"}]}]}
        if role in ("tape_studio", "spring_studio", "plate_studio"):
            if studio_fail == role: raise pipeline.agents.AgentError(role)
            speaker = role.split("_")[0]
            return studio_turn(speaker, f"{role}-{calls.count(role)}")
        n = calls.count("factcheck")
        return {"editor": {"stories": [story], "skipped": [], "thin_day": True}, "reconciler": L, "writer": script(("tape", "word " * 2300, ["c1"]), ("spring", "Spring line.", []), ("plate", "Plate line.", [])),
                "factcheck": {"factual_sentences": 2, "notes": "", "problems": [{"line": 2, "sentence": "w", "problem": "p", "severity": "wrong", "wrong_claims": [], "new_facts": [], "replacement_line": "fixed"}] if n <= bad_checks else []},
                "spring_voice": {"lines": []}, "plate_voice": {"lines": [{"line": 4, "text": "Plate, own words.", "claims": []}]},
                "memory": {"summary": list("abcde"), "updates": [], "new_threads": [{"id": "new", "title": "New", "summary": "s", "open_questions": ["q"],
                           "timeline": [{"date": "2026-12-01", "event": "e", "source_url": "https://a.example/1"}, {"date": "2026-12-01", "event": "made up", "source_url": "https://nope.example"}]}], "obituaries_aired": []}}[role]
    def make(lines, work, mp3, log=None):
        if not voice_ok: raise RuntimeError("no voice")
        mp3.write_bytes(b"0123456789"); return [float(i) for i in range(len(lines))], 61.0
    monkeypatch.setattr(pipeline.agents, "call", call)
    monkeypatch.setattr(pipeline.voice, "make", make)
    calls.prompts = prompts_seen  # attach for inspection when needed
    return calls


def test_full_run_publishes_and_rerun_changes_nothing(home, monkeypatch):
    calls = fake_agents(monkeypatch)
    pipeline.run("2026-12-01")
    html = (home / "site/episodes/2026-12-01/index.html").read_text()
    assert "&lt;b&gt;N" in html and "<b>N" not in html and "Dead: gone" in html and "https://a.example/1" in html
    threads = {t["id"]: t for t in common.load_yaml("threads.yaml", "threads")}
    assert threads["old"]["status"] == "dormant" and [e["event"] for e in threads["new"]["timeline"]] == ["e"]
    before, n = (home / "threads.yaml").read_text(), len(calls)
    pipeline.run("2026-12-01")
    assert (home / "threads.yaml").read_text() == before and len(calls) == n
    assert len(common.load_yaml("gags.yaml", "gags")) == 1
    assert "spring_voice" in calls and "plate_voice" in calls and "plate_studio" in calls
    assert "Plate, own words." in html and "Plate line." not in html and "said 1 of its 1 lines in its own words" in html


def test_one_bad_factcheck_rewrites_two_block_the_script(home, monkeypatch):
    calls = fake_agents(monkeypatch, bad_checks=2)
    pipeline.run("2026-12-01")
    e = common.read_json(home / "archive/2026-12-01/episode.json")
    assert e["failed"] and calls.count("factcheck") == 2 and "memory" not in calls
    assert [l["text"] for s in e["sections"] for l in s["lines"]] == [pipeline.APOLOGY]
    assert "word word" not in (home / "site/episodes/2026-12-01/index.html").read_text()


def test_site_has_chapters_resume_and_offline(home, monkeypatch):
    fake_agents(monkeypatch)
    pipeline.run("2026-12-01")
    d = home / "site/episodes/2026-12-01"
    html = (d / "index.html").read_text()
    assert "<function" not in html and 'data-ep="2026-12-01"' in html
    assert re.search(r'<h3 data-t="[\d.]+"><button class="t"', html) and re.search(r'class="line [a-z]+" data-t=[\d.]+><button class="t"', html)
    ch = json.loads((d / "chapters.json").read_text())["chapters"]
    assert ch and ch[0]["startTime"] == 0 and [c["startTime"] for c in ch] == sorted(c["startTime"] for c in ch)
    assert 'chapters.json" type="application/json+chapters"' in (home / "site/feed.xml").read_text()
    js, sw = (home / "site/player.js").read_text(), (home / "site/sw.js").read_text()
    assert "KEEP" not in js and "localStorage" in js and "serviceWorker" in js and "ds-pages" in sw and "createObjectURL" in js


def test_story_times_point_at_each_story():
    line = lambda t, *c: {"t": t, "claims": list(c), "speaker": "tape", "text": "x"}
    e = {"mp3": True, "ledger": {"claims": [{"id": "c1", "story_id": "s1"}, {"id": "c2", "story_id": "s2"}, {"id": "c3", "story_id": "s3"}]},
         "sections": [{"kind": "cold-open", "story_ids": ["s1"], "lines": [line(0, "c1")]},
                      {"kind": "rundown", "story_ids": ["s1", "s2", "s3"], "lines": [line(10, "c2")]},
                      {"kind": "deep", "story_ids": ["s1"], "lines": [line(20), line(25, "c1")]},
                      {"kind": "quick", "story_ids": ["s2", "s3"], "lines": [line(40), line(45, "c2"), line(50, "c3")]}]}
    assert site.story_times(e) == {"s1": 20, "s2": 45, "s3": 50}
    assert [t for _, t in site.chapters({"sections": [dict(s, title="x") for s in e["sections"]]})] == [0, 10, 20, 40]


def test_research_and_voice_failures_still_publish(home, monkeypatch):
    fake_agents(monkeypatch, research_ok=False, voice_ok=False)
    pipeline.run("2026-12-01")
    html = (home / "site/episodes/2026-12-01/index.html").read_text()
    assert "fetcher-only" in html and "text only" in html and "<audio" not in html


def test_server_ranges_feed_host_and_traversal(home, monkeypatch):
    fake_agents(monkeypatch)
    pipeline.run("2026-12-01")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), site.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    def get(path, **h): return urllib.request.urlopen(urllib.request.Request(base + path, headers=h), timeout=5)
    mp3 = "/episodes/2026-12-01/episode.mp3"
    assert get(mp3).read() == b"0123456789"
    r = get(mp3, Range="bytes=2-4"); assert (r.status, r.read(), r.headers["Content-Range"]) == (206, b"234", "bytes 2-4/10")
    assert get(mp3, Range="bytes=-3").read() == b"789" and get(mp3, Range="bytes=7-").read() == b"789"
    assert f'{base}{mp3}' in get("/feed.xml").read().decode()
    assert f'https://dry.example{mp3}' in get("/feed.xml", Host="dry.example", **{"X-Forwarded-Proto": "https"}).read().decode()
    for path in ("/../threads.yaml", "/%2e%2e/threads.yaml", "/episodes/", mp3 + "x"):
        with pytest.raises(urllib.error.HTTPError): get(path)
    srv.shutdown()


def test_commit_memory_commits_only_memory_files(tmp_path, monkeypatch):
    import subprocess
    from drysignal import common, pipeline
    remote, repo = tmp_path / "remote.git", tmp_path / "repo"
    git = lambda *a, cwd=repo: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    subprocess.run(["git", "clone", "-q", str(remote), str(repo)], check=True, capture_output=True)
    git("config", "user.email", "t@t"), git("config", "user.name", "t")
    for f in ("threads.yaml", "gags.yaml", "config.yaml"):
        (repo / f).write_text("a\n")
    git("add", "."), git("commit", "-qm", "init"), git("push", "-q", "origin", "HEAD:main")
    git("branch", "-u", "origin/main")
    monkeypatch.setattr(common, "ROOT", repo)
    (repo / "threads.yaml").write_text("b\n")
    (repo / "config.yaml").write_text("local edit\n")
    git("add", "config.yaml")  # something else staged must stay out of the commit
    pipeline.commit_memory("2026-12-21")
    assert git("show", "--name-only", "--format=%s", "main", cwd=remote).split() == ["Memory", "after", "2026-12-21", "threads.yaml"]
    assert git("diff", "--cached", "--name-only") == "config.yaml\n"
    pipeline.commit_memory("2026-12-21")  # nothing new: no extra commit
    assert git("rev-list", "--count", "main", cwd=remote) == "2\n"
    git("switch", "-qc", "experiment")  # off main: leave memory alone
    (repo / "gags.yaml").write_text("c\n")
    pipeline.commit_memory("2026-12-22")
    assert git("rev-list", "--count", "HEAD") == "2\n"


def test_agy_provider_isolation_and_stream_json_parsing(tmp_path, monkeypatch):
    seen = {}
    def fake_run(cmd, input, text, capture_output, cwd, timeout, env):
        seen["cmd"], seen["input"], seen["cwd"] = cmd, input, cwd
        agent_md = (common.Path(cwd) / ".agents/agents/drysignal.md").read_text()
        seen["agent_md"] = agent_md
        class R:
            returncode = 0
            stderr = ""
            stdout = "\n".join([
                json.dumps({"event": "init", "conversation_id": "c1", "init": {"cwd": cwd}}),
                json.dumps({"event": "result", "result": {
                    "status": "SUCCESS", "structured_output": {"answer": 42},
                    "num_turns": 2, "usage": {"total_tokens": 1200},
                }}),
            ])
        return R()

    monkeypatch.setattr(agents.subprocess, "run", fake_run)
    monkeypatch.setattr(agents.time, "sleep", lambda _: None)
    log = tmp_path / "agents.jsonl"
    out = agents.call("spring", "You are Spring.", "Check this.", {"type": "object"}, web=True, log=log)
    assert out == {"answer": 42}
    assert "--model" in seen["cmd"] and "gemini-4-neon-high" in seen["cmd"]
    assert "--input-format" in seen["cmd"] and "stream-json" in seen["cmd"]
    assert "excludeDefaultComponents: true" in seen["agent_md"]
    assert "search_web" in seen["agent_md"] and "You are Spring." in seen["agent_md"]
    settings = json.loads(seen["cmd"][seen["cmd"].index("--settings") + 1])
    assert settings["permissions"]["allow"] == ["mcp(drysignal_reader/read_page)"] and "read_url(*)" in settings["permissions"]["deny"]
    assert "command(*)" in settings["permissions"]["deny"]
    assert json.loads(seen["input"]) == {"event": "user", "message": {"content": "Check this."}}
    entry = json.loads(log.read_text().strip())
    assert entry["provider"] == "agy" and entry["ok"] is True and entry["tokens"] == 1200

    # Without web access, read_url(*) must be denied and only finish is exposed.
    agents.call("spring_studio", "Studio sys.", "Talk.", {"type": "object"}, web=False)
    assert "  - finish" in seen["agent_md"] and "search_web" not in seen["agent_md"]
    settings_noweb = json.loads(seen["cmd"][seen["cmd"].index("--settings") + 1])
    assert "read_url(*)" in settings_noweb["permissions"]["deny"]


def test_claude_provider(monkeypatch):
    seen = {}
    def fake_run(cmd, input, text, capture_output, cwd, timeout, env):
        seen["cmd"], seen["input"] = cmd, input
        class R:
            returncode = 0
            stderr = ""
            stdout = json.dumps({"structured_output": {"ok": True}, "is_error": False, "num_turns": 1, "total_cost_usd": 0.1})
        return R()

    monkeypatch.setattr(agents.subprocess, "run", fake_run)
    assert agents.call("tape", "You are Tape.", "Check.", {"type": "object"}, web=False) == {"ok": True}
    assert "-p" in seen["cmd"] and seen["input"] == "Check."
    assert "--tools" in seen["cmd"] and seen["cmd"][seen["cmd"].index("--tools") + 1] == ""


def test_dual_host_studio_runs_three_rounds_and_feeds_writer(home, monkeypatch):
    calls = fake_agents(monkeypatch)
    pipeline.run("2026-12-01")
    assert calls.count("tape_studio") == 2 and calls.count("spring_studio") == 2
    by_role = {}
    for role, prompt in calls.prompts:
        by_role.setdefault(role, []).append(prompt)
    # Round 2 Spring must see Tape's Round 1; Round 3 Tape must see Spring's Round 2; writer sees studio_tape.
    assert "tape_r1" in by_role["spring_studio"][1] and "tape_studio-1" in by_role["spring_studio"][1]
    assert "spring_r2" in by_role["tape_studio"][1] and "spring_studio-2" in by_role["tape_studio"][1]
    assert '<data name="studio_tape">' in by_role["writer"][0]
    assert "spring: agy/gemini-4-neon-high" in (home / "work/2026-12-01/report.md").read_text()


def test_studio_failure_degrades_gracefully_to_writer(home, monkeypatch):
    calls = fake_agents(monkeypatch, studio_fail="spring_studio")
    pipeline.run("2026-12-01")
    assert "writer" in calls
    assert "Studio round 1 failed for Spring" in (home / "work/2026-12-01/report.md").read_text()


def test_liveliness_stats_and_dynamic_voice_pacing(tmp_path):
    s = script(
        ("tape", "Wait. Say that number again?", []),
        ("spring", "Forty-two million lines of code across twelve separate repositories, all merged on a Friday afternoon before a holiday weekend.", []),
        ("deadpan", "A hi-hat, checking its calendar.", []),
        ("tape", "Verdict. Nobody tested it.", []),
    )
    st = checks.liveliness_stats(s)
    assert st["host_turns"] == 3 and st["narrator_lines"] == 2
    assert st["short_volley_pct"] == 67 and st["tape_pct"] + st["spring_pct"] == 100

    # Dynamic pacing: fast volley gap < normal handoff < section break; speed contrast preserved.
    v_lines = [
        {"speaker": "tape", "text": "Wait, how many?", "pace": "quick"},
        {"speaker": "spring", "text": "Forty-two million lines of code across twelve separate repositories and nobody checked.", "pace": "normal"},
        {"speaker": "deadpan", "text": "One rimshot."},
        {"speaker": "tape", "text": "Verdict. Ship it anyway.", "section_start": True},
    ]
    job = voice.build_job(v_lines, tmp_path)
    j = job["lines"]
    assert job["trim_silence"] is True and job["chunk_gap_ms"] == 95
    assert j[0]["speed"] > common.CFG["voice"]["cast"]["tape"]["speed"]      # quick pace nudges up
    assert j[2]["speed"] == common.CFG["voice"]["cast"]["deadpan"]["speed"]  # deadpan stays flat
    assert j[3]["speed"] < common.CFG["voice"]["cast"]["tape"]["speed"]      # verdict slows slightly
    assert j[0]["gap_ms"] < common.CFG["voice"]["gap_ms"]                    # tight cut-in after question/quick
    assert j[1]["gap_ms"] == common.CFG["voice"]["gap_before_narrator_ms"]
    assert j[2]["gap_ms"] == common.CFG["voice"]["gap_section_ms"]           # section break takes priority
    assert voice.spoken("Heise and F-Droid — really --") == "High-zuh and F droid, really..."
    assert list(tts_worker.chunks("One. Two.", limit=100)) == ["One. Two."]


def test_page_reader_refuses_local_and_odd_urls():
    from drysignal import page_reader
    for u in ["http://localhost:8321/", "http://127.0.0.1/", "http://10.0.0.5:8321/", "http://100.100.1.1:8321/",
              "http://[::1]/", "file:///etc/passwd", "ftp://example.com/", "https://u:p@example.com/"]:
        assert "error" in page_reader.read_page(u), u
    assert page_reader.resolve("https://lwn.net/Articles/1/") == "https://lwn.net/Articles/1/"  # not a redirect link: untouched
    title, text = page_reader.to_text("<html><title>T &amp; U</title><script>x()</script><p>One</p><p>Two</p></html>", "text/html")
    assert title == "T & U" and text.split()[-2:] == ["One", "Two"] and "x()" not in text
    out = page_reader.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "other", "arguments": {}}})
    assert "error" in out


def test_agy_web_role_gets_only_the_page_reader(tmp_path):
    import json as j
    from drysignal import agents
    s = agents._agy_prepare(tmp_path, "sys", web=True)
    assert s["permissions"]["allow"] == ["mcp(drysignal_reader/read_page)"] and "command(*)" in s["permissions"]["deny"]
    cfg = j.loads((tmp_path / ".agents/plugins/drysignal/mcp_config.json").read_text())
    assert cfg["mcpServers"]["reader"]["args"][-1].endswith("page_reader.py")
    s = agents._agy_prepare(tmp_path / "x", "sys", web=False)
    assert "mcp(*)" in s["permissions"]["deny"] and not (tmp_path / "x/.agents/plugins").exists()


def test_merge_spring_keeps_rules():
    script = {"sections": [{"lines": [
        {"speaker": "tape", "text": "Tape opens with a fact.", "claims": ["c1"]},
        {"speaker": "spring", "text": "Spring answers with a point.", "claims": ["c2"]},
        {"speaker": "spring", "text": "Verdict. It is fine.", "claims": []},
        {"speaker": "spring", "text": "Short line here.", "claims": []},
        {"speaker": "spring", "text": "Another line.", "claims": []}]}]}
    ledger = {"claims": [{"id": "c1", "found_by": "tape"}, {"id": "c2", "found_by": "spring"}]}
    rewrites = [{"line": 1, "text": "Not mine.", "claims": []},                              # Tape's line
                {"line": 2, "text": "Spring, in her own words.", "claims": ["c2"]},          # fine
                {"line": 3, "text": "It is fine, honestly.", "claims": []},                  # lost "Verdict."
                {"line": 4, "text": "word " * 40, "claims": []},                             # far too long
                {"line": 5, "text": "Uses Tape's fact.", "claims": ["c1"]}]                  # c1 is Tape's
    out, changed, refused = checks.merge_host(script, rewrites, ledger, "spring")
    lines = out["sections"][0]["lines"]
    assert changed == [2] and len(refused) == 4
    assert lines[1]["text"] == "Spring, in her own words." and lines[2]["text"] == "Verdict. It is fine."
    assert [l["line"] for l in checks.host_lines(out, "spring")] == [2, 3, 4, 5]
    # Plate may cite any ledger claim, Tape's included, but not one that isn't in the ledger.
    plate = {"sections": [{"lines": [{"speaker": "plate", "text": "Plate says a thing.", "claims": []},
                                      {"speaker": "plate", "text": "And another.", "claims": []}]}]}
    out, changed, refused = checks.merge_host(plate, [{"line": 1, "text": "Plate, own words.", "claims": ["c1"]},
                                                      {"line": 2, "text": "Invented.", "claims": ["c99"]}], ledger, "plate")
    assert changed == [1] and len(refused) == 1


def test_openrouter_has_no_tools_and_reads_key_in_place(tmp_path, monkeypatch):
    import io, json as j, urllib.request
    from drysignal import agents
    key = tmp_path / "k.toml"
    key.write_text('[providers.openrouter]\napi_key = "sk-test-123"\n')
    monkeypatch.setitem(common.CFG["agents"]["providers"], "openrouter", {"key_from": str(key), "key_toml": "providers.openrouter.api_key"})
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    sent = {}
    def urlopen(req, timeout):
        sent.update(body=j.loads(req.data), auth=req.headers["Authorization"])
        class R(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): pass
        return R(j.dumps({"choices": [{"message": {"content": '{"a": 1}'}}], "usage": {"cost": 0.01}, "provider": "Moonshot"}).encode())
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert agents.call("plate_studio", "sys", "hi", {"type": "object"}) == {"a": 1}
    assert sent["auth"] == "Bearer sk-test-123" and "tools" not in sent["body"]
    assert sent["body"]["response_format"]["type"] == "json_schema"
    with pytest.raises(agents.AgentError):
        agents.call("plate_studio", "sys", "hi", {"type": "object"}, web=True)


def test_example_show_renders_every_prompt_with_its_own_cast():
    """A different cast (no guest chair, other names, a different narrator) works end to end at the prompt level."""
    import os, subprocess, sys
    root = common.Path(__file__).parent.parent
    code = ("from drysignal import prompts as p, schemas as s, checks, cast;"
            "assert cast.IDS == ('ledger', 'margin') and cast.GUESTS == ();"
            "w = p.WRITER(); assert 'Ledger, Margin and Cue' in w and 'Facts first' in w;"
            "assert 'Margin (Claude) just laid down' not in p.STUDIO_R2_TASK and 'Ledger (Claude) just laid down' in p.STUDIO_R2_TASK;"
            "assert 'Two soft chimes' in p.WRITE_TASK and '20 minutes' in p.WRITE_TASK and 'tape' not in p.WRITE_TASK.lower();"
            "assert s.SCRIPT['properties']['sections']['items']['properties']['lines']['items']['properties']['speaker']['enum'] == ['ledger', 'margin', 'cue'];"
            "assert 'margin_r1' not in p.STUDIO_ASSEMBLY_NOTE and 'guest' not in p.STUDIO_ASSEMBLY_NOTE;"
            "print('ok')")
    env = {**os.environ, "DRYSIGNAL_SHOW": str(root / "examples/morning-brief"), "PYTHONPATH": str(root)}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert out.stdout.strip() == "ok", out.stderr


def test_cli_refuses_a_folder_without_config(tmp_path):
    import os, subprocess, sys
    root = common.Path(__file__).parent.parent
    out = subprocess.run([sys.executable, "-m", "drysignal", "--show", str(tmp_path), "site"], capture_output=True, text=True,
                         env={**os.environ, "PYTHONPATH": str(root)}, cwd=tmp_path)
    assert out.returncode != 0 and "not a show folder" in out.stderr


def test_example_show_runs_end_to_end(tmp_path):
    import os, shutil, subprocess, sys
    root = common.Path(__file__).parent.parent
    show = tmp_path / "show"
    shutil.copytree(root / "examples/morning-brief", show)
    env = {**os.environ, "DRYSIGNAL_SHOW": str(show), "PYTHONPATH": str(root)}
    out = subprocess.run([sys.executable, str(root / "tests/example_run.py"), str(root), str(show)], env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.stdout.strip().endswith("ok"), out.stderr[-2000:]


def test_openrouter_call_has_one_overall_deadline(monkeypatch):
    """A server that keeps the connection open past the role's limit is cut off at the limit, not left to run."""
    import urllib.request
    from drysignal import agents
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    def slow(req, timeout):
        time.sleep(3)
        raise AssertionError("should have been abandoned")
    monkeypatch.setattr(urllib.request, "urlopen", slow)
    t0 = time.time()
    ok, out, err, meta = agents._openrouter({"model": "m", "minutes": 0.01}, "sys", "hi", {"type": "object"})
    assert not ok and "timed out" in err and time.time() - t0 < 2


def test_music_plan_places_ident_stings_and_outro():
    n = lambda text, **k: {"speaker": voice.NARRATOR, "text": text, **k}
    t = lambda **k: {"speaker": "tape", "text": "x", **k}
    lines = [t(), n("Low chord."), t(section_start=True, section_kind="rundown"), t(section_start=True, section_kind="deep"), t(),
             t(section_start=True, section_kind="quick"), t(section_start=True, section_kind="outro")]
    m = {"ident": "i.wav", "sting": "s.wav", "outro": "o.wav"}
    assert voice.music_plan(lines, m, "Low chord.") == [(2, "ident"), (3, "sting"), (5, "sting"), (7, "outro")]
    assert voice.music_plan(lines, {"outro": "o.wav"}, "Low chord.") == [(7, "outro")]
    assert voice.music_plan(lines, {"ident": "i.wav"}, "") == []  # no station ID configured: no ident


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="needs ffmpeg")
def test_add_music_splices_cues_and_shifts_timestamps(tmp_path, monkeypatch):
    import subprocess
    tone = lambda path, secs, rate, ch: subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=f=220:d={secs}:r={rate}",
                                                         "-ac", str(ch), str(path)], check=True)
    wav = tmp_path / "v.wav"; tone(wav, 6, 24000, 1)
    tone(tmp_path / "ident.wav", 2, 48000, 2); tone(tmp_path / "outro.wav", 3, 48000, 2)
    monkeypatch.setattr(common, "ROOT", tmp_path)
    lines = [{"speaker": voice.NARRATOR, "text": "ID."}, {"speaker": "tape", "text": "a"}, {"speaker": "tape", "text": "b"}]
    starts, seconds = voice.add_music(wav, lines, [0.0, 2.0, 4.0], 6.0, {"ident": "ident.wav", "outro": "outro.wav", "pad_ms": 500}, "ID.")
    assert starts == [0.0, 4.5, 6.5]           # 2 s ident + 0.5 s pad before line 1
    assert abs(seconds - 11.5) < 0.05          # 6 voice + 2.5 ident + 3 outro
    assert voice._probe(wav)[1] == 44100       # mixed at 44.1 kHz so the music keeps its top end
    ch = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=channels", "-of", "csv=p=0", str(wav)], capture_output=True, text=True).stdout
    assert ch.strip() == "2"                   # stereo: the music keeps its width
    with pytest.raises(FileNotFoundError):
        voice.add_music(wav, lines, [0.0, 2.0, 4.0], 6.0, {"outro": "nope.wav"})


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="needs ffmpeg")
def test_pan_seats_voices_without_clipping(tmp_path):
    import subprocess, wave, sys as _sys
    from pathlib import Path
    py = next((c for c in (_sys.executable, "/usr/bin/python3") if __import__("os").path.exists(c)
               and not subprocess.run([c, "-c", "import numpy"], capture_output=True).returncode), None)
    if not py:
        pytest.skip("needs a Python with numpy for the worker")
    src = tmp_path / "v.wav"
    with wave.open(str(src), "wb") as w:                     # 2 s of full-scale square wave, the worst case for clipping
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(1000)
        w.writeframes(b"".join((32767 if (i // 5) % 2 else -32768).to_bytes(2, "little", signed=True) for i in range(2000)))
    job = tmp_path / "pan.json"
    job.write_text(json.dumps({"wav": str(src), "out": str(tmp_path / "s.wav"), "segments": [[0, -1], [1.0, 0.25]]}))
    subprocess.run([py, str(Path(tts_worker.__file__)), "pan", str(job)], check=True)
    with wave.open(str(tmp_path / "s.wav")) as r:
        assert r.getnchannels() == 2 and r.getnframes() == 2000
        import array
        a = array.array("h", r.readframes(2000))
    left, right = a[0::2], a[1::2]
    assert max(map(abs, right[:1000])) == 0 and max(map(abs, left[:1000])) >= 32766   # hard left for the first second
    l2, r2 = max(map(abs, left[1000:])), max(map(abs, right[1000:]))
    assert 0.5 < l2 / 32768 < 0.6 and 0.8 < r2 / 32768 < 0.85                         # slightly right, constant power
    assert voice.pans([{"speaker": "tape"}], {"cast": {"tape": {"pan": -0.2}}}) == [[0, -0.2]]
    assert voice.pans([{"speaker": "tape"}], {"cast": {"tape": {}}}) == []


def test_cover_art_shows_on_page_feed_and_lock_screen(home, monkeypatch):
    fake_agents(monkeypatch)
    pipeline.run("2026-12-01")
    (home / "archive/2026-12-01/cover.jpg").write_bytes(b"\xff\xd8jpeg")
    site.build()
    d = home / "site/episodes/2026-12-01"
    html, feed = (d / "index.html").read_text(), (home / "site/feed.xml").read_text()
    assert (d / "cover.jpg").read_bytes() == b"\xff\xd8jpeg"
    assert '<img class="art" src="cover.jpg?v=6"' in html and 'data-art="cover.jpg?v=6"' in html
    assert 'episodes/2026-12-01/cover.jpg"/>' in feed and "<itunes:image" in feed
    assert "artwork:" in (home / "site/player.js").read_text()
    newer = home / "archive/2026-12-02"; newer.mkdir()  # a newer episode moves this one into "Earlier", with a thumbnail
    (newer / "episode.json").write_text((home / "archive/2026-12-01/episode.json").read_text().replace('"date": "2026-12-01"', '"date": "2026-12-02"'))
    (newer / "episode.mp3").write_bytes(b"0")
    site.build()
    assert '<img class="thumb" src="episodes/2026-12-01/cover.jpg?v=6"' in (home / "site/index.html").read_text()


def test_scout_adds_only_fresh_real_new_items(home, monkeypatch):
    monkeypatch.setitem(common.CFG["show"], "scout", {"focus": ["crypto tax reporting"], "days": 2, "max_items": 5})
    monkeypatch.setitem(common.CFG["agents"]["roles"], "scout", {"provider": "claude", "model": "sonnet", "minutes": 5})
    seen = {}
    def call(role, system, task, schema, web, log):
        seen.update(role=role, web=web, task=task)
        mk = lambda u, d: {"title": "T " + u, "url": u, "source_name": "OECD", "published": d, "summary": "s", "category": "crypto"}
        return {"items": [mk("https://oecd.example/carf", "2026-12-01"), mk("https://feed.example/1", "2026-12-01"),
                          mk("https://old.example/x", "2026-11-20"), mk("javascript:alert(1)", "2026-12-01")]}
    monkeypatch.setattr(pipeline.agents, "call", call)
    r = pipeline.Run("2026-12-01")
    out = pipeline.scout(r, [{"id": "i1", "title": "Feed item", "url": "https://feed.example/1"}],
                         [{"title": "Crypto tax reporting", "status": "active", "last_moved": "2026-11-30"}, {"title": "Old", "status": "closed"}])
    assert [i["url"] for i in out] == ["https://oecd.example/carf"]            # dup, stale and non-http dropped
    assert out[0]["id"] == "i2" and out[0]["source"] == "scout: OECD" and seen["role"] == "scout" and seen["web"]
    assert "last 2 days" in seen["task"] and "Feed item" in seen["task"]        # it is told what the feeds already have
    assert "Crypto tax reporting" in seen["task"] and '"Old"' not in seen["task"]  # and follows active threads only
    assert "Scout added 1 items" in r.log[-1]
    monkeypatch.delitem(common.CFG["agents"]["roles"], "scout")
    r2 = pipeline.Run("2026-12-02")
    assert pipeline.scout(r2, []) == [] and "no `scout` role" in r2.log[-1]


def test_cover_fills_workflow_and_writes_jpg(home, tmp_path, monkeypatch):
    png = tmp_path / "out.png"
    import subprocess
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=gray:s=96x96", "-frames:v", "1", str(png)], check=True)
    got = {}

    class Comfy(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def send(self, body, ctype="application/json"):
            self.send_response(200); self.send_header("Content-Type", ctype); self.end_headers(); self.wfile.write(body)
        def do_POST(self):
            got["graph"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["prompt"]
            self.send(b'{"prompt_id": "p1"}')
        def do_GET(self):
            if self.path.startswith("/history/p1"):
                self.send(json.dumps({"p1": {"status": {"status_str": "success"}, "outputs": {"9": {"images": [
                    {"filename": "a.png", "subfolder": "", "type": "output"}]}}}}).encode())
            elif self.path.startswith("/view?"):
                self.send(png.read_bytes(), "image/png")

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Comfy)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    (tmp_path / "wf.json").write_text(json.dumps({"6": {"inputs": {"prompt": "$PROMPT", "neg": "x"}},
                                                  "8": {"inputs": {"seed": "$SEED", "steps": 8}}}))
    monkeypatch.setattr(cover, "ROOT", tmp_path)
    conf = {"url": f"http://127.0.0.1:{srv.server_address[1]}", "workflow": "wf.json", "seed": 7, "size": 64,
            "prompt": "Cover. The scene: {scene} Title: {title}."}
    monkeypatch.setitem(common.CFG, "cover", conf)
    monkeypatch.setitem(common.CFG["agents"]["roles"], "art", {"provider": "claude", "model": "sonnet", "minutes": 5})
    asked = {}
    def call(role, system, task, schema, web, log):
        asked.update(role=role, web=web, task=task)
        return {"scene": "A key on a wallet."}
    monkeypatch.setattr(pipeline.agents, "call", call)
    scr = {"title": "The Pickpocket", "takeaway": "t", "sections": [
        {"kind": "deep", "title": "Wallet hijacked", "lines": []}, {"kind": "quick", "title": "Skip me", "lines": []}]}
    out = tmp_path / "ep" / "cover.jpg"
    r = pipeline.Run("2026-12-01")
    pipeline.make_cover(r, scr, out)
    srv.shutdown()
    assert r.log == [] and asked["role"] == "art" and not asked["web"]
    assert "Wallet hijacked" in asked["task"] and "Skip me" not in asked["task"]       # only the main stories
    assert got["graph"]["6"]["inputs"]["prompt"] == "Cover. The scene: A key on a wallet. Title: The Pickpocket."
    assert got["graph"]["8"]["inputs"] == {"seed": 7, "steps": 8} and got["graph"]["6"]["inputs"]["neg"] == "x"
    assert out.read_bytes()[:3] == b"\xff\xd8\xff"                                    # a JPEG
    r2 = pipeline.Run("2026-12-02")
    pipeline.make_cover(r2, scr, out)
    assert "Cover kept" in r2.log[-1]                                                  # never overwrites a cover


def test_cover_failures_are_run_notes(home, tmp_path, monkeypatch):
    (tmp_path / "wf.json").write_text('{"6": {"inputs": {"prompt": "$PROMPT"}}}')
    monkeypatch.setattr(cover, "ROOT", tmp_path)
    monkeypatch.setitem(common.CFG, "cover", {"url": "http://127.0.0.1:9", "workflow": "wf.json", "prompt": "{title}"})
    scr = {"title": "T", "sections": []}
    r = pipeline.Run("2026-12-01")
    pipeline.make_cover(r, scr, tmp_path / "c.jpg")
    assert r.log and r.log[-1].startswith("Cover skipped: URLError") and not (tmp_path / "c.jpg").exists()
    monkeypatch.setitem(common.CFG["cover"], "prompt", "{scene}")
    monkeypatch.delitem(common.CFG["agents"]["roles"], "art", raising=False)
    r2 = pipeline.Run("2026-12-02")
    pipeline.make_cover(r2, scr, tmp_path / "c.jpg")
    assert "no `art` role" in r2.log[-1]
    monkeypatch.delitem(common.CFG, "cover")
    r3 = pipeline.Run("2026-12-03")
    pipeline.make_cover(r3, scr, tmp_path / "c.jpg")
    assert r3.log == []                                                                # covers off: silent
