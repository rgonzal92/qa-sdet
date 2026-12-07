"""Jira, read only, through acli: a ticket's view and comments (every ticket's calls at once), a search's items, ADF
turned into text, and the fingerprint a plan keeps of its ticket. Never a write."""

import json
import re
import shutil
import subprocess
from datetime import UTC, datetime

from . import core


def field_name(v):
    return str(v.get("name") or v.get("value") or "") if isinstance(v, dict) else str(v or "")


def acli_path():
    """Where acli is installed, or None: the one lookup of every read-only Jira call (tests swap it with acli_run)."""
    return shutil.which("acli")


def acli_run(argv, timeout=30):
    """One read-only acli call (`argv` starts with acli's path), as subprocess.run gives it, its output as text. The
    one seam of every Jira read; bug_ticket's write runs acli itself (ADR 0009)."""
    return subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout)  # NOSONAR


def acli_json(acli, argv, timeout=30):
    try:
        r = acli_run([acli, *argv], timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)
    if r.returncode != 0:
        return None, core.short((r.stderr or r.stdout or f"exited {r.returncode}").strip(), 200)
    try:
        return json.loads(r.stdout), None
    except (ValueError, RecursionError) as e:
        return None, f"unreadable JSON ({e})"


ADF_JOIN = {
    "doc": "\n",
    "bulletList": "\n",
    "orderedList": "\n",
    "blockquote": "\n",
    "panel": "\n",
    "table": "\n",
    "expand": "\n",
    "tableRow": " | ",
    "tableCell": " ",
    "tableHeader": " ",
    "listItem": " ",
}


def _adf_attr_text(node):
    """Text of the inline nodes that carry it in attrs: a mention, a link card, a status lozenge, a date."""
    a = node.get("attrs") if isinstance(node.get("attrs"), dict) else {}
    if node.get("type") == "date" and str(a.get("timestamp") or "").isdigit():
        return datetime.fromtimestamp(int(a["timestamp"]) / 1000, UTC).strftime("%Y-%m-%d")
    return next((str(a[k]) for k in ("text", "url", "shortName") if isinstance(a.get(k), (str, int)) and str(a[k])), "")


def adf_text(node, depth=0):
    """Flatten Jira Cloud Atlassian Document Format (ADF) JSON to plain text so prep stays compact."""
    if depth > 20 or node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, dict):
        if node.get("type") == "hardBreak":
            return "\n"
        if isinstance(node.get("text"), str):
            return node["text"]
        if isinstance(node.get("content"), list):
            # a container ADF_JOIN doesn't name (action items, decisions, an expand in a table cell) puts its blocks
            # (children with content of their own) on lines of their own; inline nodes (text, mentions) run on
            blocks = any(isinstance(c, dict) and isinstance(c.get("content"), list) for c in node["content"])
            text = ADF_JOIN.get(str(node.get("type")), "\n" if blocks else "").join(
                t for t in (adf_text(c, depth + 1) for c in node["content"]) if t
            )
            return f"- {text}" if node.get("type") == "listItem" and text else text
        return _adf_attr_text(node)
    if isinstance(node, list):
        return "\n".join(t for t in (adf_text(c, depth + 1) for c in node) if t)
    return ""


# a ticket's newest comments the bundle keeps, each body at most COMMENT_CHARS characters
COMMENTS, COMMENT_CHARS = 20, 1500


def trim_comments(raw):
    items = (
        raw
        if isinstance(raw, list)
        else (
            next((raw[k] for k in ("comments", "values", "items") if isinstance(raw.get(k), list)), [])
            if isinstance(raw, dict)
            else []
        )
    )
    trimmed = []
    for c in items[-COMMENTS:]:
        if isinstance(c, dict):
            author = c.get("author")
            who = (
                author.get("displayName") or author.get("name") or "" if isinstance(author, dict) else str(author or "")
            )
            body = c.get("body")
            if isinstance(body, dict) and body.get("type") == "doc":
                body = adf_text(body)
            if isinstance(body, str) and len(body) > COMMENT_CHARS:
                body = body[:COMMENT_CHARS] + "…"
            trimmed.append({"author": who, "created": str(c.get("created") or ""), "body": body})
    return trimmed


def trim_links(raw):
    """A ticket's `issuelinks` as a plan reads them: [{type (how the other issue is linked, in this direction), key,
    summary, status}]. Jira gives each linked issue's status, priority and type as objects with their icon URLs
    (found live: 31 KB of prep for a ticket with 5 links)."""
    out = []
    obj = lambda v: v if isinstance(v, dict) else {}
    for link in raw if isinstance(raw, list) else []:
        way = next((w for w in ("outward", "inward") if obj(obj(link).get(w + "Issue")).get("key")), "")
        other, kind = obj(obj(link).get(way + "Issue")), obj(obj(link).get("type"))
        if way:
            out.append(
                {
                    "type": str(kind.get(way) or kind.get("name") or ""),
                    "key": str(other["key"]),
                    "summary": core.short(" ".join(str(obj(other.get("fields")).get("summary") or "").split()), 200),
                    "status": field_name(obj(other.get("fields")).get("status")),
                }
            )
    return out


def ticket_fingerprint(fields, ac_field="", legacy=False):
    """sha1 of what a ticket asks for: summary, description, the AC field and fix versions (rich text flattened). Only
    case and spacing are noise: `<=` to `>=`, a sign or a `!` changes a requirement. legacy: the form that read all
    punctuation as noise (core.norm), kept to recognise the snapshots plans already hold."""

    same = core.norm if legacy else lambda s: " ".join(s.casefold().split())
    import hashlib  # here: ~1.2 ms to load, and only a plan's fingerprint needs it

    text = lambda v: adf_text(v) if isinstance(v, dict) else v if isinstance(v, str) else ""
    fixes = sorted(
        str(x.get("name") if isinstance(x, dict) else x)
        for x in fields.get("fixVersions") or []
        if isinstance(fields.get("fixVersions"), list)
    )
    parts = [
        text(fields.get("summary")),
        text(fields.get("description")),
        text(fields.get(ac_field)) if ac_field else "",
    ]
    return hashlib.sha1("\n".join(same(x) for x in parts + fixes).encode(), usedforsecurity=False).hexdigest()


# an acli error that says it is not signed in, not that the ticket is wrong
# whole words, and never the value Jira quotes back: its error for a project key that holds AUTH or is the word
# (`The value 'OAUTH' does not exist`, `The value 'AUTH' ...`) is no sign-in failure
ACLI_AUTH_RE = re.compile(
    r"not (?:logged|signed) in"
    r"|(?<!value ['\"])\b(?:log ?in|sign ?in|auth(?:enticat\w*|ori[sz]\w*)?|unauth\w*|credentials?|401)\b",
    re.I,
)
ACLI_PERM_RE = re.compile(r"\b403\b|forbidden|permission|access denied|not permitted", re.I)
ACLI_RATE_RE = re.compile(r"\b429\b|rate.?limit|too many requests|throttl", re.I)
ACLI_QUERY_RE = re.compile(
    r"\b400\b|error in the jql|\bjql\b|issue ?type|field ['\"]?[^'\"]+['\"]? (?:does not|cannot|not)|"
    r"does not exist|unreadable json",
    re.I,
)
ACLI_NET_RE = re.compile(
    r"timed? ?out|timeout|connection|econn|enotfound|dns|network|unreachable|tls|ssl|\b50[0234]\b|"
    r"bad gateway|service unavailable|gateway timeout",
    re.I,
)

DONE_STATUSES = {"done", "closed", "resolved", "verified", "released"}
REJECTED_RESOLUTIONS = {
    "won't do",
    "wont do",
    "won't fix",
    "wont fix",
    "duplicate",
    "cannot reproduce",
    "declined",
    "invalid",
    "not a bug",
    "rejected",
    "obsolete",
    "incomplete",  # Jira's own resolution for work that was not done
    "cancelled",
    "canceled",
}  # a team's closing status can say it too, with no resolution (found live: "Obsolete")
FIXED_RESOLUTIONS = {
    "fixed",  # Jira Server and Data Center's own
    "done",  # Jira Cloud's own, and what a team-managed project sets on every done status
    "resolved",
    "complete",
    "completed",
}  # the only resolutions read as a fix: any other (Can't Reproduce, Works as Designed, a translated name) is the user's


def spelled(name):
    """A resolution or status name as lifecycle checks compare it: letters and digits only, so Won\u2019t Do (an editor's
    apostrophe), Won't  Do and WONTFIX (another tracker's) are the names they spell."""
    return re.sub(r"[\W_]+", "", str(name or "").lower())


REJECTED = {spelled(x) for x in REJECTED_RESOLUTIONS}
# a name that only holds one of these says rejected too ("Closed as Duplicate"), in the same letters-only spelling
REJECTION_WORDS = ("duplicate", "wont", "invalid", "cancel", "obsolete", "rejected", "notabug", "cannotreproduce")


def says_rejected(name):
    s = spelled(name)
    return s in REJECTED or any(w in s for w in REJECTION_WORDS)


FIXED = {spelled(x) for x in FIXED_RESOLUTIONS}


def classify_jira_state(status_obj, resolution_obj=None):
    """(lifecycle, status_name, status_category, resolution_name) of a Jira work item.
    lifecycle is one of 'open', 'resolved_fixed', 'resolved_rejected', 'resolved_other'."""
    st_name = field_name(status_obj).strip()
    cat = status_obj.get("statusCategory") if isinstance(status_obj, dict) else None
    cat_key = str((cat.get("key") or cat.get("name") or "") if isinstance(cat, dict) else "").strip().lower()
    res_name = field_name(resolution_obj).strip()
    is_done = cat_key == "done" or st_name.lower() in DONE_STATUSES or (not cat_key and says_rejected(st_name))
    if not is_done:
        return "open", st_name, cat_key, res_name
    if says_rejected(st_name) or (res_name and says_rejected(res_name)):
        return "resolved_rejected", st_name, cat_key, res_name
    if (spelled(res_name) in FIXED) if res_name else (st_name.lower() in DONE_STATUSES):
        return "resolved_fixed", st_name, cat_key, res_name
    return "resolved_other", st_name, cat_key, res_name


def search_error(data):
    """Detect a soft Jira error envelope in parsed JSON (even on exit 0), or '' when none is present."""
    if not isinstance(data, dict):
        return ""
    parts = []
    msgs = data.get("errorMessages")
    if isinstance(msgs, list):
        parts += [str(m).strip() for m in msgs if isinstance(m, str) and m.strip()]
    elif msgs and str(msgs).strip():  # one message written alone
        parts.append(str(msgs).strip())
    errs = data.get("errors")
    if isinstance(errs, dict) and errs:
        parts += [f"{k}: {v}" for k, v in errs.items() if str(v).strip()]
    elif isinstance(errs, list):
        parts += [str(e).strip() for e in errs if str(e).strip()]
    err = data.get("error")
    if isinstance(err, str) and err.strip():
        parts.append(err.strip())
    elif isinstance(err, dict):
        msg = str(err.get("message") or err.get("error") or "").strip()
        if msg:
            parts.append(msg)
    return core.short("; ".join(parts), 200) if parts else ""


def search_truncated(data, raw_count, limit):
    """True when an acli search payload indicates results were capped or more pages exist."""
    if isinstance(data, dict):
        if data.get("isLast") is False:
            return True
        tok = data.get("nextPageToken")
        if isinstance(tok, str) and tok.strip():
            return True
        total = data.get("total")
        if isinstance(total, int) and not isinstance(total, bool) and total > raw_count:
            return True
    return limit > 0 and raw_count >= limit


def classify_acli_error(err):
    """Classify an acli error string into 'auth', 'permission', 'rate_limit', 'network', or 'query'."""
    text = str(err or "")
    if ACLI_AUTH_RE.search(text):
        return "auth"
    if ACLI_PERM_RE.search(text):
        return "permission"
    if ACLI_RATE_RE.search(text):
        return "rate_limit"
    if ACLI_QUERY_RE.search(text):
        return "query"
    if ACLI_NET_RE.search(text):
        return "network"
    return "query"


def view_workitem(acli, key, fields, fallback_fields="", timeout=30):
    """Read-only `acli jira workitem view <key> --fields <fields> --json`, falling back to `fallback_fields` on a
    query/field-rejection error (never on auth, permission, rate-limit, or network failures)."""
    data, err = acli_json(acli, ["jira", "workitem", "view", key, "--fields", fields, "--json"], timeout=timeout)
    if err is None and (soft := search_error(data)):
        data, err = None, soft
    if err and fallback_fields and fallback_fields != fields and classify_acli_error(err) == "query":
        data, err = acli_json(
            acli, ["jira", "workitem", "view", key, "--fields", fallback_fields, "--json"], timeout=timeout
        )
        if err is None and (soft := search_error(data)):
            data, err = None, soft
    if err:
        return None, err
    if not isinstance(data, dict):
        return None, "unexpected workitem view response"
    return data, None


TICKET_WORKERS = 8


def _view_ticket(acli, key, ac_field):
    base_fields = "summary,description,labels,components,issuelinks,fixVersions,issuetype"
    fields = f"{base_fields},{ac_field}" if ac_field else base_fields
    view = lambda f: acli_json(acli, ["jira", "workitem", "view", key, "--fields", f, "--json"])
    data, err = view(fields)
    if err and ac_field and ac_field not in err and not ACLI_AUTH_RE.search(err):
        # not the field's own refusal (a timeout, a 503): once more, whole (found by the code audit: the read without
        # the AC field was fingerprinted as a changed ticket, and every carried pass moved to retest)
        data, err = view(fields)
    if err and ac_field and not ACLI_AUTH_RE.search(err):
        data, err = view(base_fields)
        return data, err, False
    return data, err, bool(ac_field)


def _ticket_calls(acli, key, ac_field):
    """(view result, view error, ac field used, comments, comments error) of one ticket: its view (without the AC field
    when acli refuses it) beside its comment list."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as pool:
        v = pool.submit(_view_ticket, acli, key, ac_field)
        c = pool.submit(acli_json, acli, ["jira", "workitem", "comment", "list", "--key", key, "--json"])
        return (*v.result(), *c.result())


def tickets(acli, keys, ac_field):
    """(tickets, the sign-in problem or ""): every ticket's view and comments read at once (no `auth status` call
    before them: a signed-out acli is said by its first failed call)."""
    if not keys:
        return [], ""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=min(TICKET_WORKERS, 2 * len(keys))) as pool:
        pending = [
            (
                pool.submit(_view_ticket, acli, k, ac_field),
                pool.submit(acli_json, acli, ["jira", "workitem", "comment", "list", "--key", k, "--json"]),
            )
            for k in keys
        ]
        answers = [(*v.result(), *c.result()) for v, c in pending]
    signed_out = next((e for a in answers for e in (a[1], a[4]) if e and ACLI_AUTH_RE.search(e)), "")
    if signed_out:
        return [], signed_out
    tickets = []
    for key, (data, err, used_ac, comm_raw, comm_err) in zip(keys, answers, strict=True):
        item = {
            "key": key,
            "fields": data.get("fields", data) if isinstance(data, dict) else data,
            "comments": trim_comments(comm_raw) if comm_raw is not None else [],
        }
        if isinstance(item["fields"], dict):  # Jira Cloud gives rich text as ADF trees: text is what a plan needs
            for f in ("description", ac_field):
                if f and isinstance(item["fields"].get(f), dict) and item["fields"][f].get("type") == "doc":
                    item["fields"][f] = adf_text(item["fields"][f])
            if "issuelinks" in item["fields"]:
                item["fields"]["issuelinks"] = trim_links(item["fields"]["issuelinks"])
            if "issuetype" in item["fields"]:  # its name: Jira gives an object with its icon URL
                item["fields"]["issuetype"] = field_name(item["fields"]["issuetype"])
        if ac_field and not used_ac and not err:
            item["ac_field_skipped"] = ac_field
        if isinstance(item["fields"], dict) and not err:  # what the plan was made against: drift shows on --retest
            item["source_snapshot"] = {
                "fields_sha1": ticket_fingerprint(item["fields"], ac_field),
                "captured_at": core.now(),
            }
        if err:
            item["error"] = err
        if comm_err:
            item["comments_error"] = comm_err
        tickets.append(item)
    return tickets, ""


ITEM_KEYS = ("issues", "workItems", "values")  # where a search answer that is an object holds its items


def has_items(data):
    """Whether an acli search answer holds a list of items: is one, or has one under ITEM_KEYS."""
    return isinstance(data, list) or (isinstance(data, dict) and any(isinstance(data.get(k), list) for k in ITEM_KEYS))


def items(data):
    """The work items of an acli search answer: a list, or one under issues / workItems / values; else []."""
    if isinstance(data, list):
        return data
    return next((data[k] for k in ITEM_KEYS if isinstance(data, dict) and isinstance(data.get(k), list)), [])


TEXT_COMMENTS, TEXT_COMMENT_CHARS = 10, 500  # a ticket's newest comments a memory lookup reads, each at most


def ticket_text(tickets, ac_field=""):
    """The tickets' own words (summary, description, the AC field, components, labels), then their linked tickets'
    summaries and newest comments (a bug's repro is often only there): what a memory lookup reads."""
    said = []
    for t in tickets:
        f = fd if isinstance(fd := t.get("fields"), dict) else {}
        said += [f[k] for k in ("summary", "description", ac_field) if k and isinstance(f.get(k), str)]
        said += [
            str(x.get("name") if isinstance(x, dict) else x)
            for k in ("components", "labels")
            for x in (f[k] if isinstance(f.get(k), list) else [])
        ]
        links = ln if isinstance(ln := f.get("issuelinks"), list) else []
        said += [  # prep's tickets hold them trimmed already; a raw view's are trimmed here
            str(x["summary"])
            for link in links
            for x in ([link] if isinstance(link, dict) and "summary" in link else trim_links([link]))
            if x.get("summary")
        ]
        said += [
            core.short(" ".join(c["body"].split()), TEXT_COMMENT_CHARS)
            for c in (t.get("comments") if isinstance(t.get("comments"), list) else [])[-TEXT_COMMENTS:]
            if isinstance(c, dict) and isinstance(c.get("body"), str) and c["body"].strip()
        ]
    return "\n".join(said)
