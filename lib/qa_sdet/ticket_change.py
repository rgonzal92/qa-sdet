"""What a ticket changed, as git and Jira say it (ADR 0014), in one record (`read`, a `TicketChange`): the commits on HEAD
in each folder whose message names the key, with their files (`KeyCommit`); the folders whose history git could not
read; the sibling repos under the roots (sourceRoots, --workspace) whose commits name it; the files changed and not
committed; and, when no commit names it, the pull requests Jira's Development field counts. A file at a commit is asked
of it too: its text (`text_at`), the commit's changed lines (`hunks`) and the lines changed since (`since`). It parses nothing: the consumer finder reads the files. Read-only: `git log`,
`git diff`, `git show`, `git ls-files` and `git rev-parse`, and one `acli jira workitem view`."""

from __future__ import annotations

import os
import re

from . import core, jira, source_files

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Iterable, Sequence

    from .contracts import JsonObj

SIBLING_REPOS = 3  # the workspace siblings a ticket's commits bring in at most
SIBLING_COMMITS = 5  # the commits a sibling lists, newest first
SIBLING_WORKERS = 6  # the sibling repos asked at once
SIBLING_TIMEOUT = 3  # seconds one sibling's `git log` may take
# the pull request count in Jira's Development field: its summary string (`pullrequest={..., stateCount=2}`), or the
# JSON inside it (`"pullrequest":{"overall":{"count":2, ...`)
_PR_COUNT = re.compile(
    r"\bpullrequest=\{[^{}]*?\bstateCount=(\d+)|\"pullrequest\"\s*:\s*\{\s*\"overall\"\s*:\s*\{[^{}]*?\"count\"\s*:\s*(\d+)"
)
_HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")  # (old count, new first, new count)


@core.record
class KeyCommit:
    """One commit on HEAD whose message names a ticket's key, as one folder's git log reads it."""

    sha: str  # its full id
    subject: str  # its message's first line
    when: int  # its committer time, Unix seconds
    folder: str  # the folder whose history named it: a --repo folder, or a sibling repo
    top: str  # the git top-level folder the folder sits in (the folder itself when it is the repository's own)
    prefix: str  # the folder relative to `top`, '/'-ended ('' at the top)
    inside: list[str]  # the files it changed inside the folder, relative to the folder
    outside: list[str]  # the files it changed outside the folder, relative to `top`


@core.record
class Siblings:
    """The git repos directly under the root folders whose commits on HEAD name a ticket's key."""

    roots: list[str]  # the root folders, real paths
    repos: list[str]  # the newest SIBLING_REPOS that name the key, newest commit first
    commits: dict[str, list[KeyCommit]]  # each of `repos` -> every commit of its HEAD naming the key, newest first
    more: int  # how many others name it
    unread: list[str]  # the repos git could not read in SIBLING_TIMEOUT seconds, now or before (core.GIT_SLOW)


@core.record
class TicketChange:
    """What a ticket changed: its commits in the folders and the sibling repos, and what could not be read."""

    key: str  # the ticket's key; '' for none (the uncommitted files alone)
    folders: list[str]  # the folders read: the --repo folders given, then the sibling repos that joined them
    commits: list[KeyCommit]  # each commit naming the key, folder by folder, newest first
    unread: list[str]  # the given folders whose history git could not read (it failed or timed out)
    siblings: Siblings | None  # the sibling repos under the roots; None with no roots or no key
    uncommitted: dict[str, str]  # each file changed or added and not committed (absolute) -> its name in its folder;
    # read with `dirty`, or for a key no commit names
    pull_requests: int | None  # Jira's count, asked only when no commit names the key and every history was read


def _naming(key: str) -> re.Pattern:
    """A commit names a ticket when its message holds the key as a whole word, any case: PROJ-7, not PROJ-70."""
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(key)}(?![A-Za-z0-9])", re.I)


def _back_merge(word: re.Pattern[str], subject: str) -> bool:
    """Whether a merge commit's subject says it merged another branch into the ticket's own (`Merge branch 'main' into
    PROJ-30-fix`: the key is named after ` into `, not before): what it changed against its first parent is the other
    branch's work, never the ticket's. A subject that names the key on neither side is the ticket's own merge (a
    merge request's `Merge branch 'fix-badge' into 'main'`, the key in its body)."""
    merged, _, into = subject.partition(" into ")
    return bool(word.search(into)) and not word.search(merged)


def _log(folder: str, key: str, timeout: float = 30) -> list[KeyCommit] | None:
    """Each commit on HEAD whose message names `key` (_naming), newest first: one read-only `git log`, and one
    `git rev-parse` once a commit names the key (where the folder sits in its repository); [] outside git, None for a git
    folder whose history git could not read (it failed or timed out). A merge's files are the ones it changed against
    its first parent, what its branch brought in (found by the code audit: git lists none for a merge, so a ticket
    named only by `Merge pull request #12 from org/PROJ-30-fix` seeded nothing); none for a merge into the ticket's own
    branch (_back_merge)."""
    asked = (
        "--no-show-signature",
        "--fixed-strings",
        "--regexp-ignore-case",
        f"--grep={key}",  # PROJ-7 finds PROJ-70 too: _naming drops it
        "--name-only",  # every file, named from the top-level: a folder inside a larger repository has files outside
        "--format=%x1e%H%x1f%P%x1f%ct%x1f%B%x1f",
        "HEAD",
        "--",
    )
    out = core.git(folder, "log", "--diff-merges=first-parent", *asked, timeout=timeout)
    if out is None and folder not in core.GIT_SLOW:  # a git before 2.31 has no such option: a merge lists no files
        out = core.git(folder, "log", *asked, timeout=timeout)
    if out is None and (
        folder in core.GIT_SLOW
        or os.path.exists(os.path.join(folder, ".git"))
        or core.git(folder, "rev-parse", "--git-dir") is not None
    ):
        return None
    word = _naming(key)
    found: list[tuple[str, int, str, list[str]]] = []  # (sha, time, subject, files from the top-level)
    for part in (out or "").split("\x1e")[1:]:
        sha, _, rest = part.partition("\x1f")
        parents, _, rest = rest.partition("\x1f")
        stamp, _, rest = rest.partition("\x1f")
        message, _, names = rest.partition("\x1f")
        if word.search(message):
            subject = message.strip().split("\n")[0]
            back = len(parents.split()) > 1 and _back_merge(word, subject)
            files = [] if back else [n for n in names.split("\n") if n.strip()]
            found.append((sha, int(stamp) if stamp.isdigit() else 0, subject, files))
    # git, not a `.git` in the folder, says where the folder sits: a stray or empty `.git` is no repository
    top_and_prefix = core.git(folder, "rev-parse", "--show-toplevel", "--show-prefix") if found else None
    top, _, prefix = (top_and_prefix or "").rstrip("\n").partition("\n")
    if not top:
        return []
    if not prefix:  # the repository's own folder: named as given
        top = folder
    return [
        KeyCommit(
            sha=sha,
            subject=subject,
            when=when,
            folder=folder,
            top=top,
            prefix=prefix,
            inside=[n[len(prefix) :] for n in files if n.startswith(prefix)],
            outside=[n for n in files if not n.startswith(prefix)],
        )
        for sha, when, subject, files in found
    ]


def siblings(roots: Iterable[str], key: str, known: Iterable[str] = ()) -> Siblings:
    """The git repos directly under the `roots` folders whose commits on HEAD name `key` (_naming). Read-only: one
    `git log` each, SIBLING_WORKERS at once, SIBLING_TIMEOUT seconds each; a repo already `known` (a --repo) or never
    read as source (source_files.repo_forbidden) is not asked, and one git hung on before (core.GIT_SLOW) is not asked
    again: it is unread."""
    from concurrent.futures import ThreadPoolExecutor

    seen = {os.path.realpath(k) for k in known}
    forbidden = source_files.forbidden_roots()
    tops = [os.path.realpath(os.path.expanduser(r)) for r in roots]
    kids = sorted(
        {
            real
            for top in tops
            if os.path.isdir(top)
            for e in os.scandir(top)
            if e.is_dir()
            and os.path.exists(os.path.join(e.path, ".git"))
            and (real := os.path.realpath(e.path)) not in seen
            and not source_files.repo_forbidden(real, forbidden)
        }
    )
    slow = [k for k in kids if k in core.GIT_SLOW]

    def look(repo: str) -> list[KeyCommit] | None:
        return _log(repo, key, timeout=SIBLING_TIMEOUT)

    asked = [k for k in kids if k not in slow]
    with ThreadPoolExecutor(max_workers=SIBLING_WORKERS) as pool:
        read = dict(zip(asked, pool.map(look, asked), strict=True))
    unread = sorted([*slow, *(r for r, found in read.items() if found is None and r in core.GIT_SLOW)])
    hits = sorted(
        ((max(c.when for c in found), r, found) for r, found in read.items() if found),
        key=lambda h: (-h[0], h[1]),
    )
    kept = hits[:SIBLING_REPOS]
    return Siblings(
        roots=tops,
        repos=[r for _, r, _ in kept],
        commits={r: found for _, r, found in kept},
        more=max(len(hits) - SIBLING_REPOS, 0),
        unread=unread,
    )


def sibling_block(found: Siblings) -> JsonObj:
    """The siblings as `consumers` and `prep` print them: {"roots", "repos": each {repo, commits: the newest
    SIBLING_COMMITS [{commit, subject}]}, "more"}."""
    return {
        "roots": found.roots,
        "repos": [
            {
                "repo": r,
                "commits": [{"commit": c.sha[:12], "subject": c.subject} for c in found.commits[r][:SIBLING_COMMITS]],
            }
            for r in found.repos
        ],
        "more": found.more,
    }


def _uncommitted(folder: str) -> dict[str, str]:
    """{file (absolute): its name in the folder} of each file changed or added since HEAD and not committed, staged or
    not; {} outside git."""
    tracked = core.git(folder, "diff", "--name-only", "--relative", "--no-renames", "HEAD", "--")
    added = core.git(folder, "ls-files", "--others", "--exclude-standard")
    names = {n for n in [*(tracked or "").split("\n"), *(added or "").split("\n")] if n.strip()}
    return {os.path.normpath(os.path.join(folder, n)): n for n in sorted(names)}


def _pull_requests(key: str) -> int | None:
    """The pull requests Jira's Development field counts for `key`, from one read-only `acli jira workitem view` of
    every field (the field's id differs per site: the custom field shaped like its summary is read); None with no acli,
    a failed view or no Development field. acli has no dev-status command: the count is all Jira gives."""
    acli = jira.acli_path()
    data, _ = jira.view_workitem(acli, key, "*all") if acli else (None, None)
    fields = data.get("fields") if isinstance(data, dict) else None
    counts = [
        int(a or b)
        for name, value in (fields.items() if isinstance(fields, dict) else ())
        if name.startswith("customfield_") and isinstance(value, str) and value.startswith("{")
        for a, b in _PR_COUNT.findall(value)
    ]
    return max(counts) if counts else None


def read(folders: Sequence[str], key: str, roots: Sequence[str] = (), dirty: bool = False) -> TicketChange:
    """What `key` changed in the `folders` (real paths) and the sibling repos under `roots` that name it, which join
    them. The uncommitted files are read with `dirty`, or for a key no commit names; Jira is asked only for a key no
    commit names in folders whose every history was read."""
    found_siblings = siblings(roots, key, folders) if key and roots else None
    joined = found_siblings.commits if found_siblings else {}  # each sibling repo that joins -> its commits
    every = [*folders, *joined]
    commits: list[KeyCommit] = []
    unread: list[str] = []
    for folder in folders if key else ():
        if (found := _log(folder, key)) is None:
            unread.append(folder)
        else:
            commits += found
    for repo_commits in joined.values():
        commits += repo_commits
    uncommitted: dict[str, str] = {}
    if dirty or (key and not commits):
        for folder in every:
            uncommitted |= _uncommitted(folder)
    prs = _pull_requests(key) if key and not commits and not unread else None
    return TicketChange(key, every, commits, unread, found_siblings, uncommitted, prs)


# a diff as _spans reads it, whatever the user's git config says (found by the code audit: with diff.mnemonicPrefix the
# file was `+++ w/...`, read as unchanged, and the change was narrowed to the wrong export)
_PLAIN_DIFF = ("--no-renames", "--unified=0", "--src-prefix=a/", "--dst-prefix=b/")


def _spans(diff: str, prefix: str) -> dict[str, list[tuple[int, int]]]:
    """{file relative to the folder: its changed new-side lines (first, count; count 0 a deletion after `first`)} of a
    `--unified=0` diff whose files are named from the top-level folder."""
    out: dict[str, list[tuple[int, int]]] = {}
    spans: list[tuple[int, int]] | None = None  # the current file's; None for one outside the folder
    old = new = 0  # the hunk's lines still to read: an added `++ x` line reads `+++ x`, and is no file's header
    for line in diff.split("\n"):
        if old > 0 or new > 0:
            old -= line.startswith(("-", " "))
            new -= line.startswith(("+", " "))
        elif line.startswith("+++ "):
            name = line[6:] if line.startswith("+++ b/") else ""
            spans = out.setdefault(name[len(prefix) :], []) if name.startswith(prefix) else None
        elif m := _HUNK.match(line):
            old, new = int(m.group(1) or 1), int(m.group(3) or 1)  # no count is one line
            if spans is not None:
                spans.append((int(m.group(2)), new))
    return out


def hunks(c: KeyCommit, rels: Sequence[str]) -> dict[str, list[tuple[int, int]]]:
    """{file relative to the folder: its changed new-side lines (first, count)} of one commit's diff of `rels`; a file
    git gave no plain hunk for (a merge's combined diff, a binary) is not in it."""
    diff = core.git(c.folder, "show", "--no-show-signature", *_PLAIN_DIFF, "--format=", c.sha, "--", *rels)
    return {f: spans for f, spans in _spans(diff or "", c.prefix).items() if spans}


def since(c: KeyCommit, rels: Sequence[str]) -> dict[str, list[tuple[int, int]]] | None:
    """{file relative to the folder: its lines changed since the commit, committed or not, against the file as it is
    now (first, count; count 0 a deletion after `first`)} of `rels`: a file unchanged is not in it, one changed in no
    line (its mode alone) has no span; None when git can't say."""
    diff = core.git(c.folder, "diff", *_PLAIN_DIFF, c.sha, "--", *rels)
    return None if diff is None else _spans(diff, c.prefix)


def text_at(c: KeyCommit, rel: str) -> str | None:
    """A file's text (relative to the folder) as the commit left it (`git show <sha>:<path>`), decoded as the source
    reader decodes a file; None when git can't give it or it is over source_files.MAX_FILE_BYTES."""
    out = core.git(c.folder, "show", "--no-show-signature", f"{c.sha}:{c.prefix}{rel}")
    raw = None if out is None else out.encode("utf-8", "surrogateescape")  # the bytes git gave
    return None if raw is None or len(raw) > source_files.MAX_FILE_BYTES else source_files.decode_source(raw)
