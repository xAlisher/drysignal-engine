"""Who is on the show, read from config.yaml's `cast` block.

Two hosts have a research `lane`: the lead (first) and the challenger (second). They research separately and argue
across three studio rounds. Any other host is a guest chair: no web access, it reads the whole exchange and comes in
from outside it. The narrator reads stage directions only."""
from .common import CFG

_C = CFG["cast"]
HOSTS = _C["hosts"]
BY_ID = {h["id"]: h for h in HOSTS}
IDS = tuple(h["id"] for h in HOSTS)
LANES = tuple(h["id"] for h in HOSTS if h.get("lane"))
GUESTS = tuple(h["id"] for h in HOSTS if not h.get("lane"))
NARRATOR = _C.get("narrator", {}).get("id", "narrator")
NARRATOR_NAME = _C.get("narrator", {}).get("name", NARRATOR.title())

if len(LANES) != 2:
    raise SystemExit(f"config.yaml: cast needs exactly two hosts with a research lane, found {len(LANES)}")
if len(set(IDS) | {NARRATOR}) != len(IDS) + 1:
    raise SystemExit("config.yaml: cast ids must be unique, and the narrator's id differs from every host's")
LEAD, CHALLENGER = LANES


def name(i):
    return NARRATOR_NAME if i == NARRATOR else BY_ID[i]["name"] if i in BY_ID else i.title()


def model(i):
    return BY_ID[i]["model"]


def short(i):
    """The model's short name, as hosts say it to each other ("Claude", "Gemini Neon")."""
    return BY_ID[i].get("short") or BY_ID[i]["model"]


def maker(i):
    return BY_ID[i].get("maker", "")


def and_list(items):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


ORDINALS = ["third", "fourth", "fifth", "sixth"]


def chair(i):
    """'the third chair', 'the fourth chair', ... for guests, in cast order."""
    n = GUESTS.index(i)
    return f"the {ORDINALS[n]} chair" if n < len(ORDINALS) else "a guest chair"
