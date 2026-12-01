"""`make bump`: the version bump the commits since the last `v*` tag call for, applied, committed and tagged.

Developer tooling only (the plugin never runs it). The level comes from the Conventional Commit types, the highest
wins: a breaking change is major (minor while the version is 0.x), feat minor, anything else a patch. There is a bump
only when a file the plugin runs or reads changed. It never pushes: `git push --follow-tags` does.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_JSON = ROOT / ".claude-plugin/plugin.json"
PACKAGE_JSON = ROOT / "package.json"
PYPROJECT = ROOT / "pyproject.toml"
RUNTIME = ("lib/", "hooks/", "bin/", "skills/", "agents/", "references/", ".claude-plugin/", "pi/", "package.json")
RANKS = ("patch", "minor", "major")
_HEAD = re.compile(r"^(\w+)(?:\([^)]*\))?(!)?:", re.I)  # item 15: a type is not case sensitive
_BREAKING = re.compile(r"(?m)^BREAKING[ -]CHANGE:")


def level(messages: list[str], paths: list[str], version: str) -> tuple[str | None, str]:
    """(patch | minor | major, or None for no bump; the reason) for these commit messages and changed paths."""
    folders = sorted({p for p in RUNTIME for f in paths if (f.startswith(p) if p.endswith("/") else f == p)})
    if not folders:
        return None, "no bump: no file the plugin runs or reads changed (lib/, hooks/, bin/, skills/, agents/, ...)"
    counts: dict[str, int] = {}
    rank, breaking = 0, False
    for msg in messages:
        m = _HEAD.match(msg)
        kind = m.group(1).lower() if m else "other"
        counts[kind] = counts.get(kind, 0) + 1
        if (m and m.group(2)) or _BREAKING.search(msg):
            breaking = True
            rank = max(rank, 1 if version.startswith("0.") else 2)
        elif kind == "feat":
            rank = max(rank, 1)
    order = sorted(counts.items(), key=lambda kv: (kv[0] != "feat", -kv[1], kv[0]))  # feat first, then by count
    tally = ", ".join(f"{n} {k}" for k, n in order) + " commits" if order else "no commits"
    why = f"{RANKS[rank]}: {tally}" + ("; breaking change" if breaking else "")
    return RANKS[rank], f"{why}; runtime files changed ({', '.join(folders)})"


def bumped(version: str, lvl: str) -> str:
    major, minor, patch = (int(x) for x in version.split("."))
    if lvl == "major":
        return f"{major + 1}.0.0"
    if lvl == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def read_version() -> str:
    return str(json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))["version"])


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def _replace_once(path: Path, pattern: str, new: str) -> None:
    text, n = re.subn(pattern, new, path.read_text(encoding="utf-8"), count=1, flags=re.M)
    if n != 1:
        raise SystemExit(f"bump: no version line in {path.relative_to(ROOT)}")
    path.write_text(text, encoding="utf-8")


def main() -> int:
    if _git("status", "--porcelain").strip():
        print("bump: commit or stash your changes first", file=sys.stderr)
        return 1
    try:
        base = _git("describe", "--tags", "--abbrev=0", "--match", "v*").strip()
    except subprocess.CalledProcessError:
        print("bump: no v* tag; tag the current version first: git tag -a vX.Y.Z -m vX.Y.Z", file=sys.stderr)
        return 1
    messages = [m.strip() for m in _git("log", f"{base}..HEAD", "--format=%B%x00").split("\0") if m.strip()]
    paths = _git("diff", "-z", "--no-renames", "--name-only", f"{base}..HEAD").split("\0")  # -z: no quoted paths
    version = read_version()
    lvl, reason = level(messages, [p for p in paths if p], version)
    print(f"since {base}: {reason}")
    if lvl is None:
        return 0
    new = bumped(version, lvl)
    if _git("tag", "--list", f"v{new}").strip():
        print(
            f"bump: tag v{new} exists already (an undone bump leaves its tag); delete it: git tag -d v{new}",
            file=sys.stderr,
        )
        return 1
    copies = [PLUGIN_JSON, PACKAGE_JSON, PYPROJECT, ROOT / "uv.lock"]
    saved = {f: f.read_bytes() for f in copies}
    try:
        _replace_once(PLUGIN_JSON, r'"version": "[^"]+"', f'"version": "{new}"')
        _replace_once(PACKAGE_JSON, r'"version": "[^"]+"', f'"version": "{new}"')
        _replace_once(PYPROJECT, r'^version = "[^"]+"', f'version = "{new}"')
        subprocess.run([os.environ.get("UV", "uv"), "lock", "--quiet"], cwd=ROOT, check=True)
        _git("add", *map(str, copies))
        subprocess.run(["git", "commit", "--quiet", "-m", f"chore(release): {new}"], cwd=ROOT, check=True)
    except (Exception, SystemExit):  # a lock or a commit hook that fails: the files go back, not half a bump
        _git("reset", "-q", "--", *map(str, copies))
        for f, data in saved.items():
            f.write_bytes(data)
        print("bump: failed; the version files are back as they were", file=sys.stderr)
        raise
    _git("tag", "-a", f"v{new}", "-m", f"v{new}")
    print(f"bumped {version} -> {new} ({lvl}), tagged v{new}; push with: git push --follow-tags")
    return 0


if __name__ == "__main__":
    sys.exit(main())
