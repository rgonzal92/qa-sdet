"""The saved walk (GLOSSARY): the consumer finder's result kept in a run folder (run_folder.consumers), read one way.
Its one read (`read`, a `SavedWalk`: what impact_map and the plan lint take from it) and its save (`save`: a route's
walk joins the walks of the folder's other routes, `_joined`; any other walk replaces what was saved), so the file's
shape is spelled here alone (found by the 2026-12-06 review: the join, the impact map and the plan lint each knew it).
The consumer finder writes through it, its 58 ms import kept out of every reader. Imports core, workspace and
run_folder only."""

from __future__ import annotations

import json
from pathlib import Path

from . import core, run_folder, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from .contracts import JsonObj, WalkState


@core.record
class SavedWalk:
    """A run folder's saved walk as its readers take it (read): every list and map empty unless it is saved."""

    state: WalkState  # missing (no folder, no file), unreadable (no JSON object, or its routes or unresolved no list), saved
    routes: list[JsonObj]  # each route it reached: an object with a `route` text (`component`, `chain`, `shown_at`...)
    unresolved: list[str]  # the text of each place it could not follow
    ticket: str  # the key of the ticket it was walked for; '' for none (a route's walk, or seeds alone)
    repo_heads: dict[str, str]  # each repo's HEAD as its walk read it (of several routes' walks, the oldest)
    walks: dict[str, dict[str, str]]  # each route's walk read, by its route: its own repo_heads; {} for a change's walk


def target(run_dir: str | Path, route: bool = False) -> Path:
    """Where `consumers --save` writes in a run folder: a route's walk (`route`) apart from a change's; BadInput for a
    folder that is no run folder."""
    run_folder.require_dir(run_dir, "--save", need_data=False)
    return (run_folder.consumers_routes if route else run_folder.consumers)(Path(run_dir))


def _file(run_dir: str | Path | None, targets: list[str] | None) -> tuple[object, str]:
    """(the saved walk's JSON, why it can't be read): with an exploration's targets its routes' walks, else the change's
    walk; either one, when the other is missing, and a route's walk saved before the two were apart."""
    if run_dir is None:
        return None, "missing"
    first, then = (
        (run_folder.consumers_routes, run_folder.consumers)
        if targets
        else (run_folder.consumers, run_folder.consumers_routes)
    )
    data, why = run_folder.read(first(run_dir))
    return run_folder.read(then(run_dir)) if why == "missing" else (data, why)


def read(run_dir: str | Path | None, targets: list[str] | None = None) -> SavedWalk:
    """The run folder's saved walk, read without raising (None: no folder, so missing). With an exploration's target
    pages, only the walks of those routes (found by audit: a mistyped or wrong route's walk stayed joined for good, its
    spot a discovery gap), missing when none is walked; a change's walk is read whole."""
    data, why = _file(run_dir, targets)
    if why == "missing":
        return SavedWalk("missing", [], [], "", {}, {})
    routes, unresolved = (data.get("routes", []), data.get("unresolved", [])) if isinstance(data, dict) else (0, 0)
    if why or not isinstance(data, dict) or not isinstance(routes, list) or not isinstance(unresolved, list):
        return SavedWalk("unreadable", [], [], "", {}, {})
    walks = _walks(data)
    if targets and walks:
        keys = {workspace.page_key(t) for t in targets}
        walks = [w for w in walks if workspace.page_key(w.get("route")) in keys]
        if not walks:  # found by audit: a target no walk reached read as saved, with nothing to check
            return SavedWalk("missing", [], [], "", {}, {})
        data = _combined(walks)
        routes, unresolved = data["routes"], data["unresolved"]
    ticket = t if isinstance(t := data.get("ticket"), dict) else {}
    heads = h if isinstance(h := data.get("repo_heads"), dict) else {}
    return SavedWalk(
        state="saved",
        routes=[r for r in routes if isinstance(r, dict) and isinstance(r.get("route"), str)],
        unresolved=[u["text"] for u in unresolved if isinstance(u, dict) and isinstance(u.get("text"), str)],
        ticket=k if isinstance(k := ticket.get("key"), str) else "",
        repo_heads={str(r): v for r, v in heads.items() if isinstance(v, str)},
        walks={str(w["route"]): _heads(w) for w in walks if isinstance(w.get("route"), str)},
    )


def _walks(data: JsonObj) -> list[JsonObj]:
    """The routes' walks the saved walk holds, oldest first; [] for a change's walk."""
    if data.get("mode") != "route":
        return []
    t = data.get("targets")
    return [w for w in (t if isinstance(t, list) else [data]) if isinstance(w, dict)]


def _heads(walk: JsonObj) -> dict[str, str]:
    h = walk.get("repo_heads")
    return {str(r): v for r, v in (h.items() if isinstance(h, dict) else []) if isinstance(v, str)}


def save(run_dir: str | Path, found: JsonObj) -> Path:
    """Keeps the walk `found` as the run folder's saved walk: a route's walk beside the saved walks of other routes
    (_joined), any other in place of what was saved."""
    path = target(run_dir, found.get("mode") == "route")
    path.parent.mkdir(exist_ok=True)
    with run_folder.walk_locked(run_dir):
        # a folder's route walks saved before they were kept apart join the new one there
        was = run_folder.consumers(run_dir) if not path.exists() and found.get("mode") == "route" else path
        core.write(path, json.dumps(_joined(was, found), indent=1, ensure_ascii=False) + "\n")
    return path


def _joined(path: Path, found: JsonObj) -> JsonObj:
    """`found` as the saved walk holds it. A route's walk joins the walks of other routes already saved (found by
    review: an exploration of several pages walks each, and each walk was saved over the last, so only the last page's
    routes and discovery gaps reached the lint and the report): `targets`, every route's walk whole, oldest first (the
    same route again replaces its own), with what the saved walk's readers take from any walk: each `routes` entry and
    `unresolved` spot once, the `repos`, and each repo's HEAD as its oldest walk read it, so a walk made before HEAD
    moved still reads as older than HEAD. One route alone, or a change's walk, is saved as it is."""
    old, why = run_folder.read(path)
    if found.get("mode") != "route" or why or not isinstance(old, dict) or old.get("mode") != "route":
        return found
    walks = [w for w in _walks(old) if w.get("route") != found.get("route")] + [found]
    return found if len(walks) == 1 else _combined(walks)


def _combined(walks: list[JsonObj]) -> JsonObj:
    """Several routes' walks as one saved walk (_joined)."""

    def once(key: str) -> list[object]:
        seen: dict[str, object] = {}
        for w in walks:
            for x in v if isinstance(v := w.get(key), list) else []:
                seen.setdefault(json.dumps(x, sort_keys=True), x)
        return list(seen.values())

    heads: dict[str, object] = {}
    for w in walks:
        for repo, head in h.items() if isinstance(h := w.get("repo_heads"), dict) else []:
            heads.setdefault(repo, head)
    return {
        "mode": "route",
        "targets": walks,
        "repos": once("repos"),
        "repo_heads": heads,
        "routes": once("routes"),
        "unresolved": once("unresolved"),
    }
