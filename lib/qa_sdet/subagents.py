"""Each subagent's model and effort from config.json's `subagents` block, for the platform it runs on (Claude Code or
Pi): resolved field by field, validated so a bad value fails instead of being swapped for another, and shown by
`qa-mem agents`."""

from __future__ import annotations

import difflib
import json
import os
import re
from pathlib import Path

from . import core

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Mapping

    from .contracts import JsonObj

INHERIT = "inherit"  # leave the field to the platform (Claude Code's or Pi's own default)
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
PI_EFFORTS = ("off", "minimal", *CLAUDE_EFFORTS)
CLAUDE_MODELS = ("haiku", "sonnet", "opus", "fable")  # what Claude Code's Agent tool takes as `model`
BUILTIN_CLAUDE = {"qa-explorer": ("haiku", "high"), "qa-mapper": ("haiku", "high")}  # docs/GUIDE.md, Models
PLATFORMS = ("claude", "pi")
FIELDS = ("model", "effort")
LEGACY_PI = {"qa-explorer": "explorer", "qa-mapper": "mapper"}  # pi.models.<role> / pi.thinking.<role>
AGENTS_DIR = Path(__file__).resolve().parents[2] / "agents"
_SUFFIX_RE = re.compile(r":(?:" + "|".join(PI_EFFORTS) + r")$", re.I)  # a thinking level glued to a Pi model id


def discover_agents(agents_dir: Path = AGENTS_DIR) -> tuple[str, ...]:
    """The plugin's subagents: the stems of agents/*.md (a new agent file is configurable with no code change)."""
    found = tuple(sorted(p.stem for p in agents_dir.glob("*.md")))
    return found or tuple(BUILTIN_CLAUDE)


def active_platform(env: Mapping[str, str] | None = None) -> str:
    return "pi" if (os.environ if env is None else env).get("QA_SDET_HOST") == "pi" else "claude"


@core.record
class ResolvedAgent:
    """One subagent's settings on one platform."""

    name: str  # its agents/<name>.md stem
    platform: str  # claude or pi
    model: str | None  # None: inherit (the platform's own default)
    effort: str | None  # None: inherit
    model_source: str  # the config key that set it, or "built-in"
    effort_source: str
    errors: tuple[str, ...]  # why this config can't run the agent here (it fails, never falls back)
    warnings: tuple[str, ...]  # what the platform overrides, or what may not resolve


def _layers(cfg: JsonObj, name: str, platform: str) -> tuple[list[tuple[str, object]], list[str]]:
    """([(config key, its entry)], errors): the entries that may set the agent's fields on `platform`, highest first."""
    block = cfg.get("subagents")
    if block is None:
        block = {}
    if not isinstance(block, dict):
        return [], ['subagents must be an object, e.g. {"qa-mapper": {"model": "sonnet"}}']
    section = block.get(platform)
    if section is not None and not isinstance(section, dict):
        return [], [f"subagents.{platform} must be an object"]
    mine = section or {}
    own = [(f"subagents.{platform}.{name}", mine.get(name)), (f"subagents.{platform}.defaults", mine.get("defaults"))]
    shared = [(f"subagents.{name}", block.get(name)), ("subagents.defaults", block.get("defaults"))]
    legacy: list[tuple[str, object]] = []
    old = cfg.get("pi") if platform == "pi" and name in LEGACY_PI else None
    if isinstance(old, dict):
        short = LEGACY_PI[name]
        for key, field in (("models", "model"), ("thinking", "effort")):
            if isinstance(old.get(key), dict) and short in old[key]:
                legacy.append((f"pi.{key}.{short}", {field: old[key][short]}))
    return [*own[:1], *legacy, *own[1:], *shared], []


def _check(value: str, field: str, platform: str, key: str) -> str:
    """Why `value` can't be `field` on `platform` (key: where it was set), or ""."""
    low = value.lower()
    if low == INHERIT:
        return ""
    if field == "effort":
        if platform == "pi":
            return (
                "" if low in PI_EFFORTS else f"{key}: unknown effort {value!r} (Pi: {', '.join(PI_EFFORTS)} or inherit)"
            )
        if low in CLAUDE_EFFORTS:
            return ""
        if low in ("off", "minimal"):
            return f"{key}: {value!r} is Pi's; Claude Code takes {', '.join(CLAUDE_EFFORTS)} or inherit (put it under subagents.pi)"
        return f"{key}: unknown effort {value!r} (Claude Code: {', '.join(CLAUDE_EFFORTS)} or inherit)"
    if platform == "pi":
        return (
            f"{key}: {value!r}: put the thinking level in effort, not in the model id"
            if _SUFFIX_RE.search(value)
            else ""
        )
    if low in CLAUDE_MODELS:
        return ""
    if "/" in value:
        return f"{key}: {value!r} is a Pi model (provider/id): put it under subagents.pi"
    return (
        f"{key}: Claude Code's Agent tool takes {', '.join(CLAUDE_MODELS)} or inherit, not {value!r} (to run an alias "
        "on another model id, set ANTHROPIC_DEFAULT_<ALIAS>_MODEL)"
    )


def _field(layers: list[tuple[str, object]], field: str, platform: str) -> tuple[str | None, str | None, str]:
    """(value, key that set it, error) of one field: the first layer that sets it decides, valid or not."""
    for key, entry in layers:
        if entry is None:
            continue
        if not isinstance(entry, dict):
            return None, key, f"{key} must be an object with model and/or effort"
        if field not in entry:
            continue
        raw, at = entry[field], f"{key}.{field}" if not key.startswith("pi.") else key
        if not isinstance(raw, str) or not raw.strip():
            return None, at, f"{at} must be a non-empty string"
        value = raw.strip()
        if field == "effort" or value.lower() in (INHERIT, *CLAUDE_MODELS):  # a Pi model id keeps its case
            value = value.lower()
        return value, at, _check(value, field, platform, at)
    return None, None, ""


# Claude Code's env overrides: while one is set, its Agent tool has no such parameter (2.1.333 drops `model` under
# CLAUDE_CODE_SUBAGENT_MODEL_FORCE, `effort` under any CLAUDE_CODE_EFFORT_LEVEL), so the call leaves the field out
CLAUDE_OVERRIDES = {"model": "CLAUDE_CODE_SUBAGENT_MODEL_FORCE", "effort": "CLAUDE_CODE_EFFORT_LEVEL"}


def _overridden(env: Mapping[str, str]) -> dict[str, str]:
    """{field: the env var} of the fields Claude Code's env sets for every subagent."""
    return {f: var for f, var in CLAUDE_OVERRIDES.items() if str(env.get(var) or "").strip()}


def shown(value: str | None, source: str) -> str:
    """A resolved field as doctor and `qa-mem agents` print it: its value, `env` when a Claude Code env var sets it,
    `pi settings` when Pi uses the model's own thinking settings, else `inherit`."""
    if value:
        return value
    if source in CLAUDE_OVERRIDES.values():
        return "env"
    return "pi settings" if source == "pi settings" else INHERIT


def _env_warnings(env: Mapping[str, str]) -> list[str]:
    said = {
        "model": "CLAUDE_CODE_SUBAGENT_MODEL_FORCE is set: Claude Code runs every subagent on CLAUDE_CODE_SUBAGENT_MODEL",
        "effort": f"CLAUDE_CODE_EFFORT_LEVEL={env.get('CLAUDE_CODE_EFFORT_LEVEL')} sets every agent's effort in Claude Code",
    }
    return [said[f] for f in _overridden(env)]


def resolve(
    name: str, cfg: JsonObj, platform: str | None = None, env: Mapping[str, str] | None = None
) -> ResolvedAgent:
    """Agent `name`'s model and effort on `platform` (default: the one running), each field on its own. Claude Code:
    subagents.claude.<name>, subagents.claude.defaults, subagents.<name>, subagents.defaults, then the built-in default.
    Pi: subagents.pi.<name>, the old pi.models/pi.thinking, subagents.pi.defaults, subagents.<name>,
    subagents.defaults, then inherit (the session's). `inherit` anywhere leaves the field to the platform."""
    platform = platform or active_platform(env)
    env = os.environ if env is None else env
    layers, errors = _layers(cfg, name, platform)
    values, sources, warnings = {}, {}, []
    for field in FIELDS:
        value, key, error = _field(layers, field, platform)
        if error:
            if error not in errors:
                errors.append(error)
            value = None
        if key is None:
            value = BUILTIN_CLAUDE.get(name, (None, None))[FIELDS.index(field)] if platform == "claude" else None
        values[field] = None if value == INHERIT or error else value
        sources[field] = key or "built-in"
    if platform == "pi" and values["model"] is not None and sources["effort"] == "built-in":
        sources["effort"] = "pi settings"
    model_key = sources["model"]
    if platform == "pi" and values["model"] and values["model"].lower() in CLAUDE_MODELS:  # never a Pi model id
        errors.append(
            f"{model_key}: {values['model']!r} is a Claude Code alias; give Pi a provider/id under subagents.pi "
            "(pi --list-models), or inherit"
        )
        values["model"] = None
    if platform == "claude":
        warnings += _env_warnings(env)
        for field, var in _overridden(env).items():  # the Agent tool takes no such parameter now
            values[field], sources[field] = None, var
    return ResolvedAgent(
        name,
        platform,
        values["model"],
        values["effort"],
        sources["model"],
        sources["effort"],
        tuple(errors),
        tuple(warnings),
    )


def agent_payload(
    name: str, cfg: JsonObj, platform: str | None = None, env: Mapping[str, str] | None = None
) -> JsonObj:
    """What dispatch and codemap-scan print for the agent call (`type`, `model`, `effort`: null leaves one to the
    platform); BadInput when the config can't run it, before anything starts."""
    r = resolve(name, cfg, platform, env)
    if r.errors:
        raise core.BadInput(f"subagents config for {name}: {'; '.join(r.errors)} (`qa-mem agents` shows every setting)")
    out: JsonObj = {
        "type": f"qa-sdet:{name}",
        "model": r.model,
        "effort": r.effort,
        "sources": {"model": r.model_source, "effort": r.effort_source},
    }
    if r.warnings:
        out["warnings"] = list(r.warnings)
    return out


def _unknown_names(cfg: JsonObj, agents: tuple[str, ...]) -> list[str]:
    """Notes for keys of the subagents block that name no agent (a typo leaves that agent on its defaults) or no
    field of an entry."""
    block, said = cfg.get("subagents"), []
    if not isinstance(block, dict):
        return said
    sections = [("subagents", block)] + [
        (f"subagents.{p}", block[p]) for p in PLATFORMS if isinstance(block.get(p), dict)
    ]
    for where, section in sections:
        for key, entry in section.items():
            if where == "subagents" and key in PLATFORMS:
                continue  # a platform's own section, walked as one
            if key != "defaults" and key not in agents:
                near = difflib.get_close_matches(str(key), agents, 1)
                said.append(
                    f"{where}.{key} names no agent{f' (did you mean {near[0]}?)' if near else ''}: it is ignored"
                )
            elif isinstance(entry, dict):
                said += [f"{where}.{key}: {k!r} is not read (model, effort)" for k in entry if k not in FIELDS]
    return said


def validate_config(
    cfg: JsonObj, platform: str | None = None, env: Mapping[str, str] | None = None
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(fixes, notes) for doctor, from the config it read once: what can't run on this platform is a fix; what can't
    run on the other, a key nobody reads, the old pi.models/pi.thinking, and env overrides are notes."""
    platform = platform or active_platform(env)
    other = "pi" if platform == "claude" else "claude"
    fix = "edit ~/.config/qa-sdet/config.json (docs/GUIDE.md, Models); `qa-mem agents` shows every setting"
    fixes: list[tuple[str, str]] = []
    notes: list[tuple[str, str]] = []
    raw_pi = cfg.get("pi")
    old: JsonObj = raw_pi if isinstance(raw_pi, dict) else {}
    agents = discover_agents()
    for name in agents:
        here, there = resolve(name, cfg, platform, env), resolve(name, cfg, other, env)
        fixes += [(e, fix) for e in here.errors if (e, fix) not in fixes]
        notes += [(w, "") for w in here.warnings if (w, "") not in notes]
        label = "Pi" if other == "pi" else "Claude Code"
        notes += [(f"on {label}: {e}", "") for e in there.errors if (f"on {label}: {e}", "") not in notes]
    notes += [(n, "") for n in _unknown_names(cfg, agents)]
    if old.get("models") or old.get("thinking"):
        notes.append(
            ("pi.models / pi.thinking still work but are replaced by subagents.pi.<agent> (model, effort)", "")
        )
    return fixes, notes


def format_table(cfg: JsonObj, platform: str = "active", as_json: bool = False) -> tuple[str, bool]:
    """`qa-mem agents`: each agent's model and effort with where each came from, per platform ("active", claude, pi,
    all), then what is wrong; (text, whether any agent can't run)."""
    platforms = PLATFORMS if platform == "all" else (active_platform() if platform == "active" else platform,)
    rows = [resolve(name, cfg, p) for p in platforms for name in discover_agents()]
    bad = any(r.errors for r in rows)
    if as_json:
        keys = ("name", "platform", "model", "effort", "model_source", "effort_source")
        out = [
            {**{k: getattr(r, k) for k in keys}, "errors": list(r.errors), "warnings": list(r.warnings)} for r in rows
        ]
        return json.dumps(out, indent=1), bad
    width = max(len(r.name) for r in rows)
    lines = []
    for r in rows:
        model = f"{shown(r.model, r.model_source)} ({r.model_source})"
        eff_label = shown(r.effort, r.effort_source)
        effort = eff_label if eff_label == r.effort_source else f"{eff_label} ({r.effort_source})"
        lines.append(f"{r.platform:<6}  {r.name:<{width}}  model {model}  effort {effort}")
        lines += [f"  FIX  {e}" for e in r.errors] + [f"  note {w}" for w in r.warnings]
    return "\n".join(lines), bad
