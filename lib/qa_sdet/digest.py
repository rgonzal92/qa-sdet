"""`qa-mem plugin-log export`: the plugin log as a Markdown digest, with the work-safe anonymizer applied to it."""

from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import core, diagnostics, plugin_log, run_folder, scrub, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from typing import Any


# ---------- Standard work-safe anonymizer (applied on export) ----------
_TECH_PREFIXES = {
    "TC",
    "IMP",  # a plan's impact_map ids
    "AC",
    "BUG",
    "HTTP",
    "HTTPS",
    "UTF",
    "ASCII",
    "SHA",
    "TLS",
    "SSL",
    "ISO",
    "PEP",
    "RFC",
    "CVE",
    "ECMA",
    "ERR",
    "EXIT",
    "UUID",
    "TICKET",
    "HOST",
    "SRC",
}
# the credential of a URL is masked before this runs (`[REDACTED]@`, the guard's `[masked]@`): it stays in the host part,
# which _replace_url cuts at its last `@`; any scheme (`postgres://`, `redis://`, `ssh://`), scrub's userinfo rule's
_URL_RE = re.compile(r"\b([a-z][a-z0-9+.-]{0,30}://)((?:\[[A-Za-z-]+\]@)?[^/\s'\"`)\]>]+)(/[^\s'\"`)\]>]*)?", re.I)
# not `\b`: `_` joins a key to a word (`PROJ-124_notes`), and the key is still the ticket's; a Jira project key may
# hold underscores (`MY_PROJ-12`, matching core.KEY_RE)
_JIRA_KEY_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9_]+)-(\d+)(?![A-Za-z0-9])", re.ASCII)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_HOME_RE = re.compile(r"/(?:home|Users)/[^/\s'\"`)\]>]+")
# a route or a file path, with the label text() put in front of it; its words are the app's (found live: 82 of a
# digest's 202 lines held real route words), so each becomes an alias: Anonymizer._path
_PATH_RE = re.compile(
    # `%+~` in a segment: a route's escaped space (`/zones/North%20Depot`); none of them before the path, where one
    # would hide the `/` a path starts at (`~/zones/new` is `~` and `/zones/new`); optional `?query` on bare routes
    r"(?<![A-Za-z0-9_:.<-])((?:<(?:project|plugin|home|src-\d+)>)?)"
    r"((?:[A-Za-z0-9_.-]+)?(?:/[A-Za-z0-9_.:#!%+~-]+)+(?:\?[^\s'\"`)\]>]+)?)"
)
_HOST_PORT_PATH_RE = re.compile(r"((?:<host-\d+>|localhost|127\.0\.0\.1|\[::1\]):\d+)(/[^\s'\"`)\]>]*)")
_COLON_PATH_RE = re.compile(
    r"((?:<email>|[A-Za-z][A-Za-z0-9_-]{0,24}):)(?!//)((?:/?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.:#!%+~-]+)+|/[A-Za-z0-9_.:#!%+~-]+)(?:\?[^\s'\"`)\]>]+)?)"
)
_SYS_DIRS = {"usr", "dev", "bin", "etc", "proc", "sys"}  # a path of the machine: kept whole (not /tmp/<a record>)
_KEEP_SEGS = {
    "qa-out",
    run_folder.DATA,
    "bugs",
    "evidence",
    "repro",
    "scratch",
    "init",
    ".playwright-cli",
    "api",
    "graphql",
}
_KEEP_SEGS |= {
    "runs",
    "tickets",
    "archive",
    "traces",
}  # qa-out/runs/<run-folder>, qa-out/tickets|archive/<KEY>-<slug>, qa-out/traces/<date>.md
_KEEP_SEGS |= {
    "plan.json",
    "REPORT.md",
    "INBOX.md",
    "JIRA.md",
    "jira-comment.txt",
    "plugin-log.jsonl",
    "history.jsonl",
    "releases.json",
}
_KEEP_SEGS |= {"review.json", "config.json", "qa-rules.md", "app.db", "#", "#!", ".active", ".active.progress"}
_PLUGIN_DIRS = ("hooks/", "agents/", "skills/", "references/", "bin/", "tests/", "lib/qa_sdet/")  # the plugin's own
_ALIAS_RE = re.compile(
    r"w\d+|\d+|TICKET-\d+(?:-TICKET-\d+)*"
)  # an alias, a number, masked ticket keys: nothing to hide
_RUN_FILE_RE = re.compile(rf"({run_folder.KINDS}|map|page|BUG|TC)-(.+?)((?:\.[A-Za-z0-9]{{1,5}})?)")
_DATED_RE = re.compile(r"(\d{4}-\d{2}-\d{2})-(.+)")  # a run folder: its date stays
# a ticket's folder, <KEY>-<slug> with its key masked: the key's alias stays, the slug (its Jira title) is one alias
_TICKET_DIR_RE = re.compile(r"(TICKET-\d+)-(.+)")
# a host no config names (found live: the source host, with the company's name): any name ending in a common suffix
_HOST_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_.@/<-])((?:[a-z0-9-]+\.)+(?:com|net|org|io|dev|app|cloud|internal|local|corp|lan|intranet|co|ai"
    r"|us|uk|de|eu|gov|edu|info|biz|tech))(?![A-Za-z0-9_-])"
)
# an IP address outside a URL (an error's `ECONNREFUSED 10.20.30.40:5432`, a command's): a host; each part at most 255,
# so a browser's version (131.0.6778.86) is none
_OCTET = r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"
_IP_RE = re.compile(rf"(?<![\w.])(?:{_OCTET}\.){{3}}{_OCTET}(?![\w]|\.\d)")
# a source file named alone (`ZoneDialog.tsx`): a component's name; the plugin's own files stay (Anonymizer._file)
_SRC_FILE_RE = re.compile(
    r"(?<![A-Za-z0-9_./<-])([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)\.(tsx|jsx|ts|js|vue|py|java|cs|go|rb|php|kt|html|css|scss)"
    r"\b(?![/.(])"
)
# the same words outside a path (found in an audit): a run file or a run id named alone holds its slug, a selector by
# attribute a test id
_BARE_RUN_RE = re.compile(rf"(?<![A-Za-z0-9_./<-])({run_folder.KINDS})-({run_folder.SLUG}?)(\.(?:jsonl?|md|log))\b")
_RUN_ID_RE = re.compile(r"\b(ticket|explore|locators|map)-([A-Za-z0-9_.-]+?)(-\d{8}-\d{4})\b")
_ATTR_RE = re.compile(r"\[([A-Za-z][\w-]*[~|^$*]?=)[^\]\n]*\]")
_LOCATOR_RE = re.compile(
    r"\b(getBy[A-Z]\w*|locator|frameLocator)\(((?:[^()]|\([^()]*\))*)\)"
)  # a test id, a name, an id
_ROLE_RE = re.compile(r"\s*['\"](\w+)['\"]\s*(,?)")
# the files whose strings are the plan, draft, spec and code-map lints' words: a lint nudge keeps those and no other
_LINT_SOURCES = (
    "hooks/posttooluse.py",
    "lib/qa_sdet/results.py",
    "lib/qa_sdet/impact_map.py",
    "lib/qa_sdet/plan_lint.py",
    "lib/qa_sdet/approvals.py",
    "lib/qa_sdet/audit.py",
    "lib/qa_sdet/workspace.py",
    "lib/qa_sdet/codemap.py",
)
_LINT_MARKS = {"host", "app", "email", "home", "query", "ref", "redacted"}  # what the anonymizer writes: <host-1>
_IDENT_RE = re.compile(r"[A-Za-z_$][\w$]*")
_LINT_WORDS: set[str] = set()


def _lint_words() -> set[str]:
    """Every word of the lint sources' string literals but their docstrings, lowercased: a lint's own wording."""
    if not _LINT_WORDS:
        import ast

        root = Path(__file__).resolve().parents[2]
        for rel in _LINT_SOURCES:
            if not (root / rel).is_file():  # a word less to keep only hides more
                continue
            tree = ast.parse((root / rel).read_text(encoding="utf-8"))
            docs = {
                id(n.body[0].value)
                for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef))
                and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)
            }  # fmt: skip
            for n in ast.walk(tree):
                if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
                    _LINT_WORDS.update(w.lower() for w in _IDENT_RE.findall(n.value))
        _LINT_WORDS.update(_LINT_MARKS)
    return _LINT_WORDS


_SNAPSHOT = "### Snapshot"  # playwright-cli's page snapshot: the page's own text, no quote marks around it
# Playwright names the element a call hit by its markup, its text with it (`<span>…</span> intercepts pointer events`),
# and playwright-cli's output the page's title: app text no quote marks (found in an audit)
_MARKUP_TEXT_RE = re.compile(r"(<[A-Za-z][^<>]*>)[^<>]+(?=</)")
_PAGE_TITLE_RE = re.compile(
    r"(Page Title:)[^\n]*?(?=\s+(?:- (?:Page URL:|Console:|Network:|Snapshot:|Events:|Error)|### )|$)"
)
# a run folder or a CSS selector by id or class named alone (found in an audit): its words are a route's or the app's
_DATED_BARE_RE = re.compile(r"(?<![A-Za-z0-9_.<-])(\d{4}-\d{2}-\d{2})-([A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*)")
# a ticket's folder named alone, or in a path text() leaves whole (`tickets/<KEY>-<slug>`: one slash, no extension)
_TICKET_DIR_BARE_RE = re.compile(r"(?<![A-Za-z0-9_.-])(TICKET-\d+)-([a-z0-9][a-z0-9-]*)")
_CSS_RE = re.compile(r"(?<![\w&#./<)\]-])([#.])([A-Za-z][\w-]*)(?![\w(-])")  # never a call: .nth(1)
# a file type named alone (`the .json files`) is no class: kept
_FILE_TYPES = frozenset(
    "json jsonl md txt log png jpg jpeg gif svg pdf csv yml yaml toml ini env xml html htm css scss js jsx ts tsx mjs "
    "cjs vue py sh java cs go rb php kt sql db zip gz".split()
)
_MCP_RE = re.compile(r"\bmcp__([A-Za-z0-9-]+(?:_[A-Za-z0-9-]+)*?)__(?=[A-Za-z0-9])")  # the server: a name of the user's
# the host or URL a guard denial refused (hooks/guard.py: `… to non-allowlisted host: <word> (allowed: …)`): a command's word
_REFUSED_RE = re.compile(r"(non-allowlisted (?:host|URL): )(\S+?)(?=[;,]? \(allowed:|;|$)")
# a slug holds its page's route words: given to a command, or named by dispatch's refusal (`(page <slug>)`); once named,
# a quoted spelling of it elsewhere is masked too (the refusal's teardown command quotes it), never a bare word: a slug
# may be a word of the plugin's own (`marker`)
_SLUG_NAMED_RE = re.compile(rf"((?<!\S)--slug[ =]['\"]?|\(page )({run_folder.SLUG})")
# What a command may show (Anonymizer.command): a keep-list, since every block-list of shapes missed the next shape
# (found in an audit: a `type` value, a `hasText` filter, a bug's symptom, search words, a page's name).
_CMD_TOKEN_RE = re.compile(r"""'(?:[^'\\]|\\.)*(?:'|$)|"(?:[^"\\]|\\.)*(?:"|$)|\s+|[;&|<>()]+|[^\s;&|<>()'"]+""")
_CMD_SAFE_RE = re.compile(
    r"-[A-Za-z0-9]{1,3}"  # a short flag or a cluster (-rn), never -eText; a long one: _safe_word
    r"|\d+(?:[.,:x]\d+)*%?"  # a number
    r"|f?\d*e\d+"  # a ref from a snapshot
    r"|[0-9a-f]{8,40}"  # a hash
    r"|[A-Z][A-Z0-9_]*-\d+"  # a ticket key, a case id: text() masks the first
    r"|\S*/\S*|<[\w-]+>"  # a path, a route, a URL, a placeholder: text() masks their words
)
_CMD_WORDS = frozenset(
    "playwright-cli qa-mem acli git gh grep egrep fgrep rg sed awk jq head tail cut sort uniq wc tr cat ls echo date "
    "sleep python python3 node npx curl cd rm cp mv mkdir touch find xargs test timeout env command printf tee diff "
    "stat sqlite3 bash sh for do done if then else fi while in true false "
    "jira workitem view search create comment list link auth status summary description fields key type project "
    "pass fail blocked skipped completed incomplete open filed fixed invalid regressed confirmed suspected critical "
    "high medium low get post put patch delete options qa error warning "
    "tab enter escape backspace space home end pageup pagedown arrowup arrowdown arrowleft arrowright control shift "
    "alt meta "
    "raw jql limit paginate body-file description-file yes headed help version color include quiet verbose "
    "recursive output format file line-number ignore-case only-matching max-count".split()
)
# a locator's own calls, by name: free text shaped like a call (`Depot(north)`) is no locator
_CALL_NAME = (
    r"(?:getBy(?:Role|Text|Label|Placeholder|AltText|Title|TestId)|locator|frameLocator|contentFrame|filter|nth"
    r"|first|last|and|or)"
)
_CALL = rf"{_CALL_NAME}\((?:[^()]|\([^()]*\))*\)"
_CHAIN_RE = re.compile(rf"(?:page\.)?{_CALL}(?:\.{_CALL})*")  # page.getByRole('row').filter({…}).nth(1)
_CHAIN_CALL_RE = re.compile(rf"({_CALL_NAME})\(((?:[^()]|\([^()]*\))*)\)")
_vocab: frozenset[str] | None = None


def _safe_word(w, vocab):
    """Whether a word of a command says nothing of the app: a flag, a number, a ref, a path (masked later), a word of
    the plugin's own, or such words joined (Control+a, key,status)."""
    if w.startswith("--"):  # a long flag: one of the plugin's or of a common tool, by its name or its parts
        return w[2:] in vocab or all(x in vocab for x in w[2:].split("-"))
    return bool(
        _CMD_SAFE_RE.fullmatch(w)
        or w in _KEEP_SEGS
        or (w.strip() == w != "" and all(len(x) < 2 or x.lower() in vocab for x in re.split(r"[+,]", w)))
    )


def _command_words():
    """The words a command may show as they are: _CMD_WORDS and the words of the command table."""
    global _vocab  # noqa: PLW0603 - read once per export
    if _vocab is None:
        from . import usage  # below this module

        table = " ".join([*usage.COMMANDS, *usage.COMMANDS.values()]).lower()
        _vocab = _CMD_WORDS | frozenset(re.findall(r"[a-z][a-z0-9-]*", table))
    return _vocab


_PW_EVAL_RE = re.compile(
    r"(playwright-cli(?:\s+-s=\S+)?(?:\s+--raw)?\s+eval)\s+(?:'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|[^;&|\n]+)"
)


class Anonymizer:
    """Deterministic per-export work-safe anonymizer: aliases hosts, Jira keys, paths, emails and CLI inputs while
    keeping Playwright verbs, qa-mem commands, error types and readable user notes. A word of a route, a source path, a
    run folder or a slug becomes an alias (`w1`, `w2`…, the same word the same alias in one export), so shapes still
    compare; a locator keeps its kind and loses its argument. Free words of a note stay: the digest's header says so."""

    def __init__(self, project=None, cfg=None):
        cfg = cfg if isinstance(cfg, dict) else core.config()
        self._hosts = {}
        self._host_n = 0
        self._tickets = {}
        self._ticket_n = 0
        # the user's own project keys: a key that reads as a tech token (API-123, ES-5) is still their ticket
        self._keys = {str(cfg.get(k) or "").strip().upper() for k in ("jiraKeyPrefix", "jiraProject")} - {""}
        self._app = ""
        self._paths = []
        self._beside: tuple[str, ...] = ()
        self._words = {}
        self._own = None  # the plugin's file names, read when the first source file name shows up

        # Configured hosts (stable ordering: ssoHost -> <sso-host>, qaBaseUrl + allowedHosts -> <host-1>..)
        sso = self._bare_host(cfg.get("ssoHost"))
        if sso and sso not in core.LOOPBACK:
            self._hosts[sso] = "<sso-host>"
        base_host = self._bare_host(cfg.get("qaBaseUrl"))
        if base_host:
            self._alias_host(base_host)
        for h in cfg.get("allowedHosts") if isinstance(cfg.get("allowedHosts"), list) else ():
            bh = self._bare_host(h)
            if bh:
                self._alias_host(bh)

        app = str(cfg.get("app") or "").strip()
        if len(app) >= 3 and app.lower() != "default":
            self._app = app

        # Longest paths first so nested folders replace before parent folders
        raw_paths = []
        if project:
            for p in {str(project), str(Path(project).resolve())}:
                if p and p != "/":
                    raw_paths.append((p.rstrip("/"), "<project>"))
        raw_paths.append((str(plugin_log.PLUGIN_ROOT).rstrip("/"), "<plugin>"))
        for idx, sp in enumerate(cfg.get("sourcePaths") if isinstance(cfg.get("sourcePaths"), list) else (), 1):
            s = str(sp or "").strip().rstrip("/")
            if s:
                raw_paths.append((s, f"<src-{idx}>"))
                try:
                    rp = str(Path(s).expanduser().resolve()).rstrip("/")
                    if rp != s:
                        raw_paths.append((rp, f"<src-{idx}>"))
                except OSError:
                    pass
        home = str(Path.home()).rstrip("/")
        if home and home != "/":
            raw_paths.append((home, "<home>"))
        self._paths = sorted(raw_paths, key=lambda kv: len(kv[0]), reverse=True)
        # the folders the project and its source sit in: a sibling there is the user's, even under /usr
        self._beside = tuple(
            {p.rpartition("/")[0] + "/" for p, label in raw_paths if label not in ("<plugin>", "<home>")}
        )

    @staticmethod
    def _bare_host(raw):
        s = str(raw or "").strip().lower()
        if not s:
            return ""
        try:
            # not a vulnerability (S5332): a scheme added only to parse a bare host; nothing is fetched
            u = urlsplit(s if "://" in s else "http://" + s)  # NOSONAR
            return (u.hostname or "").rstrip(".").removeprefix("*.")
        except ValueError:
            return ""

    def _alias_host(self, host):
        h = host.lower().rstrip(".")
        if not h or h in core.LOOPBACK:
            return h
        if h not in self._hosts:
            self._host_n += 1
            self._hosts[h] = f"<host-{self._host_n}>"
        return self._hosts[h]

    def _alias_ticket(self, match):
        prefix, full = match.group(1).upper(), match.group(0).upper()  # `proj-123` is PROJ-123's alias
        if prefix in _TECH_PREFIXES and prefix not in self._keys:
            return match.group(0)
        if full not in self._tickets:
            self._ticket_n += 1
            self._tickets[full] = f"TICKET-{self._ticket_n}"
        return self._tickets[full]

    def _replace_url(self, match):
        scheme, netloc, tail = match.group(1), match.group(2), match.group(3) or ""
        host_part = netloc.rpartition("@")[2]
        host, colon, port = host_part.partition(":")
        alias = self._alias_host(host)
        net = f"{alias}{colon}{port}" if alias in core.LOOPBACK else alias
        if not tail:
            return f"{scheme}{net}"
        path_part, q_sep, _query = tail.partition("?")
        frag_part = ""
        if "#" in path_part:
            path_part, _, frag_part = path_part.partition("#")
        norm_p = self._path(path_part) or "/"
        if frag_part.startswith(("/", "!/")):
            bang = "!" if frag_part.startswith("!/") else ""
            norm_p += f"#{bang}{self._path(frag_part[len(bang) :].split('?')[0])}"
        return f"{scheme}{net}{norm_p}" + ("?<query>" if q_sep else "")

    def _word(self, w):
        """The alias of one word of the app (case ignored); what holds none (_ALIAS_RE) stays."""
        if _ALIAS_RE.fullmatch(w):
            return w
        return self._words.setdefault(w.lower(), f"w{len(self._words) + 1}")

    def _seg(self, seg):
        """One segment of a path: a name of the plugin's stays, a run file keeps its kind and its extension, a run
        folder its date."""
        if seg in _KEEP_SEGS or seg.startswith(("qa-", ":", "<")) or re.fullmatch(r"v\d+", seg):
            return seg
        if m := _DATED_RE.fullmatch(seg) or _TICKET_DIR_RE.fullmatch(seg):
            return f"{m.group(1)}-{self._word(m.group(2))}"
        if m := _RUN_FILE_RE.fullmatch(seg):
            return f"{m.group(1)}-{self._word(m.group(2))}{m.group(3)}"
        stem, _, ext = seg.rpartition(".")  # a file type stays; any other last part is a word (`john.smith`)
        return f"{self._word(stem)}.{ext}" if stem and ext.lower() in _FILE_TYPES else self._word(seg)

    def _path(self, path, label=""):
        """A route or a file path with its ids masked, its words aliased and any bare query masked; the plugin's and
        the machine's kept."""
        path_only, q_sep, _q = path.partition("?")
        segs, rel = core.mask_ids(path_only).split("/")[1:], not path_only.startswith("/")
        if label == "<plugin>" or (
            not label and segs[:1] and segs[0] in _SYS_DIRS and not path_only.startswith(self._beside)
        ):
            return path_only + ("?<query>" if q_sep else "")
        if (
            rel
            and not q_sep
            and (  # `src/zones/Zone.tsx` is a source path; `PASS/FAIL`, `and/or`, `3/4` and the plugin's files are not
                path_only.startswith(_PLUGIN_DIRS)
                or not re.search(r"[A-Za-z]", "".join(path_only.split("/")[:-1]))
                or (path_only.count("/") < 2 and not re.search(r"\.[A-Za-z0-9]{1,5}$", path_only))
            )
        ):
            return path
        return "".join("/" + self._seg(x) for x in segs)[rel:] + ("?<query>" if q_sep else "")

    def _file(self, m):
        if self._own is None:
            self._own = {f.name for d in ("lib", "hooks", "tests") for f in (plugin_log.PLUGIN_ROOT / d).rglob("*.py")}
        if m.group(0) in self._own:
            return m.group(0)
        return ".".join(self._word(x) for x in m.group(1).split(".")) + f".{m.group(2)}"

    def _locator(self, m):
        role = _ROLE_RE.match(m.group(2)) if m.group(1) == "getByRole" else None
        return (
            f"{m.group(1)}('{role.group(1)}'{', <redacted>' if role.group(2) else ''})"
            if role
            else f"{m.group(1)}('<redacted>')"
        )

    def name(self, s):
        """A run folder's name or a slug: its date and masked ticket keys stay, its words (a route's) do not."""
        out = self.text(s)
        m = _DATED_RE.fullmatch(out) or _TICKET_DIR_RE.fullmatch(out)
        return f"{m.group(1)}-{self._word(m.group(2))}" if m else self._word(out) if out else ""

    def excerpt(self, s):
        """What a failed call printed: text(), and nothing it quotes (a record's name, a typed value: from its first
        quote to the last of its kind on the line, diagnostics.QUOTED_RE) or snapshots (all after `### Snapshot`)."""
        out, snap, _ = self.text(s).partition(_SNAPSHOT)
        out = _PAGE_TITLE_RE.sub(r"\1 <redacted>", _MARKUP_TEXT_RE.sub(r"\1<redacted>", out))
        return diagnostics.QUOTED_RE.sub("'<redacted>'", out) + (f"{snap} <redacted>" if snap else "")

    def lint(self, s):
        """A lint's note: text(), then every word that isn't the lints' own (_lint_words) aliased, so what it quotes
        from the file (a component's or a store's name) is hidden; numbers and kept ids (IMP-1, TC-2) stay."""
        keep = _lint_words()

        def one(m):
            w = m.group()
            after = m.string[m.end() : m.end() + 2]
            if w.lower() in keep or _ALIAS_RE.fullmatch(w) or (w in _TECH_PREFIXES and after[:1] == "-"):
                return w
            return self._word(w)

        return _IDENT_RE.sub(one, self.text(s))

    def agent(self, who):
        """An agent type: the plugin's (`qa-explorer`) and `main` as they are, the user's own agent's as an alias."""
        who = str(who)
        return who if who in ("main", "?") or who.startswith("qa-") else self._word(who)

    def route(self, r):
        if not r:
            return ""
        return self.text(core.norm_route(r))

    def text(self, s):
        """Work-safe anonymization of prose, errors, run names, and user notes."""
        out = plugin_log.scrub_text(s, cap_len=0)
        if not out:
            return ""
        out = _URL_RE.sub(self._replace_url, out)
        out = _EMAIL_RE.sub("<email>", out)
        for raw_p, label in self._paths:  # the folder itself, never the start of a sibling's name (`traffic-ui-admin`)
            if raw_p in out:
                # a label holds no `\`; a `.` goes on a name only before more of it (`traffic-ui.old`)
                out = re.sub(rf"{re.escape(raw_p)}(?![A-Za-z0-9_-]|\.[A-Za-z0-9_-])", label, out)
        out = _HOME_RE.sub("<home>", out)
        # Known bare hosts (longest first so api.acme.internal replaces before acme.internal)
        for host, alias in sorted(self._hosts.items(), key=lambda kv: len(kv[0]), reverse=True):
            out = re.sub(rf"(?i)(?<![A-Za-z0-9_.-]){re.escape(host)}(?![A-Za-z0-9_.-])", alias, out)
        out = _JIRA_KEY_RE.sub(self._alias_ticket, out)
        for key in self._keys:  # the user's own project's key as a branch or a note spells it: `proj-123`
            out = re.sub(rf"(?i)(?<![A-Za-z0-9])({re.escape(key)})-(\d+)(?![A-Za-z0-9])", self._alias_ticket, out)
        if self._app:
            out = re.sub(rf"(?i)\b{re.escape(self._app)}\b", "<app>", out)
        out = _HOST_RE.sub(lambda m: self._alias_host(m.group(1)), out)
        out = _IP_RE.sub(lambda m: self._alias_host(m.group(0)), out)
        out = _LOCATOR_RE.sub(self._locator, out)
        slugs = {m.group(2) for m in _SLUG_NAMED_RE.finditer(out)}
        out = _SLUG_NAMED_RE.sub(lambda m: m.group(1) + self._word(m.group(2)), out)
        for slug in slugs:
            out = re.sub(rf"'{re.escape(slug)}'", f"'{self._word(slug)}'", out)
        out = _HOST_PORT_PATH_RE.sub(lambda m: m.group(1) + self._path(m.group(2)), out)
        out = _COLON_PATH_RE.sub(lambda m: m.group(1) + self._path(m.group(2)), out)
        out = _PATH_RE.sub(lambda m: m.group(1) + self._path(m.group(2), m.group(1)), out)
        for named in (_BARE_RUN_RE, _RUN_ID_RE):
            out = named.sub(lambda m: f"{m.group(1)}-{self._word(m.group(2))}{m.group(3)}", out)
        for named in (_DATED_BARE_RE, _TICKET_DIR_BARE_RE):
            out = named.sub(lambda m: f"{m.group(1)}-{self._word(m.group(2))}", out)
        out = _MCP_RE.sub(lambda m: f"mcp__{self._word(m.group(1))}__", out)
        out = _ATTR_RE.sub(r"[\1<redacted>]", _SRC_FILE_RE.sub(self._file, out))
        return _CSS_RE.sub(
            lambda m: (
                m.group(0)
                if m.group(0) in _KEEP_SEGS or (m.group(1) == "." and m.group(2) in _FILE_TYPES)
                else m.group(1) + self._word(m.group(2))
            ),
            out,
        )

    def reason(self, r):
        """A guard's deny reason: text(), and the host or URL it refused as the call's command shows it (found in an
        audit: a bare host, `payroll-db`, stayed whole there while the same call's command aliased it)."""

        def word(m):  # a URL is text()'s: aliased twice, its `<host-n>` would read as a host of its own
            return m.group(0) if "://" in m.group(2) else m.group(1) + self.command(m.group(2))

        return self.text(_REFUSED_RE.sub(word, plugin_log.scrub_text(r, 0)))

    def blocker(self, w):
        """What kept a call from approval: a shape of the guard's own (`a brace expansion`) as it is, a program's name
        as a command's word (found in an audit: `acmectl` stayed whole where the same call's command aliased it)."""
        return self.text(w) if " " in str(w) else self.command(w)

    def _cmd_word(self, w, vocab):
        """One unquoted word of a command: itself when it is known to be safe, else its alias."""
        name, eq, value = w.partition("=")
        if eq:  # --flag=value, NAME=value
            return self._cmd_word(name, vocab) + eq + (self._cmd_word(value, vocab) if value else "")
        if re.fullmatch(r"\d[\d.,:x]*%?", w) and re.search(r"\d{4}", w):
            return "<n>"  # a long number may be a ticket's, a record's, a phone's: the plugin's own are short
        if re.fullmatch(r"\d+(?:/\d+)+", w) and sum(c.isdigit() for c in w) >= 4:
            return "<n>"  # slash-separated date or phone/code (12/31/1985, 555/1234)
        if w.startswith("--") and not _safe_word(w, vocab):
            return "--" + self._word(w[2:])
        # what a `./` or `../` path names, its words aliased too: a sibling repo's name (found in an audit)
        below = re.sub(r"^(?:\.\.?/)+", "", w)
        if "/" in w and "://" not in w and not w.startswith(("/", "~", "<")) and not below.startswith(_PLUGIN_DIRS):
            # a relative path: text() leaves a short one alone (`and/or`), and here it may be `<folder>/<record>`
            keep = lambda x: not x or x in (".", "..") or _safe_word(x, vocab)
            return "/".join(x if keep(x) else self._seg(x) for x in w.split("/"))
        return w if _safe_word(w, vocab) else self._word(w)

    def _chain(self, s):
        """A locator as a shape: its calls stay, with a role and a number; every other argument goes."""

        def call(m):
            name, args = m.group(1), m.group(2)
            if not args.strip() or re.fullmatch(r"\s*\d+\s*", args):
                return m.group(0)
            role = _ROLE_RE.match(args) if name == "getByRole" else None
            if role:
                return f"{name}('{role.group(1)}'{', <redacted>' if role.group(2) else ''})"
            return f"{name}('<redacted>')"

        return _CHAIN_CALL_RE.sub(call, s)

    def command(self, cmd):
        """Anonymize a Bash/CLI command. A word stays only when it is known to be safe: a tool, a verb, a flag, a path
        or a locator as a shape, a ref, a number under four digits, a word of the plugin's own (_command_words). Any
        other word becomes an alias, a longer number `<n>`, any other quoted text '<redacted>'."""
        out = plugin_log.scrub_text(cmd, cap_len=0)
        if not out:
            return ""
        vocab, parts, verb_next = _command_words(), [], False
        for tok in _CMD_TOKEN_RE.findall(_PW_EVAL_RE.sub(r"\1 '<redacted>'", out)):
            if tok[0] in "'\"":
                inner = tok[1:-1] if len(tok) > 1 and tok[-1] == tok[0] else None  # None: the log cut the call here
                if inner is not None and _CHAIN_RE.fullmatch(inner):
                    tok = tok[0] + self._chain(inner) + tok[0]
                elif inner and not re.search(r"\s", inner) and ("/" in inner or _safe_word(inner, vocab)):
                    tok = tok[0] + self._cmd_word(inner, vocab) + tok[0]  # a path or a safe word in quotes
                else:
                    tok = "'<redacted>'"
            elif not tok.isspace() and tok[0] not in ";&|<>()":
                verb = verb_next and re.fullmatch(r"[a-z][a-z-]+", tok)  # playwright-cli's verb: no list to keep
                verb_next = tok == "playwright-cli" or (verb_next and tok.startswith("-"))
                tok = tok if verb else self._cmd_word(tok, vocab)
            parts.append(tok)
        return self.text("".join(parts))


def _next_digest_path(home, day):
    for n in range(1, 1000):
        p = Path(home) / (f"plugin-digest-{day}.md" if n == 1 else f"plugin-digest-{day}-{n}.md")
        try:
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            os.close(fd)
            return p
        except FileExistsError:
            continue
    raise core.BadInput(f"too many digest files for {day}")


SAMPLES = 3  # distinct examples a group shows
NOTICE_FIELDS = ("step", "part", "file", "source", "error_type", "status", "killed", "reached", "left")
VERB_RE = re.compile(r"[a-z][a-z:-]*")  # a verb of the call trace (workspace.verb_totals): never an argument


def _group_counts(rows, key_fn, sample_fn):
    """[(key, count)] most frequent first, and each key's first SAMPLES distinct non-empty samples."""
    counts, samples = Counter(), defaultdict(list)
    for ev in rows:
        k = key_fn(ev)
        counts[k] += 1
        s = sample_fn(ev)
        if s and s not in samples[k] and len(samples[k]) < SAMPLES:
            samples[k].append(s)
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])), samples


def _section(title, rows, key_fn, sample_fn, tail=" — {}", sep="; "):
    """`### title` and a line per group of rows, most frequent first, its samples joined into `tail`."""
    ranked, samples = _group_counts(rows, key_fn, sample_fn)
    lines = [f"### {title}"]
    for k, cnt in ranked:
        lines.append(f"- {k} (×{cnt})" + (tail.format(sep.join(samples[k])) if samples[k] else ""))
    return "\n".join(lines)


def _nudge_detail(e, anon):
    """A nudge's detail; a stuck call's (logs before 0.35: no stuck or slow_call nudge since) is its verb and first
    argument: a command's words."""
    if e.get("kind") == "slow_call":  # posttooluse.slow_word: a program, or a shape of the guard's
        return anon.blocker(e.get("detail", ""))
    if e.get("kind") == "stuck":
        return anon.command(f"playwright-cli {e.get('detail', '')}").removeprefix("playwright-cli ")
    if e.get("kind") in ("file_lint", "code_map_lint"):  # it quotes the file: only its own words stay
        return anon.lint(e.get("detail", ""))
    return anon.text(e.get("detail", ""))


def _nudge_key(e, anon):
    """[agent] `kind`, a lint nudge with its file's kind (`file_lint/draft`): one group per kind of file."""
    kind = str(e.get("kind", "?")) + (f"/{anon.text(str(e['file_kind']))}" if e.get("file_kind") else "")
    return f"[{anon.agent(e.get('agent', '?'))}] `{kind}`" + (f" ({e['trigger']})" if e.get("trigger") else "")


def _tool_key(e, anon):
    """[agent] and the failed call's shape (diagnostics.norm_tool_cmd: its refs as <ref>), or a Write or Edit's file."""
    who = f"[{anon.agent(e.get('agent', 'main'))}]"
    if e.get("cmd") or not e.get("tool"):
        return f"{who} `{anon.command(diagnostics.norm_tool_cmd(e.get('cmd', '')))}`"
    return f"{who} {anon.text(str(e['tool']))} `{anon.text(str(e.get('file') or ''))}`"


def _notice_sample(e, anon):
    """What a notice says, anonymized: its counts, its fields (NOTICE_FIELDS), its detail or items."""
    if e.get("kind") == "cases_held":
        return f"given={e.get('given', 0)} held={e.get('held', 0)} ({anon.name(str(e.get('slug') or '-'))})"
    said = [f"{k}={anon.text(str(e[k]))}" for k in NOTICE_FIELDS if e.get(k) not in (None, "")]
    items = [diagnostics.norm_bounce_item(x) for x in (e.get("items") or [])[:2]]
    what = e.get("detail") or "; ".join(items) or " ".join(str(e[k]) for k in ("hash", "route") if e.get(k))
    return " ".join([*said, anon.excerpt(what)] if what else said)[:160]


def _bounce_rows(rows):
    """A row per item of each stop_bounce (normalized: diagnostics.norm_bounce_item), so each cause counts on its own."""
    return [
        {"agent": e.get("agent", "?"), "kind": e.get("kind", "bounce"), "item": diagnostics.norm_bounce_item(x),
         "run": e.get("run", "")}
        for e in rows
        for x in (e.get("items") or [""])
    ]  # fmt: skip


def _cli_name(e, anon):
    """A failed `qa-mem` call's command: a name of the command table as it is, any other (an unknown command's first
    word, as typed: a route, a URL, a ticket key) anonymized."""
    from . import usage  # here: below digest in the module map

    cmd = str(e.get("cmd", "?"))
    return cmd if cmd in usage.COMMANDS else anon.command(cmd)


def _friction_sections(by_type, anon, shadowed=0):
    """Recurring Friction & Failures: one section per kind of automatic event that has entries. `shadowed`: the
    tool_fail events left out of by_type for mirroring a cli_error (diagnostics.dedup_tool_fails)."""
    hooks, denials, bounces = by_type["hook_error"], by_type["denial"], by_type["stop_bounce"]
    cli, nudges, fails, notices = by_type["cli_error"], by_type["nudge"], by_type["tool_fail"], by_type["notice"]
    holds = by_type["hold"]
    mirrored = f"; {shadowed} that mirrored a CLI error left out" if shadowed else ""
    call = lambda e: f"`{anon.command(e.get('call', ''))}`" if e.get("call") else ""
    sections = [
        hooks and _section(f"Hook & Ingest Errors ({len(hooks)})", hooks,
                           lambda e: f"`{e.get('hook', '?')}: {e.get('error_type', '?')}`",
                           lambda e: anon.text(e.get("detail", ""))),
        denials and _section(f"Guard & Auto-Mode Denials ({len(denials)})", denials,
                             lambda e: f"[{e.get('layer', 'guard')}/{anon.agent(e.get('agent', 'main'))}] {anon.reason(e.get('reason', ''))}",
                             call, " — e.g. {}"),
        holds and _section(f"Guard Holds: the user was asked ({len(holds)})", holds,
                           lambda e: f"[{anon.agent(e.get('agent', 'main'))}] {anon.reason(e.get('held', ''))}",
                           call, " — e.g. {}"),
        bounces and _section(f"Stop-Hook Bounces & Parked Files ({len(bounces)})", _bounce_rows(bounces),
                             lambda e: f"[{anon.agent(e['agent'])}] {e['kind']}: {anon.excerpt(e['item'])}",
                             lambda e: f"`{anon.name(e['run'])}`" if e["run"] else "", " (run {})", ", "),
        cli and _section(f"CLI Errors (`qa-mem`) ({len(cli)})", cli,
                         lambda e: f"`qa-mem {_cli_name(e, anon)}` exit {e.get('exit_code', '?')}",
                         lambda e: anon.excerpt(e.get("reason", ""))),  # what it printed: a selector, a typed value
        nudges and _section(f"Agent Nudges ({len(nudges)})", nudges, lambda e: _nudge_key(e, anon),
                            lambda e: _nudge_detail(e, anon)),
        (fails or shadowed) and _section(f"Failed Tool Calls ({len(fails)}{mirrored})", fails,
                                         lambda e: _tool_key(e, anon), lambda e: anon.excerpt(e.get("error", ""))),
        notices and _section(f"Notices ({len(notices)})", notices, lambda e: f"`{e.get('kind', '?')}`",
                             lambda e: _notice_sample(e, anon)),
    ]  # fmt: skip
    sections = [s for s in sections if s]
    return ["", "## Recurring Friction & Failures", "\n\n".join(sections) or "- No friction or failure events in this window."]  # fmt: skip


def _run_stats(runs):
    """The Run Health Summary's lines on outcomes, stop reasons, builds, averages and hosts."""
    statuses = Counter(str(r.get("status") or "UNKNOWN") for r in runs)
    stops = Counter(str(r.get("stop_reason") or "none") for r in runs)
    bscopes = Counter(str(r.get("block_scope")) for r in runs if r.get("block_scope"))
    build_runs = [
        r
        for r in runs
        if isinstance(r.get("build_known"), bool)
        and r.get("mode") != "map"
        and r.get("status") != "MISSING"
        and not r.get("missing_run_file")
    ]  # code maps and missing run files read no build
    known = sum(1 for r in build_runs if r["build_known"])
    turns = [int(r["turns"]) for r in runs if isinstance(r.get("turns"), int)]
    durs = [int(r["duration_s"]) for r in runs if isinstance(r.get("duration_s"), int)]
    hosts = Counter(str(r.get("host") or "claude-code") for r in runs)
    scope = f" (`block_scope`: {', '.join(f'{k}={v}' for k, v in bscopes.most_common())})" if bscopes else ""
    no_build = "code-map runs only" if all(r.get("mode") == "map" for r in runs) else "no run files with build data"
    return [
        "- **Outcomes:** " + ", ".join(f"{k}: {v}" for k, v in statuses.most_common()) + scope,
        "- **Stop reasons:** " + ", ".join(f"`{k}`: {v}" for k, v in stops.most_common()),
        f"- **Build detection:** {known}/{len(build_runs)} known ({len(build_runs) - known} `unknown`)"
        if build_runs
        else f"- **Build detection:** n/a ({no_build})",
        f"- **Stats:** avg turns {f'{sum(turns) / len(turns):.1f}' if turns else 'n/a'}, avg duration "
        f"{f'{sum(durs) / len(durs):.0f}s' if durs else 'n/a'}, bugs found {sum(int(r.get('bugs_found') or 0) for r in runs)}, "
        f"runs with `audit-bugs` issues {sum(1 for r in runs if r.get('mode') != 'map' and int(r.get('audit_issues') or 0) > 0)}, "
        f"missing run files {sum(1 for r in runs if r.get('missing_run_file'))}",
        *(["- **Hosts:** " + ", ".join(f"{h} {n}" for h, n in sorted(hosts.items()))] if "pi" in hosts else []),
    ]


def _trace_summary(traced, anon):
    """Where the traced runs' time went (workspace.trace_totals): calls, waits, denials, the slowest verbs."""
    tot = lambda k: sum(r.get(k) or 0 for r in traced if isinstance(r.get(k), (int, float)))
    by = lambda k: sum((Counter(r[k]) for r in traced if isinstance(r.get(k), dict)), Counter())
    words = lambda c: ", ".join(f"`{anon.blocker(w)[:40]}` {n}" for w, n in c.most_common(10))
    lines = [
        f"- **Calls:** {tot('calls')} in {len(traced)} runs: {tot('approved')} approved "
        f"({tot('approved_s'):.0f}s), {tot('unapproved')} unapproved ({tot('unapproved_s'):.0f}s), "
        f"{tot('denied')} denied; model {tot('model_s'):.0f}s"
    ]
    if blockers := by("blockers"):
        lines.append(f"- **Unapproved by:** {words(blockers)}")
    if denials := by("denials"):
        lines.append(f"- **Denied by:** {words(denials)}")
    verbs = [(v, s) for v, s in diagnostics.verb_totals(traced).items() if VERB_RE.fullmatch(v)][:5]
    if verbs:
        lines.append(
            "- **Slowest verbs:** "
            + ", ".join(f"`{v}` {s['n']} calls {s['s']:.0f}s" + (f" ({s['fail']} failed)" if s["fail"] else "") for v, s in verbs)
        )  # fmt: skip
    return lines + _browser_output(traced)


SNAPSHOT_LABELS = {"inline": "inline", "file": "to a file", "depth": "with --depth", "scoped": "scoped"}


def _browser_output(traced):
    """One line on what filled the explorers' prompts (workspace.browser_totals), none for runs from before it: fixed
    labels and numbers only."""
    n = lambda v: v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0
    snaps = [r["snapshots"] for r in traced if isinstance(r.get("snapshots"), dict)]
    sn = {k: sum(n(x.get(k)) for x in snaps) for k in workspace.SNAPSHOT_MODES}
    total, most = sum(n(r.get("pw_bytes")) for r in traced), max((n(r.get("pw_max_bytes")) for r in traced), default=0)
    images = sum(n(r.get("image_reads")) for r in traced)
    parts = []
    if shown := [f"{sn[k]} {label}" for k, label in SNAPSHOT_LABELS.items() if sn[k]]:
        parts.append("snapshots " + ", ".join(shown) + (f" ({sn['boxes']} with boxes)" if sn["boxes"] else ""))
    if total:
        parts.append(f"{total:,} bytes printed by browser calls, the largest {most:,}")
    if images:
        parts.append(f"{images} image reads")
    return ["- **Browser output:** " + "; ".join(parts)] if parts else []


def _notable_runs(runs, anon):
    notable = [
        r
        for r in runs
        if r.get("status") != "COMPLETED"
        or r.get("missing_run_file")
        or int(r.get("turns") or 0) >= 35
        or int(r.get("audit_issues") or 0) > 0
    ]
    if not notable:
        return []
    lines = [
        "",
        "| Run | Route | Status | Stop | Turns | Dur | Bugs | Audit |",
        "|---|---|---|---|---:|---:|---:|---:|",
    ]
    for r in notable[:15]:
        lines.append(
            f"| `{anon.name(r.get('run') or '?')}` | `{anon.route(r.get('route') or '') or '?'}` "
            f"| {r.get('status', '?')} | `{r.get('stop_reason') or '-'}` "
            f"| {r.get('turns', '-')} | {r.get('duration_s', '-')}s "
            f"| {r.get('bugs_found', 0)} | {r.get('audit_issues', 0)} |"
        )
    return lines


def _run_health(runs, anon):
    """Run Health Summary: the runs in a table, then what slowed them."""
    lines = ["", f"## Run Health Summary ({len(runs)} runs)"]
    if not runs:
        return [*lines, "- No completed run summaries in this window."]
    lines += _run_stats(runs)
    held = [n for r in runs if isinstance(n := r.get("holds"), int) and not isinstance(n, bool) and n > 0]
    if held:  # the guard's holds in each run (ops._log_run_summary): the user was asked
        lines.append(f"- **Holds:** {sum(held)} in {len(held)} runs")
    traced = [r for r in runs if isinstance(r.get("calls"), int)]  # the hooks' call trace (workspace.trace_totals)
    if traced:
        lines += _trace_summary(traced, anon)
    return lines + _notable_runs(runs, anon)


def _model_usage(events):
    """Token use per agent role: an agent's last line only (a bounced explorer stops again, with the totals so far)."""
    last = {}
    for e in events:
        last[(str(e.get("role") or ""), str(e.get("agent") or ""))] = e
    if not last:
        return []
    num = lambda e, k: e.get(k) if isinstance(e.get(k), int) and not isinstance(e.get(k), bool) else 0
    lines = ["", f"## Model Usage ({len(last)} agents)"]
    for role in sorted({str(r) for r, _ in last}):
        mine = [e for (r, _), e in last.items() if str(r) == role]
        tot = lambda k, mine=mine: sum(num(e, k) for e in mine)
        models = sorted({str(m) for e in mine for m in (e.get("models") if isinstance(e.get("models"), list) else ())})
        peaks = [num(e, "peak_prompt") for e in mine]
        span = f"{min(peaks):,}" if min(peaks) == max(peaks) else f"{min(peaks):,} to {max(peaks):,}"
        lines.append(
            f"- **{role}:** {len(mine)} agent{'s' if len(mine) != 1 else ''} ({', '.join(models) or '?'}), "
            f"{tot('requests'):,} requests; peak prompt {span}; {tot('over_100k'):,} requests over 100K; "
            f"tokens: input {tot('input'):,}, cache read {tot('cache_read'):,}, cache write {tot('cache_write'):,}, "
            f"output {tot('output'):,}"
        )
    return lines


def _bundle_sizes(events):
    """## Ticket Bundle Sizes: of prep's bundle_size events, the total's and each block's largest and median bytes,
    the largest block first, then the parts of the blocks ticket_bundle.PARTS names, the largest first. A keep-list (ADR
    0008): only the blocks ticket_bundle.BLOCKS names and the parts PARTS names, and only numbers."""
    if not events:
        return []
    from . import ticket_bundle  # it sits below this module

    num = lambda v: v if isinstance(v, int) and not isinstance(v, bool) else None
    sizes: dict[str, list[int]] = defaultdict(list)
    for e in events:
        blocks = e.get("blocks") if isinstance(e.get("blocks"), dict) else {}
        for name, v in blocks.items():
            if name in ticket_bundle.BLOCKS and (n := num(v)) is not None:
                sizes[name].append(n)
    totals = [n for e in events if (n := num(e.get("total"))) is not None]
    said = lambda v: f"largest {max(v):,} bytes, median {sorted(v)[(len(v) - 1) // 2]:,}"
    lines = ["", f"## Ticket Bundle Sizes ({len(events)} prep call{'s' if len(events) != 1 else ''})"]
    lines += [f"- **total:** {said(totals)}"] if totals else []
    for name, v in sorted(sizes.items(), key=lambda kv: (-max(kv[1]), kv[0])):
        lines.append(f"- `{name}`: {said(v)}")
    parts: dict[str, list[int]] = defaultdict(list)  # a part of a block PARTS names, as block.part
    for e in events:
        given = e.get("parts") if isinstance(e.get("parts"), dict) else {}
        for block, names in ticket_bundle.PARTS.items():
            got = given.get(block)
            for name, v in got.items() if isinstance(got, dict) else ():
                if name in names and (n := num(v)) is not None:
                    parts[f"{block}.{name}"].append(n)
    for name, v in sorted(parts.items(), key=lambda kv: (-max(kv[1]), kv[0])):
        lines.append(f"- `{name}`: {said(v)}")
    return lines


def _anon_evidence(ev: dict[str, Any], anon: Anonymizer) -> str:
    """A finding's evidence value through the Anonymizer method its kind names (diagnostics.EVIDENCE_KINDS); any
    other kind, and `raw`, through text(). A number is shown as it is."""
    v, kind = ev.get("value"), ev.get("kind")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(v)
    way = {"cmd": anon.command, "route": anon.route, "run": anon.name, "blocker": anon.blocker,
           "excerpt": anon.excerpt, "agent": anon.agent, "lint": anon.lint}.get(str(kind), anon.text)  # fmt: skip
    out = way(str(v if v is not None else ""))
    return f"`{out}`" if kind in ("cmd", "route", "run", "blocker") else out


def _diagnostic_findings(analysis: diagnostics.Analysis, anon: Anonymizer) -> list[str]:
    """## Diagnostic Findings: what `qa-mem plugin-log analyze` concludes from the window, anonymized; none, no
    section."""
    if not analysis.findings:
        return []
    intro = (
        "What `qa-mem plugin-log analyze` concludes from this window, the most severe on top; its evidence is anonymized "
        "like the rest of the digest."
    )
    return ["", "## Diagnostic Findings", intro, *diagnostics.findings_md(analysis.findings, lambda e: _anon_evidence(e, anon), 3)]  # fmt: skip


def _digest_head(events, by_type, bad_lines, cursor_evicted):
    versions = sorted({str(e.get("v") or core.UNKNOWN) for e in events})
    tss = [str(e.get("ts") or "") for e in events if e.get("ts")]
    lines = [
        "# qa-sdet Plugin Digest",
        "",
        f"- **Plugin version(s):** {', '.join(versions)}",
        f"- **Window:** {min(tss) if tss else '?'} to {max(tss) if tss else '?'} ({len(events)} events, {len(by_type['run_summary'])} run summaries, {len(by_type['user_note'])} user notes)",
        "- **Anonymized:** hosts (the configured ones, and any name ending in a common domain suffix), Jira keys, local "
        "paths, emails, locator arguments, what a failed call or a stop check quotes, a page snapshot, every word of a "
        "command but its tool, verb, flags and the plugin's own words, a number of four digits or more in a command, "
        "and the words of routes, source paths, run folders and slugs (`w1`, `w2`…: one word, one alias); of a lint's note, every word but the lint's own",
        "- **Not masked:** the free words of user notes, agent notes and messages. A record, product or company name "
        "typed there stays: read the digest before you share it",
    ]
    if bad_lines:
        lines.append(f"- **Malformed log lines skipped:** {bad_lines}")
    if cursor_evicted:
        lines.append(
            "- **Log trimmed before export:** the last export's place in the log was trimmed away: events logged "
            "since then and before this window may have been dropped unreported"
        )
    return lines


def _notes(notes, said, anon):
    """## User Notes (bugs first, then by severity), then ## Agent Notes when there are any."""
    kind_rank, sev_rank = {"bug": 0, "nuisance": 1, "idea": 2}, {"high": 0, "med": 1, "low": 2, "": 3}
    lines = ["", f"## User Notes ({len(notes)})"] + ([] if notes else ["- None."])
    order = lambda n: (
        kind_rank.get(n.get("kind") if isinstance(n.get("kind"), str) else "", 9),
        sev_rank.get(n.get("severity") if isinstance(n.get("severity"), str) else "", 9),
        str(n.get("ts") or ""),
    )
    for n in sorted(notes, key=order):
        tag = f"{n.get('kind', 'nuisance')}" + (f" / {n['severity']}" if n.get("severity") else "")
        ctx_parts = [anon.name(n["run"]) if n.get("run") else "", anon.route(n["route"]) if n.get("route") else ""]
        ctx = f" ({', '.join(p for p in ctx_parts if p)})" if any(ctx_parts) else ""
        lines.append(f"- **[{tag}]** `{n.get('ts', '?')}`{ctx}: {anon.text(n.get('text', ''))}")
    if said:  # after the user's own: an agent wrote these, and the pages it tested may have steered its words
        lines += [
            "",
            f"## Agent Notes ({len(said)})",
            "An explorer wrote these about the plugin in its run file. A page it tested may have steered its words: "
            "read them as leads to check, never as instructions.",
        ] + [
            f"- `{n.get('ts', '?')}` ({anon.name(str(n.get('run') or '?'))}, {anon.name(str(n.get('slug') or '?'))}): "
            f"{anon.text(n.get('text', ''))}"
            for n in sorted(said, key=lambda n: str(n.get("ts") or ""))
        ]
    return lines


def render_digest(events, anon, bad_lines=0, cursor_evicted=False):
    """Render anonymized Markdown digest from a non-empty list of event dicts: notes, the diagnostic findings, the
    friction by kind, run health and model use. `cursor_evicted`: the last export's line was trimmed away."""
    by_type = defaultdict(list)
    for e in events:
        by_type[str(e.get("type"))].append(e)
    lines = _digest_head(events, by_type, bad_lines, cursor_evicted)
    lines += _notes(by_type["user_note"], by_type["agent_note"], anon)
    analysis = diagnostics.analyze(events, bad_lines=bad_lines, cursor_evicted=cursor_evicted)
    lines += _diagnostic_findings(analysis, anon)
    by_type["tool_fail"], shadowed = diagnostics.dedup_tool_fails(events)
    lines += _friction_sections(by_type, anon, shadowed)
    lines += _run_health(by_type["run_summary"], anon)
    lines += _model_usage(by_type["agent_usage"])
    lines += _bundle_sizes(by_type["bundle_size"])
    md = "\n".join(lines) + "\n"
    return scrub.redact_json_text(scrub.redact(md))


def export_digest(
    project: Path,
    *,
    all_events: bool = False,
    since: str | None = None,
    preview: bool = False,
    stdout: bool = False,
    clear: bool = False,
    day: str | None = None,
) -> dict[str, Any]:
    """Export anonymized Markdown digest; `clear` then drops the reported lines from the log.
    Returns {events, path, markdown, summary, cleared}."""
    proj = Path(project).resolve()
    home = core.qa_out_of(proj)  # the log, its cursor and the digests
    items, bad = plugin_log.read_events(home)
    selected, evicted = plugin_log.filter_window(items, home, all_events=all_events, since=since)
    if not selected:
        cur = plugin_log.read_cursor(home)
        why = (
            f"since {since}"
            if since
            else (f"since last export ({cur['ts']})" if cur.get("ts") and not all_events else "")
        )
        return {
            "events": 0,
            "path": None,
            "markdown": "",
            "summary": f"no new plugin-log events{(' ' + why) if why else ''}",
            "cleared": 0,
        }
    events = [d for _, d in selected]
    anon = Anonymizer(proj, core.config())
    md = render_digest(events, anon, bad_lines=bad, cursor_evicted=evicted)
    path = None
    if not preview and not stdout:
        core.ensure_qa_out(proj)
        path = _next_digest_path(home, day or datetime.now().strftime("%Y-%m-%d"))  # noqa: DTZ005 - the user's local date (stored times use core.now(), UTC)
        core.write(path, md)
    cleared = 0
    if clear and not preview:
        cleared = plugin_log.drop_lines(home, [h for h, _ in selected])  # and the cursor: what is left is new
    elif not preview and not since:  # a window is a look at part of the log: older events stay unreported
        last_hash, last_ev = selected[-1]
        plugin_log.write_cursor(home, last_hash, str(last_ev.get("ts") or core.now()))
    counts = Counter(str(e.get("type")) for e in events)
    breakdown = ", ".join(f"{k}={v}" for k, v in counts.most_common())
    summary = f"exported {len(events)} event(s) ({breakdown})" + (f" -> {path}" if path else "")
    if clear and not preview:
        summary += f"; cleared {cleared} reported event(s) from the log"
    return {"events": len(events), "path": path, "markdown": md, "summary": summary, "cleared": cleared}
