from .cast import IDS, LANES, NARRATOR


def obj(**props):
    """All fields required unless the name ends with '_opt'."""
    req = [k for k in props if not k.endswith("_opt")]
    return {"type": "object", "properties": {k.removesuffix("_opt"): v for k, v in props.items()},
            "required": req, "additionalProperties": False}


def arr(items, **kw):
    return {"type": "array", "items": items, **kw}


def enum(*v):
    return {"type": "string", "enum": list(v)}


S, B, I = {"type": "string"}, {"type": "boolean"}, {"type": "integer"}
CONF = enum("solid", "vendor", "rumor", "guess")

RUNDOWN = obj(
    stories=arr(obj(id=S, kind=enum("deep", "medium", "quick"), title=S, angle=S, why=S, item_ids=arr(S),
                    urls=arr(S), beat=S, thread_id_opt=S, involves_ai_lab=B), minItems=1),
    skipped=arr(obj(title=S, why=S)), thin_day=B)

ART = obj(scene=S)

SCOUT = obj(items=arr(obj(title=S, url=S, source_name=S, published=S, summary=S, category=S)))

RESEARCH = obj(stories=arr(obj(
    story_id=S, verified=B, origin_url=S, claim=S, claimed_by=S, claimed_when=S, best_case=S, best_critique=S,
    source_skipped=S, reading=S,
    facts=arr(obj(claim=S, source_url=S, source_name=S, confidence=CONF, short_quote_opt=S)))))

LEDGER = obj(
    claims=arr(obj(id=S, story_id=S, claim=S, source_url=S, source_name=S, found_by=enum(*LANES, "both"),
                   confidence=CONF, short_quote_opt=S), minItems=1),
    disagreements=arr(obj(story_id=S, question=S, **{h: S for h in LANES})),
    settled=arr(obj(question=S, answer=S, source_url=S)), dropped=arr(obj(what=S, why=S)))

PACE = enum("quick", "normal", "beat")

STUDIO_LINE = obj(speaker=enum(*IDS), text=S, claims=arr(S), pace_opt=PACE)
STUDIO_ROUND = obj(
    cold_open_pitch=arr(STUDIO_LINE),
    stories=arr(obj(story_id=S, lines=arr(STUDIO_LINE, minItems=1), verdict_opt=S)),
    threads_lines=arr(STUDIO_LINE),
    quick_hits=arr(STUDIO_LINE),
)

HOST_VOICE = obj(lines=arr(obj(line=I, text=S, claims=arr(S), pace_opt=PACE)))

SCRIPT = obj(title=S, sections=arr(obj(
    kind=enum("cold-open", "rundown", "deep", "medium", "threads", "quick", "outro"), title=S, story_ids=arr(S),
    lines=arr(obj(speaker=enum(*IDS, NARRATOR), text=S, claims=arr(S), pace_opt=PACE), minItems=1)),
    minItems=1), callbacks=arr(S), gags=arr(S), takeaway=S)

FACTCHECK = obj(factual_sentences=I, problems=arr(obj(
    line=I, sentence=S, problem=S, severity=enum("wrong", "unsourced", "quote", "disclosure", "fairness"),
    replacement_line=S, wrong_claims=arr(S), new_facts=arr(obj(claim=S, source_url=S, source_name=S, confidence=CONF)))), notes=S)

EVENT = obj(date=S, event=S, source_url=S)
THREAD = obj(id=S, title=S, summary=S, timeline=arr(EVENT), open_questions=arr(S))
SEED = obj(threads=arr(THREAD, minItems=1))
MEMORY = obj(
    summary=arr(S, minItems=5, maxItems=5),
    updates=arr(obj(id=S, summary=S, status=enum("active", "closed"), new_events=arr(EVENT), open_questions=arr(S))),
    new_threads=arr(THREAD), obituaries_aired=arr(S))
