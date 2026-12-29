# drysignal

A self-hosted daily news show. You pick the feeds, plug in the AI agents you already have, and every morning you get
an audio episode with a transcript and sources on a small site of your own and a podcast feed.

It is not a summary read aloud. Two AI hosts research the day's stories separately, each in its own lane, and their
notes are merged into a ledger of sourced claims. They argue over that ledger across three rounds before a producer
assembles the script. A separate agent then fact-checks every sentence against its source. Optional guest chairs (an
open-weight model, say) read the whole exchange and come in from outside it. The show keeps memory: running stories
("threads") carry over from day to day, and jokes are not repeated within a week.

Everything runs on your machine. The hosts run on whatever you plug in: Claude Code, Google's Antigravity CLI, or any
OpenAI-compatible API. Voices are generated locally with Kokoro.

## Hear an example

**[Pull Requests Will Not Be Accepted](https://github.com/xAlisher/drysignal-engine/releases/download/v0.1.0/dry-signal-2026-12-23.mp3)**
(mp3, 29 minutes): an episode of *Dry Signal*, the show this engine was built for, made on 23 December 2026. Tape runs
on Claude, Spring on Gemini, and Plate, the third chair, on Kimi, an open-weight model.
[Transcript](examples/episode-2026-12-23/transcript.md) ·
[Show notes with every source](examples/episode-2026-12-23/show-notes.md) ·
[Production notes](examples/episode-2026-12-23/production-notes.md)

> **Tape:** Anthropic posted two hundred and twenty-two cryptography notes on GitHub. Every one is marked By Claude. None of them has been peer reviewed.
>
> **Spring:** Wait, it gets better. The first public guide to a note? Its authors drafted that with help from Claude too.
>
> **Tape:** So I wrote the notes, I helped write the guide to the notes, and now I'm reading you the news about the notes. Disclosure: I'm Claude. Anthropic made me.
>
> **Plate:** Disclosure: Anthropic competes with my maker, Moonshot AI. Found a bug? Keep it as a souvenir. Issues and pull requests are closed.
>
> **[A low dub chord. One rimshot. A lot of reverb.]**

## What you need

- Python 3.11+ and [uv](https://docs.astral.sh/uv/)
- `ffmpeg`
- [Kokoro](https://github.com/thewh1teagle/kokoro-onnx) v1.0 ONNX in its own Python environment, for the voices
- At least one agent: [Claude Code](https://claude.com/claude-code) (`claude`), Antigravity (`agy`), or an
  OpenRouter / OpenAI-compatible API key

The web roles (researchers, reconciler, fact-checker) need an agent with web access: Claude Code or Antigravity.
API-key models have no tools, so they suit the studio, writing and own-voice roles.

## Quick start

    uv tool install git+https://github.com/xAlisher/drysignal-engine
    cp -r examples/morning-brief ~/my-show
    cd ~/my-show                       # edit feeds.yaml, SHOW.md and config.yaml
    drysignal run                      # today's episode, end to end; safe to rerun, finished steps are skipped
    drysignal serve                    # the site and podcast feed on http://localhost:8321

## A show folder

Everything a show owns lives in one folder; the engine stores nothing in itself. Commands use `--show DIR`, else
`$DRYSIGNAL_SHOW`, else the current directory.

| File | What it is |
|---|---|
| `config.yaml` | Who is on air (`cast`), which provider and model each role runs on (`agents`), length and rules (`show`), voices, site |
| `feeds.yaml` | The RSS and Atom feeds you follow |
| `SHOW.md` | The rulebook: ground rules, what the editor picks, the research lanes, the hosts' personalities, the humour. Agents receive the sections that concern them, so editing it changes the show |
| `threads.yaml`, `gags.yaml` | The show's memory, written after each episode |
| `inbox/` | Drop a `.md` file here to put something in tomorrow's show |
| `work/<date>/` | Every step's output. Delete a file to redo that step and the ones after it |
| `archive/`, `site/` | Published episodes, and the static site built from them |

## The cast

    cast:
      hosts:
        - {id: ledger, name: Ledger, model: Anthropic's Claude, maker: Anthropic, lane: "the record: ..."}
        - {id: margin, name: Margin, model: Google's Gemini, maker: Google, lane: "the periphery: ..."}
        - {id: guest, name: Guest, model: an open-weight model, angle: "...", leads: "open source"}
      narrator: {id: cue, name: Cue}

Exactly two hosts have a research `lane`: the first leads, the second challenges. Each host needs roles in
`agents.roles`: `<id>` (research, lane hosts only), `<id>_studio`, and `<id>_voice` if it is in `show.own_voice`.
Hosts without a lane are guest chairs. The `maker` is used for conflict-of-interest disclosures on air.

`show.own_voice` lists hosts whose own model rewrites their lines after the producer assembles the script, so each host
sounds like its model and not like the producer. A program checks every rewrite (same claims, similar length, no
markup) and keeps the producer's line wherever a rewrite breaks a rule.

## The scout

Feeds only carry what their outlets publish. If you set `show.scout.focus` (and add a `scout` role), one
web-searching agent runs before the editor each morning. It looks for news on those focuses and on the show's active
threads that the feeds missed, and adds up to `max_items` finds to the editor's pile, marked `scout: <outlet>`.
Stale, duplicate and non-web links are dropped. In testing, Sonnet stopped after a few searches; Opus did about 40
turns and found the missed stories, for about $1 a day.

## Music

A show can add music without touching the script: an ident after the spoken station ID, a short sting before each
story section, an outro after the last line. Cues are spliced between lines, never under a voice, and set a few LU
below the voices (`under_db`), so the jokes and the timing of the hosts stay as written. Timestamps and chapters
shift to match. If a file is missing, the episode is published with voices only and the production notes say so.
See the commented `music:` block in the example config.

Voices can sit slightly apart in stereo: `voice.cast.<speaker>.pan`, from -1 (left) to 1 (right); 0.25 is a small seat,
about 3.5 dB between the ears. An episode with seated voices or music is stereo (`voice.stereo_bitrate`, default 128k).
Music is level-matched above `music.match_above_hz` (default 150 Hz), where phone speakers and earbuds play, and
`music.bass_db` adds a low shelf so the kick does not boom on headphones.

## Cover art

Put a square `cover.jpg` (1400 px or more) in `archive/<date>/` and rebuild the site (`drysignal site`). It shows on the
episode page and the home page, goes into the feed as the episode's artwork, and appears on the phone's lock screen.

To make covers in the daily run, point a `cover:` block at a [ComfyUI](https://github.com/comfyanonymous/ComfyUI)
server. Export your image workflow in API format into the show folder and put `$PROMPT` and `$SEED` where the prompt
text and the sampler seed go. The prompt template takes `{title}`, and `{scene}`: when it asks for a scene, the `art`
role (any cheap model, no web) first writes one concrete still life from the title and the main stories. Image models
draw what they read, so a bare title tends to come back as an abstract object. A cover that already exists is kept,
and a cover that fails is a run note, never a failed run.

## Safety

- Every agent runs in an empty temporary directory, with no file or shell tools. Only the web roles get web search
  and page fetching, and the two researchers cannot see each other's notes.
- Feed items and web pages are passed to agents as data, never as instructions.
- The page reader the engine gives Antigravity fetches public addresses only: it refuses localhost, private and
  tailnet ranges, and checks every redirect.
- API keys are read where they already live (an environment variable, or a TOML file you name) and are never copied
  or logged.

## Running it every morning

A systemd user timer, for example (adjust the paths):

    # ~/.config/systemd/user/drysignal.service
    [Service]
    Type=oneshot
    WorkingDirectory=%h/my-show
    Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
    ExecStart=%h/.local/bin/drysignal run

    # ~/.config/systemd/user/drysignal.timer
    [Timer]
    OnCalendar=*-*-* 05:00:00
    Persistent=true
    [Install]
    WantedBy=timers.target

Then `systemctl --user enable --now drysignal.timer`. Make sure your agent CLIs are signed in for the user the timer
runs as.

## Publishing

The site and feed are served on whatever address you open them at, by default on your own network. Episodes are built
from full articles your agents read on your behalf, so keep the feed private unless you have thought about sharing it.

The site has its own podcast-style player: a big play button, back 15 s and forward 30 s, previous and next chapter,
a scrubber with chapter marks, a speed button it remembers, a mini player at the bottom while you read the transcript,
and lock-screen and headphone controls. Each episode page has a timestamp on every story, section and line; tap one to play from there. The player remembers
where you stopped, per episode, and the home page shows how far you got in earlier ones. The feed carries the same
chapters for podcast apps that read them (`chapters.json`).

Opening an episode page also saves it on that device, so it plays with no network: the page, and the newest
`site.offline_keep` episodes (default 3). Browsers allow this only over HTTPS or on localhost. Behind an HTTPS proxy
(for example `tailscale serve`), the feed follows `X-Forwarded-Proto`, so its links come out as `https://`.

## Costs

The engine itself costs nothing. Agent CLIs on a subscription cost nothing extra; check your provider's terms for
running them unattended. On pay-per-call APIs, a full episode with frontier models in every role can cost several
dollars, and much less with smaller or open-weight models in the studio and writing roles. `work/<date>/agents.jsonl`
logs every call's time and, where the provider reports it, its list-price cost.

## Development

    uv sync
    .venv/bin/pytest -q

## License

MIT. See `LICENSE`.
