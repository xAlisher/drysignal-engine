"""Run the example show (two hosts, no guest chair, narrator Cue) end to end with fake agents. Used by test_all."""
import json, shutil, sys
from pathlib import Path

src, dst = Path(sys.argv[1]), Path(sys.argv[2])
from drysignal import common, pipeline  # DRYSIGNAL_SHOW points at dst, already a copy of the example

day = "2026-12-01"
(dst / "work" / day).mkdir(parents=True)
(dst / "work" / day / "fetched").touch()
(dst / "fetcher/out").mkdir(parents=True)
(dst / "fetcher/out" / f"{day}.jsonl").write_text(json.dumps({"title": "N", "url": "https://a.example/1", "source": "A", "category": "tech",
                                                          "published": None, "summary": "s", "tags": []}) + "\n")
common.write_json(dst / "fetcher/out/health.json", {"feeds": {}})
L = {"claims": [{"id": "c1", "story_id": "s1", "claim": "x", "source_url": "https://a.example/1", "source_name": "A",
                 "found_by": "ledger", "confidence": "solid"}], "disagreements": [], "settled": [], "dropped": []}
calls = []


def call(role, system, prompt, schema, web, log):
    calls.append(role)
    if role in ("ledger", "margin"):
        return {"stories": [{"facts": [{"source_url": "https://a.example/1"}]}]}
    if role.endswith("_studio"):
        h = role.split("_")[0]
        return {"cold_open_pitch": [], "stories": [{"story_id": "s1", "lines": [{"speaker": h, "text": f"{h} says", "claims": []}]}],
                "threads_lines": [], "quick_hits": []}
    lines = [{"speaker": "cue", "text": "Two soft chimes. A kettle clicks off.", "claims": []},
             {"speaker": "ledger", "text": "word " * 1600, "claims": ["c1"]}, {"speaker": "margin", "text": "Verdict. Fine.", "claims": []}]
    return {"editor": {"stories": [{"id": "s1", "kind": "deep", "title": "N", "angle": "", "why": "w", "item_ids": [], "urls": [],
                                    "beat": "tech", "involves_ai_lab": False}], "skipped": [], "thin_day": False},
            "seeder": {"threads": [{"id": "t", "title": "T", "summary": "s", "timeline": [], "open_questions": []}]},
            "reconciler": L,
            "writer": {"title": "Example", "callbacks": [], "gags": [], "takeaway": "t",
                       "sections": [{"kind": "deep", "title": "Open", "story_ids": ["s1"], "lines": lines}]},
            "factcheck": {"factual_sentences": 1, "notes": "", "problems": []},
            "memory": {"summary": list("abcde"), "updates": [], "new_threads": [], "obituaries_aired": []}}[role]


def make(lines, work, mp3, log=None):
    mp3.write_bytes(b"0")
    return [0.0] * len(lines), 60.0


pipeline.agents.call, pipeline.voice.make = call, make
pipeline.seed(day)
pipeline.run(day)
html = (dst / "site/episodes" / day / "index.html").read_text()
assert "Ledger" in html and "Margin" in html and "[Two soft chimes" in html, "transcript"
assert ".ledger .who" in (dst / "site/style.css").read_text()
assert calls.count("ledger_studio") == 2 and calls.count("margin_studio") == 2 and not any("voice" in c for c in calls), calls
assert "Morning Brief" in (dst / "site/feed.xml").read_text() and "morning-brief-2026-12-01" in (dst / "site/feed.xml").read_text()
print("ok")
