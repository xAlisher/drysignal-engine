"""Each role runs as an isolated headless agent process: no files, no shell, web access only where needed.

Providers are configured per role in config.yaml:
- ``claude``: Anthropic's Claude Code CLI (``claude -p``), with web search and fetch for web roles
- ``agy``: Google's Antigravity CLI (``agy`` in headless stream-json mode), with the engine's own page reader
- ``openrouter``: any OpenAI-compatible chat completions endpoint (OpenRouter by default); no tools, so no web roles

Every call starts in an empty temporary directory with tools and permissions locked down, so the two
researchers cannot see each other's notes and a prompt injection in a news item has no tools worth hijacking.
"""
import json, os, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from . import common

CLAUDE_WEB = "WebSearch,WebFetch"
AGY_BASE_TOOLS = ["finish"]
# agy has web search but no page reader in headless mode, so web roles get ours (page_reader.py) as a workspace plugin.
AGY_WEB_TOOLS = ["search_web", "finish"]
READER = "drysignal_reader"  # agy names a plugin's server <plugin>_<server>
READER_NOTE = (f"\n\nTo read a page, call call_mcp_tool with ServerName {READER}, ToolName read_page and Arguments "
               "{\"url\": \"...\"}. It is the only tool on that server: call nothing else there. It returns final_url, the "
               "page's real address after redirects. Cite final_url, never a search redirect link "
               "(vertexaisearch.cloud.google.com). If a page cannot be read, do not cite it.")


class AgentError(RuntimeError):
    pass


def _agents_cfg():
    return common.CFG["agents"]


def role_config(role):
    """Return ``(provider, bin_path, role_conf, retries)`` for *role*."""
    cfg = _agents_cfg()
    if role not in cfg["roles"]:
        raise AgentError(f"unknown role: {role}")
    conf = dict(cfg["roles"][role])
    provider = conf.get("provider", "claude")
    prov_cfg = cfg["providers"].get(provider)
    if not prov_cfg:
        raise AgentError(f"{role}: unknown provider {provider!r}")
    return provider, prov_cfg.get("bin"), conf, cfg.get("retries", 2)


def roster():
    """Return ``{role: 'provider/model'}`` for production notes."""
    cfg = _agents_cfg()
    return {r: f"{c.get('provider', 'claude')}/{c['model']}" for r, c in cfg["roles"].items()}


def _claude_cmd(bin_path, conf, system, schema, web):
    cmd = [
        bin_path, "-p", "--model", conf["model"], "--setting-sources", "", "--strict-mcp-config",
        "--disable-slash-commands", "--no-session-persistence", "--permission-mode", "dontAsk",
        "--tools", CLAUDE_WEB if web else "", "--system-prompt", system,
        "--json-schema", json.dumps(schema), "--output-format", "json",
    ]
    if web:
        cmd += ["--allowedTools", CLAUDE_WEB]
    return cmd


def _agy_prepare(cwd, system, web):
    """Write an isolated custom agent definition (and, for web roles, the page reader plugin) into the temp dir.
    Returns the session permission settings. Headless agy denies anything not allowed here."""
    agents_dir = Path(cwd) / ".agents"
    (agents_dir / "agents").mkdir(parents=True, exist_ok=True)
    tools = AGY_WEB_TOOLS if web else AGY_BASE_TOOLS
    tools_block = "tools:\n" + "\n".join(f"  - {t}" for t in tools)
    frontmatter = (
        "---\n"
        "name: drysignal\n"
        "description: drysignal headless role agent\n"
        "mainAgent: true\n"
        "subagent: false\n"
        "excludeDefaultComponents: true\n"
        f"{tools_block}\n"
        "---\n"
    )
    (agents_dir / "agents" / "drysignal.md").write_text(frontmatter + system + (READER_NOTE if web else "") + "\n")
    deny = ["command(*)", "read_file(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "download_url(*)"]
    if not web:
        return {"permissions": {"deny": [*deny, "mcp(*)"]}}
    plugin = agents_dir / "plugins" / "drysignal"
    plugin.mkdir(parents=True, exist_ok=True)
    (plugin / "plugin.json").write_text(json.dumps({"name": "drysignal", "displayName": "drysignal",
                                                    "description": "Read-only page reader"}))
    server = {"command": sys.executable, "args": ["-I", str(Path(__file__).with_name("page_reader.py"))]}
    (plugin / "mcp_config.json").write_text(json.dumps({"mcpServers": {"reader": server}}))
    # A deny on mcp(*) would also block the reader (deny wins), so other MCP tools are left unallowed instead:
    # headless mode refuses them.
    return {"permissions": {"allow": [f"mcp({READER}/read_page)"], "deny": deny}}


def _agy_cmd(bin_path, conf, schema, settings):
    cmd = [
        bin_path,
        "--agent", "drysignal",
        "--model", conf["model"],
        "--disable-slash-commands",
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--json-schema", json.dumps(schema),
        "--print-timeout", f"{conf['minutes']}m",
        "--settings", json.dumps(settings),
    ]
    if conf.get("effort"):
        cmd += ["--effort", conf["effort"]]
    return cmd


def _parse_claude(stdout):
    d = json.loads(stdout)
    d = d if isinstance(d, dict) else d[-1]
    out = d.get("structured_output")
    ok = isinstance(out, dict) and not d.get("is_error")
    err = "" if ok else f"{d.get('subtype')}: {str(d.get('result'))[:400]}"
    meta = {"usd_list_price": d.get("total_cost_usd"), "turns": d.get("num_turns")}
    return ok, out, err, meta


def _parse_agy(stdout):
    result = None
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        ev = json.loads(line)
        if isinstance(ev, dict) and ev.get("event") == "result" and isinstance(ev.get("result"), dict):
            result = ev["result"]
        elif isinstance(ev, dict) and "status" in ev and "event" not in ev:
            result = ev
    if not result:
        raise json.JSONDecodeError("no result event in agy stream", stdout, 0)
    out = result.get("structured_output")
    if out is None and result.get("status") == "SUCCESS" and isinstance(result.get("response"), str):
        try:
            parsed = json.loads(result["response"])
            if isinstance(parsed, dict):
                out = parsed
        except json.JSONDecodeError:
            pass
    ok = result.get("status") == "SUCCESS" and isinstance(out, dict)
    err = "" if ok else f"{result.get('status')}: {str(result.get('error') or result.get('response'))[:400]}"
    usage = result.get("usage") or {}
    meta = {"usd_list_price": None, "tokens": usage.get("total_tokens"), "turns": result.get("num_turns")}
    return ok, out, err, meta


def _openrouter_key():
    """The API key is read where it already lives, never copied or logged: the environment variable named by
    `api_key_env` (default OPENROUTER_API_KEY), else a TOML file `key_from` at the dotted path `key_toml`."""
    import tomllib
    prov = _agents_cfg()["providers"]["openrouter"]
    env = prov.get("api_key_env", "OPENROUTER_API_KEY")
    if os.environ.get(env):
        return os.environ[env]
    if not prov.get("key_from"):
        raise AgentError(f"no API key: set {env}, or key_from in config.yaml")
    with open(os.path.expanduser(prov["key_from"]), "rb") as f:
        node = tomllib.load(f)
    for part in prov.get("key_toml", "api_key").split("."):
        node = node[part]
    return node


def _openrouter(conf, system, prompt, schema):
    """A plain chat completion with no tools at all: the model sees only the prompt and answers in the schema."""
    import urllib.error, urllib.request
    body = {"model": conf["model"], "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}},
            "provider": {"require_parameters": True}, "usage": {"include": True}}
    req = urllib.request.Request(_agents_cfg()["providers"]["openrouter"].get("url", "https://openrouter.ai/api/v1") + "/chat/completions",
                                 data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {_openrouter_key()}", "Content-Type": "application/json",
                                          "X-Title": "drysignal"})
    limit = conf["minutes"] * 60

    def post():
        with urllib.request.urlopen(req, timeout=limit) as r:
            return json.loads(r.read())
    # urlopen's timeout counts per network read, so a slow server can run far past it: the whole call gets one deadline.
    pool = ThreadPoolExecutor(1)
    try:
        d = pool.submit(post).result(timeout=limit)
    except FutureTimeout:
        return False, None, f"timed out after {conf['minutes']} min", {}
    except urllib.error.HTTPError as e:
        return False, None, f"HTTP {e.code}: {e.read()[:300].decode('utf-8', 'replace')}", {}
    except (urllib.error.URLError, TimeoutError) as e:
        return False, None, f"{type(e).__name__}: {e}", {}
    finally:
        pool.shutdown(wait=False)
    usage = d.get("usage") or {}
    meta = {"usd_list_price": usage.get("cost"), "tokens": usage.get("total_tokens"), "turns": 1, "served_by": d.get("provider")}
    try:
        out = json.loads(d["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError, json.JSONDecodeError):
        return False, None, f"no JSON answer: {str(d)[:300]}", meta
    return isinstance(out, dict), out, "" if isinstance(out, dict) else "answer is not an object", meta


def _run_cli(provider, bin_path, conf, system, prompt, schema, web):
    """One headless CLI agent run in an empty temporary directory."""
    with tempfile.TemporaryDirectory(prefix="drysignal-") as cwd:
        if provider == "claude":
            cmd = _claude_cmd(bin_path, conf, system, schema, web)
            stdin_text = prompt
            env = {**os.environ, "DISABLE_AUTOUPDATER": "1"}
        else:
            settings = _agy_prepare(cwd, system, web)
            cmd = _agy_cmd(bin_path, conf, schema, settings)
            stdin_text = json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"
            env = dict(os.environ)
        try:
            r = subprocess.run(cmd, input=stdin_text, text=True, capture_output=True, cwd=cwd,
                               timeout=conf["minutes"] * 60, env=env)
            return _parse_claude(r.stdout) if provider == "claude" else _parse_agy(r.stdout)
        except FileNotFoundError:
            return False, None, f"binary not found: {bin_path}", {}
        except subprocess.TimeoutExpired:
            return False, None, f"timed out after {conf['minutes']} min", {}
        except json.JSONDecodeError:
            return False, None, f"exit {r.returncode}: {(r.stderr or r.stdout)[-400:]}", {}


def call(role, system, prompt, schema, web=False, log=None):
    provider, bin_path, conf, retries = role_config(role)
    if provider not in ("claude", "agy", "openrouter"):
        raise AgentError(f"{role}: unsupported provider {provider!r}")
    if provider == "openrouter" and web:
        raise AgentError(f"{role}: openrouter roles have no tools, so they cannot be given web access")

    err = ""
    for attempt in range(1, retries + 1):
        t0 = time.time()
        ok, out, meta = False, None, {}
        if provider == "openrouter":
            ok, out, err, meta = _openrouter(conf, system, prompt, schema)
        else:
            ok, out, err, meta = _run_cli(provider, bin_path, conf, system, prompt, schema, web)

        if log:
            log.parent.mkdir(parents=True, exist_ok=True)
            entry = {"role": role, "provider": provider, "model": conf["model"], "attempt": attempt, "ok": ok,
                     "seconds": round(time.time() - t0), **meta, "error": None if ok else err}
            with log.open("a") as f:
                f.write(json.dumps(entry) + "\n")
        if ok:
            return out
        if attempt < retries:
            time.sleep(60)
    raise AgentError(f"{role} ({provider}/{conf['model']}): {err}")
