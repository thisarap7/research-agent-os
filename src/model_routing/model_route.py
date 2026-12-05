#!/usr/bin/env python3
"""model_route.py - single source of truth for which model does which job.

The front desk MUST NOT pick models from memory. Ask this script:

    ARGS=$(python scripts/model_route.py --tier t3 --profile email-bot)
    hermes -p email-bot chat ... $ARGS

It reads scripts/model_policy.json (tier -> ordered candidate chain), checks
which providers actually have credentials for the TARGET profile, and prints
the first usable `-m MODEL --provider PROVIDER` pair.

Cost intent baked into the policy:
  * long / token-heavy jobs  -> Claude org seat
  * short mechanical turns   -> Claude org seat (Haiku)
  * no-thinking relays       -> free models

v9 seat demotion (model_policy.json:seat_thresholds): a tier chain is
[Claude seat, free lane...]. When seat utilization on EITHER the 5-hour or the
weekly window reaches the tier's demote threshold (t0/t1/t2: 50%, t3/t3h/t4:
85%), the seat entry is moved to the end and the tier's free lane is tried first.
P3 never demotes: an exhausted seat refuses the turn instead of failing over.

Exits 0 when a route is found, 3 when every candidate's provider lacks a key
(caller must then report the gap, not silently fall back to an expensive model).

Usage:
  model_route.py --tier t3                      # shell-ready '-m ... --provider ...'
  model_route.py --tier t2 --profile email-bot  # validate against that profile's .env
  model_route.py --role research_synthesis      # role name -> tier
  model_route.py --tier t3 --json
  model_route.py --list                         # table + credential availability
  model_route.py --verify                       # live 1-token probe per provider (cached 6h)
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
# HERMES_HOME in a specialist shell points at that specialist's profile, which
# would make credential checks look at the wrong .env/auth.json. The policy and
# the credentials belong to the data root (scripts/ lives there); pin it.
HOME = Path(os.environ.get("SEAT_SELECTOR_ROOT") or HERE.parent).resolve()
_DEFAULT_LOCAL_POLICY = HERE / "model_policy.json"
_REPO_EXAMPLE_POLICY = HERE.parent.parent / "config" / "model_policy.example.json"


def default_policy_path() -> Path:
    env_p = os.environ.get("MODEL_POLICY_PATH", "").strip()
    if env_p:
        return Path(env_p).expanduser()
    if _DEFAULT_LOCAL_POLICY.is_file():
        return _DEFAULT_LOCAL_POLICY
    return _REPO_EXAMPLE_POLICY


POLICY = default_policy_path()
PROBE_CACHE = HOME / "cache" / "model_route_probe.json"
PROBE_TTL = 6 * 3600

# Seat thresholds live in seat_selector.py; read them so `--list` and resolve()
# cannot drift from the watcher.
try:
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("_seat_sel", HERE / "seat_selector.py")
    _seat_mod = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_seat_mod)
    SEAT_WARN_PCT = _seat_mod.WARN_PCT
    SEAT_EXHAUST_PCT = _seat_mod.EXHAUST_PCT
except Exception:
    SEAT_WARN_PCT = 50.0
    SEAT_EXHAUST_PCT = 90.0

PROVIDER_ENV = {
    "zai": ("ZAI_API_KEY", "GLM_API_KEY", "ZHIPU_API_KEY"),
    "openrouter": ("OPENROUTER_API_KEY",),
    "groq": ("GROQ_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY"),
}
OAUTH_PROVIDERS = ("nous", "openai-codex")
ALWAYS_FREE = ("opencode-free",)
# Claude subscription lanes ride the official `claude` CLI, so they have no API key:
# usability is "the CLI exists AND a login is present" (env token or credentials file).
CLAUDE_SUB_PROVIDERS = ("claude-subscription-directsdk-experimental", "claude-sub")
# P3 (patient-identifiable) may only use the Claude org seat (amendment 2026-11-16, TWIN-CORE).
P3_ALLOWED_PROVIDERS = CLAUDE_SUB_PROVIDERS
USER_HOME = Path(os.path.expanduser("~"))


def claude_sub_available(env: dict) -> tuple[bool, str]:
    if env.get("CLAUDE_CODE_OAUTH_TOKEN"):
        return True, "env:CLAUDE_CODE_OAUTH_TOKEN"
    dirs = [
        env.get("CLAUDE_SUBSCRIPTION_DIRECTSDK_CONFIG_DIR"),
        env.get("CLAUDE_CONFIG_DIR"),
        str(USER_HOME / ".claude-org"),
        str(USER_HOME / ".claude"),
    ]
    for d in dirs:
        if not d:
            continue
        creds = Path(d).expanduser() / ".credentials.json"
        try:
            if creds.is_file() and creds.stat().st_size > 0:
                return True, f"login:{creds.parent.name}/.credentials.json"
        except OSError:
            continue
    if not shutil.which(env.get("CLAUDE_SUBSCRIPTION_DIRECTSDK_COMMAND") or "claude"):
        return False, "no claude CLI and no login"
    return False, "claude CLI present but not logged in"


# ---------------------------------------------------------------- credentials
def read_env_file(path: Path) -> dict:
    out = {}
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def env_for_profile(profile: str | None) -> tuple[dict, list[str]]:
    """Env visible to a hermes run: the profile's own .env wins, then install root."""
    merged: dict = {}
    sources: list[str] = []
    candidates = []
    if profile:
        candidates.append(HOME / "profiles" / profile / ".env")
    candidates.append(HOME / ".env")
    for path in candidates:
        vals = read_env_file(path)
        if vals:
            sources.append(str(path))
            for k, v in vals.items():
                if v:
                    merged.setdefault(k, v)
    for k, v in os.environ.items():
        merged.setdefault(k, v)
    return merged, sources


def auth_providers(profile: str | None) -> set[str]:
    found: set[str] = set()
    files = []
    if profile:
        files.append(HOME / "profiles" / profile / "auth.json")
    files.append(HOME / "auth.json")
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for p, cred in (data.get("providers") or {}).items():
            # an entry with no access token (expired / revoked login) is NOT usable
            if isinstance(cred, dict) and cred.get("access_token"):
                found.add(p)
        for p, creds in (data.get("credential_pool") or {}).items():
            if creds:
                found.add(p)
    return found


def probe_cache() -> dict:
    try:
        return json.loads(PROBE_CACHE.read_text())
    except (OSError, ValueError):
        return {}


def provider_available(provider: str, env: dict, oauth: set[str], model: str = "") -> tuple[bool, str]:
    cache = probe_cache()
    entry = (cache.get(provider) or {}).get("result") or {}
    state = entry.get("state")
    if state == "fail":
        return False, f"probe failed: {entry.get('detail', '')[:60]}"
    if provider in ALWAYS_FREE:
        if state == "ok":
            return True, "free (probed ok)"
        return False, "free tier needs `--verify` (models churn)"
    if provider in OAUTH_PROVIDERS:
        if provider not in oauth:
            return False, "oauth login expired / missing"
        # A `:free` model on an OAuth provider must be confirmed live: the Portal's
        # free roster churns and a stale probe cache would otherwise refuse a model
        # that is serving right now. seat_selector keeps its own fresh free list.
        if model.endswith(":free"):
            try:
                import importlib.util
                spec = importlib.util.spec_from_file_location("_seat_sel_avail", HERE / "seat_selector.py")
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                live = {m.get("id") for m in mod.fetch_free_models(None)}
                if model not in live:
                    return False, "free model not on the live Portal list (churned)"
            except Exception:
                return False, "free model live-check failed"
        return True, "oauth"
    if provider in CLAUDE_SUB_PROVIDERS:
        return claude_sub_available(env)
    for key in PROVIDER_ENV.get(provider, ()):
        if env.get(key):
            if model.endswith(":free") and state != "ok":
                return False, "free model needs `--verify` (models churn)"
            return True, f"env:{key}"
    return False, f"no {provider} key"


# ---------------------------------------------------------------- resolution
def load_policy(policy_path: Path | str | None = None) -> dict:
    target = Path(policy_path).expanduser() if policy_path else POLICY
    return json.loads(target.read_text(encoding="utf-8"))


def seat_status(profile: str | None) -> dict:
    """Full seat snapshot from seat_selector (state, five_hour_pct, seven_day_pct).

    Reads the same snapshot seat_selector.py uses (the Claude Code CLI's own
    cachedUsageUtilization), so routing and the watcher cannot disagree. Never
    raises: an unreadable seat returns {'state': 'unknown'} and the policy is
    followed as-is.
    """
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("seat_selector", HERE / "seat_selector.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.seat_status(refresh=False)
    except Exception:
        return {"state": "unknown"}


def seat_state(profile: str | None) -> str:
    """'ok' | 'warn' | 'exhausted' | 'unknown' for the Claude seat."""
    return seat_status(profile).get("state", "unknown")


def seat_pct(status: dict | None) -> float | None:
    """Highest utilization across the 5-hour and weekly windows.

    v9 fires on EITHER window, so the max is the number compared against the
    tier's demote threshold. None when the snapshot carries no percentage.
    """
    if not status:
        return None
    vals = [v for v in (status.get("five_hour_pct"), status.get("seven_day_pct"))
            if isinstance(v, (int, float))]
    return max(vals) if vals else None


# ---------------------------------------------------------------- privacy
def resolve(tier: str, profile: str | None, data_class: str = "P2") -> dict:
    """Pick the first usable route for a tier.

    v9: a tier chain is [Claude seat, free lane...]. When seat utilization on
    EITHER window is at/above the tier's demote threshold, the seat entry moves to
    the end so the tier's free lane is tried first. P3 (patient-identifiable) is
    never demoted and never fails over: an exhausted seat means the turn is
    refused.
    """
    policy = load_policy()
    tier = policy["roles"].get(tier, tier)
    spec = policy["tiers"].get(tier)
    if not spec:
        raise SystemExit(f"unknown tier {tier!r}; known: {', '.join(policy['tiers'])}")
    data_class = (data_class or "P2").upper()
    env, env_sources = env_for_profile(profile)
    oauth = auth_providers(profile)
    tried: list[dict] = []
    seat = seat_status(profile)
    seat_state_str = seat.get("state", "unknown")
    pct = seat_pct(seat)

    def no_route(reason: str) -> dict:
        return {"tier": tier, "label": spec["label"], "model": None, "provider": None,
                "reason": reason, "profile": profile or "default", "env_sources": env_sources,
                "tried": tried, "fallback_warning": None, "data_class": data_class,
                "seat_state": seat_state_str, "seat_percent": pct}

    chain = list(spec["chain"])
    if data_class == "P3":
        # Primary: approved P3 provider. Optional failover only if explicitly configured in privacy.p3_fallback.
        claude_chain = [c for c in chain if c["provider"] in P3_ALLOWED_PROVIDERS]
        p3_fb = (policy.get("privacy") or {}).get("p3_fallback")
        has_p3_fb = isinstance(p3_fb, dict) and bool(p3_fb.get("provider")) and bool(p3_fb.get("model"))
        if seat_state_str == "exhausted":
            if has_p3_fb:
                chain = [{"provider": p3_fb["provider"], "model": p3_fb["model"]}]
            else:
                return no_route("P3: Claude seat exhausted - refusing. "
                                "No third-party failover for patient-identifiable data.")
        elif claude_chain:
            chain = claude_chain
        elif has_p3_fb:
            chain = [{"provider": p3_fb["provider"], "model": p3_fb["model"]}]
        else:
            return no_route("P3: no Claude-seat candidate in this tier. "
                            "Third-party lanes are not allowed for P3.")

    # Seat-aware demotion (v9): seat utilization on EITHER window at/above the
    # tier's demote threshold moves the seat entry to the END of the chain, so the
    # tier's free lane (order comes from the policy) is tried first.
    demoted = False
    demote_pct = None
    if data_class != "P3":
        thresholds = policy.get("seat_thresholds") or {}
        demote_pct = (thresholds.get("demote_pct") or {}).get(tier)
        if demote_pct is None:
            demote_pct = thresholds.get("exhaust_pct", 85)
        if pct is not None and pct >= demote_pct:
            chain = ([c for c in chain if c["provider"] not in CLAUDE_SUB_PROVIDERS]
                     + [c for c in chain if c["provider"] in CLAUDE_SUB_PROVIDERS])
            demoted = True

    for cand in chain:
        ok, why = provider_available(cand["provider"], env, oauth, cand["model"])
        tried.append({**cand, "available": ok, "reason": why})
        if ok:
            result = {
                "tier": tier,
                "label": spec["label"],
                "model": cand["model"],
                "provider": cand["provider"],
                "reasoning": cand.get("reasoning"),
                "reason": why,
                "profile": profile or "default",
                "env_sources": env_sources,
                "tried": tried,
                "fallback_warning": None,
                "data_class": data_class,
                "seat_state": seat_state_str,
                "seat_percent": pct,
                "seat_demoted": demoted,
            }
            if data_class == "P3" and cand["provider"] not in CLAUDE_SUB_PROVIDERS:
                result["fallback_warning"] = (
                    f"P3: Claude seat {seat_state_str} - using approved P3 fallback "
                    f"{cand['provider']}/{cand['model']}."
                )
            elif demoted and cand["provider"] not in CLAUDE_SUB_PROVIDERS:
                result["fallback_warning"] = (
                    f"Claude seat {seat_state_str} at {pct}% (>= {demote_pct:.0f}%) - "
                    f"seat demoted; using {cand['provider']}/{cand['model']}."
                )
            return result
    return no_route("no candidate provider has credentials")


# ---------------------------------------------------------------- live probes
def _post(url: str, body: dict, headers: dict, timeout: float = 20.0) -> tuple[int, str]:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(400).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read(400).decode("utf-8", "replace")
    except Exception as e:  # network / TLS
        return 0, f"{type(e).__name__}: {e}"


ZAI_ENDPOINTS = [
    ("https://api.z.ai/api/coding/paas/v4", "glm-5.3"),
    ("https://open.bigmodel.cn/api/coding/paas/v4", "glm-5.3"),
    ("https://api.z.ai/api/paas/v4", "glm-5"),
    ("https://open.bigmodel.cn/api/paas/v4", "glm-5"),
]


def probe(provider: str, env: dict) -> dict:
    t0 = time.time()

    def done(state, detail, endpoint=""):
        return {"state": state, "detail": detail[:220], "endpoint": endpoint,
                "ms": int((time.time() - t0) * 1000)}

    if provider == "zai":
        key = env.get("ZAI_API_KEY") or env.get("GLM_API_KEY") or env.get("ZHIPU_API_KEY")
        if not key:
            return done("missing", "ZAI_API_KEY not set")
        last = ""
        for url, model in ZAI_ENDPOINTS:
            code, txt = _post(
                f"{url}/chat/completions",
                {"model": model, "max_tokens": 1,
                 "messages": [{"role": "user", "content": "hi"}]},
                {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            )
            if code == 200:
                return done("ok", f"HTTP 200 model={model}", url)
            last = f"HTTP {code} {url} {txt}"
        return done("fail", last)

    if provider in CLAUDE_SUB_PROVIDERS:
        ok, detail = claude_sub_available(env)
        return done("ok" if ok else "missing", detail)
    if provider == "gemini":
        key = env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY") or env.get("GOOGLE_GENERATIVE_AI_API_KEY")
        if not key:
            return done("missing", "GEMINI_API_KEY / GOOGLE_API_KEY not set")
        code, txt = _post(
            f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash:generateContent?key={key}",
            {"contents": [{"parts": [{"text": "hi"}]}], "generationConfig": {"maxOutputTokens": 1}},
            {"Content-Type": "application/json"},
            timeout=60.0,
        )
        return done("ok" if code == 200 else "fail", f"HTTP {code} {txt}", "https://generativelanguage.googleapis.com")

    if provider == "openai-codex":
        ok = "openai-codex" in auth_providers(None)
        return done("ok" if ok else "missing",
                    "codex oauth present (credential_pool)" if ok
                    else "no codex oauth in auth.json")

    if provider == "nous":
        return done("ok" if "nous" in auth_providers(None) else "missing",
                    "portal oauth" if "nous" in auth_providers(None) else "no oauth")

    if provider == "opencode-free":
        return done("ok", "free tier, no key")

    if provider == "groq":
        key = env.get("GROQ_API_KEY")
        if not key:
            return done("missing", "GROQ_API_KEY not set")
        code, txt = _post(
            "https://api.groq.com/openai/v1/chat/completions",
            {"model": "qwen/qwen3.8-27b", "max_tokens": 1,
             "messages": [{"role": "user", "content": "hi"}]},
            {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
             "User-Agent": "hermes-route-probe/1.0"},
        )
        return done("ok" if code == 200 else "fail", f"HTTP {code} {txt}",
                    "https://api.groq.com/openai/v1")

    if provider == "openrouter":
        key = env.get("OPENROUTER_API_KEY")
        if not key:
            return done("missing", "OPENROUTER_API_KEY not set")
        code, txt = _post(
            "https://openrouter.ai/api/v1/chat/completions",
            {"model": "google/gemma-4-31b-it:free", "max_tokens": 1,
             "messages": [{"role": "user", "content": "hi"}]},
            {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        return done("ok" if code == 200 else "fail", f"HTTP {code} {txt}",
                    "https://openrouter.ai/api/v1")

    return done("unknown", "no probe implemented")


def cmd_verify(profile: str | None) -> int:
    env, _ = env_for_profile(profile)
    policy = load_policy()
    providers = sorted({c["provider"] for t in policy["tiers"].values() for c in t["chain"]})
    cache = {}
    if PROBE_CACHE.exists():
        try:
            cache = json.loads(PROBE_CACHE.read_text())
        except ValueError:
            cache = {}
    results = {}
    for p in providers:
        cached = cache.get(p) or {}
        if cached.get("at", 0) + PROBE_TTL > time.time():
            results[p] = {**cached["result"], "cached": True}
            continue
        if p in ("nous", "opencode-free"):
            results[p] = {**probe(p, env), "cached": False}
            continue
        if not provider_available(p, env, auth_providers(profile))[0]:
            results[p] = {"state": "missing", "detail": "no credential", "ms": 0, "cached": False}
            continue
        results[p] = {**probe(p, env), "cached": False}
    PROBE_CACHE.parent.mkdir(parents=True, exist_ok=True)
    PROBE_CACHE.write_text(json.dumps({k: {"at": time.time(), "result": v} for k, v in results.items()}, indent=1))
    print(f"{'provider':<16}{'state':<10}{'ms':>6}  detail")
    for p, r in sorted(results.items()):
        tag = r["state"] + ("*" if r.get("cached") else "")
        print(f"{p:<16}{tag:<10}{r.get('ms', 0):>6}  {r.get('detail', '')[:110]}")
    print("\n* = cached (<6h). Re-run with --refresh to force a live probe.")
    return 0 if all(r["state"] in ("ok", "missing") for r in results.values()) else 1


# ---------------------------------------------------------------- output
def cmd_list(profile: str | None) -> int:
    policy = load_policy()
    env, env_sources = env_for_profile(profile)
    oauth = auth_providers(profile)
    print(f"profile: {profile or 'default'}   env: {', '.join(env_sources)}")
    seat = seat_status(profile)
    pct = seat_pct(seat)
    print(f"\n{'tier':<5} {'chain (first available wins)':<68} pick")
    print("-" * 110)
    demote_pct_map = (policy.get("seat_thresholds") or {}).get("demote_pct", {})
    default_pct = (policy.get("seat_thresholds") or {}).get("exhaust_pct", 85)
    for name, spec in policy["tiers"].items():
        chain = list(spec["chain"])
        dp = demote_pct_map.get(name, default_pct)
        mark = ""
        if pct is not None and pct >= dp:
            chain = ([c for c in chain if c["provider"] not in CLAUDE_SUB_PROVIDERS]
                     + [c for c in chain if c["provider"] in CLAUDE_SUB_PROVIDERS])
            mark = " (demoted)"
        parts = []
        pick = "-"
        for cand in chain:
            ok, why = provider_available(cand["provider"], env, oauth, cand["model"])
            parts.append(f"{cand['model']}@{cand['provider']}" + ("" if ok else " x"))
            if ok and pick == "-":
                pick = f"{cand['model']}@{cand['provider']}"
        print(f"{name:<5} {', '.join(parts):<68} {pick}{mark}")
    thr = (policy.get("seat_thresholds") or {}).get("demote_pct", {})
    print(f"\nClaude seat: {seat.get('state')}  used={pct}%  "
          f"(5h={seat.get('five_hour_pct')}% 7d={seat.get('seven_day_pct')}%)")
    print("demote at: " + ", ".join(f"{k}>={v}%" for k, v in thr.items()))
    print("\nx = credential not visible to this profile")
    print("\ncost intent:")
    for p, note in policy["billing_notes"].items():
        print(f"  {p:<14}{note}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tier", help="t0|t1|t2|t3|t4 or a role name from model_policy.json:roles")
    ap.add_argument("--role", help="alias for --tier with a role name")
    ap.add_argument("--policy", help="path to model policy JSON (overrides MODEL_POLICY_PATH)")
    ap.add_argument("--profile", help="target hermes profile whose .env/auth.json to check")
    ap.add_argument("--json", action="store_true", help="emit JSON instead of shell args")
    ap.add_argument("--list", action="store_true", help="show the whole routing table")
    ap.add_argument("--verify", action="store_true", help="live probe every provider (cached 6h)")
    ap.add_argument("--refresh", action="store_true", help="with --verify: ignore the probe cache")
    ap.add_argument("--data-class", default="P2", choices=["P1", "P2", "P3"],
                    help="P3 = patient-identifiable: Claude seat only; exhausted seat -> refuse, never fail over")
    args = ap.parse_args()

    global POLICY
    if args.policy:
        POLICY = Path(args.policy).expanduser()

    if args.refresh and PROBE_CACHE.exists():
        PROBE_CACHE.unlink()

    if args.verify:
        return cmd_verify(args.profile)
    if args.list or not (args.tier or args.role):
        return cmd_list(args.profile)

    res = resolve(args.tier or args.role, args.profile, args.data_class)
    if args.json:
        print(json.dumps(res, indent=1))
        return 0 if res["model"] else 3
    if not res["model"]:
        tried = "; ".join(f"{c['model']}@{c['provider']}: {c['reason']}" for c in res["tried"])
        print(f"NO ROUTE for tier {res['tier']} ({res['label']}) - {res['reason']}"
              + (f" | {tried}" if tried else ""), file=sys.stderr)
        return 3
    if res.get("fallback_warning"):
        print(res["fallback_warning"], file=sys.stderr)
    print(f"-m {res['model']} --provider {res['provider']}"
          + (f" --reasoning {res['reasoning']}" if res.get("reasoning") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
