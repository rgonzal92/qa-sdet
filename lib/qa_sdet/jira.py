"""Jira, read only, through acli: a ticket's view and comments (every ticket's calls at once), a search's items, ADF
turned into text, and the fingerprint a plan keeps of its ticket. Never a write."""

import json
import re
import subprocess
from datetime import datetime, timezone

from . import core


def field_name(v):
    return str(v.get("name") or v.get("value") or "") if isinstance(v, dict) else str(v or "")


def acli_json(acli, argv, timeout=30):
    try:
        r = subprocess.run([acli, *argv], capture_output=True, text=True, errors="replace", timeout=timeout)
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
        return datetime.fromtimestamp(int(a["timestamp"]) / 1000, timezone.utc).strftime("%Y-%m-%d")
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
    for c in items[-20:]:
        if isinstance(c, dict):
            author = c.get("author")
            who = (
                author.get("displayName") or author.get("name") or "" if isinstance(author, dict) else str(author or "")
            )
            body = c.get("body")
            if isinstance(body, dict) and body.get("type") == "doc":
                body = adf_text(body)
            if isinstance(body, str) and len(body) > 1500:
                body = body[:1500] + "…"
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
ACLI_AUTH_RE = re.compile(r"not (logged|signed) in|log ?in|sign ?in|auth|unauthori[sz]ed|\b401\b|credential", re.I)


def _ticket_calls(acli, key, ac_field):
    """(view result, view error, ac field used, comments, comments error) of one ticket: its view (without the AC field
    when acli refuses it) beside its comment list."""
    from concurrent.futures import ThreadPoolExecutor

    base_fields = "summary,description,labels,components,issuelinks,fixVersions"
    fields = f"{base_fields},{ac_field}" if ac_field else base_fields

    def view():
        data, err = acli_json(acli, ["jira", "workitem", "view", key, "--fields", fields, "--json"])
        if err and ac_field and not ACLI_AUTH_RE.search(err):
            data, err = acli_json(acli, ["jira", "workitem", "view", key, "--fields", base_fields, "--json"])
            return data, err, False
        return data, err, bool(ac_field)

    with ThreadPoolExecutor(max_workers=2) as pool:
        v = pool.submit(view)
        c = pool.submit(acli_json, acli, ["jira", "workitem", "comment", "list", "--key", key, "--json"])
        return (*v.result(), *c.result())


def tickets(acli, keys, ac_field):
    """(tickets, the sign-in problem or ""): every ticket's view and comments read at once (no `auth status` call
    before them: a signed-out acli is said by its first failed call)."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=min(8, len(keys)) or 1) as pool:
        answers = list(pool.map(lambda k: _ticket_calls(acli, k, ac_field), keys))
    signed_out = next((e for a in answers for e in (a[1], a[4]) if e and ACLI_AUTH_RE.search(e)), "")
    if signed_out:
        return [], signed_out
    tickets = []
    for key, (data, err, used_ac, comm_raw, comm_err) in zip(keys, answers):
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


def items(data):
    """The work items of an acli search answer: a list, or one under issues / workItems / values."""
    if isinstance(data, list):
        return data
    return next(
        (
            data[k]
            for k in ("issues", "workItems", "values")
            if isinstance(data, dict) and isinstance(data.get(k), list)
        ),
        [],
    )


def ticket_text(tickets, ac_field=""):
    """The tickets' own words (summary, description, the AC field, components, labels): what a memory lookup reads."""
    said = []
    for t in tickets:
        f = fd if isinstance(fd := t.get("fields"), dict) else {}
        said += [f[k] for k in ("summary", "description", ac_field) if k and isinstance(f.get(k), str)]
        said += [
            str(x.get("name") if isinstance(x, dict) else x)
            for k in ("components", "labels")
            for x in (f[k] if isinstance(f.get(k), list) else [])
        ]
    return "\n".join(said)
