"""qa-bug's commands (qa_sdet.bug_ticket): bug-context (read-only), bug-stage (Markdown to ADF, staged under
qa-out/bug-drafts/) and bug-submit (the one Jira write, held for the user by the guard)."""

import json
import os
import stat
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from support import PLAN1, RUN1, Base, cli, core, done, fake_acli

from qa_sdet import bug_ticket, jira_dups, results, run_folder

TICKET = """# Speed field accepts 131

## Summary

The speed field saves **131**, above the *documented* limit; see `limit.js` and [the spec](https://wiki.example/spec).

## Steps to Reproduce

1. Open /form
2. Type 131 and save

## Actual Behavior

- It saves
- No error shows
  - not even in the console

```
POST /api/zones 200
```

---

| Field | Value |
|---|---|
| Build | 1.42 |

![BUG-1](../evidence/BUG-1.png) and the log at /home/you/proj/qa-out/PROJ-1/evidence/BUG-1-network.txt
"""


def texts(node):
    """Every text node's text in an ADF tree."""
    if isinstance(node, dict):
        return ([node["text"]] if node.get("type") == "text" else []) + [
            t for c in node.get("content", []) for t in texts(c)
        ]
    return []


def kinds(node):
    if isinstance(node, dict):
        return [node["type"]] + [k for c in node.get("content", []) for k in kinds(c)]
    return []


class Adf(unittest.TestCase):
    def test_markdown_becomes_adf_with_no_markdown_left(self):
        md, _, _ = bug_ticket.strip_local_refs(TICKET.split("\n", 1)[1], [])
        doc = bug_ticket.markdown_to_adf(md)
        self.assertEqual((doc["type"], doc["version"]), ("doc", 1))
        found = kinds(doc)
        for k in ("heading", "paragraph", "orderedList", "bulletList", "listItem", "codeBlock", "rule", "table",
                  "tableHeader", "tableCell"):  # fmt: skip
            self.assertIn(k, found)
        words = " ".join(texts(doc))
        for raw in ("##", "**", "](", "```", "| Field"):
            self.assertNotIn(raw, words)
        marks = [m["type"] for n in doc["content"] for c in n.get("content", []) for m in c.get("marks", [])]
        self.assertLessEqual({"strong", "em", "code", "link"}, set(marks))
        link = next(
            m for n in doc["content"] for c in n.get("content", []) for m in c.get("marks", []) if m["type"] == "link"
        )
        self.assertEqual(link["attrs"]["href"], "https://wiki.example/spec")
        nested = next(n for n in doc["content"] if n["type"] == "bulletList")["content"][1]["content"]
        self.assertEqual([n["type"] for n in nested], ["paragraph", "bulletList"])  # the indented item nests
        self.assertNotIn("", texts(doc))  # ADF refuses an empty text node

    def test_a_links_balanced_parentheses_and_a_bare_urls_underscores_stay_in_the_url(self):
        """#221: a link was cut at its first `)`, and a bare URL's `_x_` read as italics, so Jira got a wrong URL."""
        para = bug_ticket.markdown_to_adf("See [docs](https://qa.example.com/wiki/Foo_(bar)) now")["content"][0]
        self.assertEqual(
            para["content"],
            [
                {"type": "text", "text": "See "},
                {
                    "type": "text",
                    "text": "docs",
                    "marks": [{"type": "link", "attrs": {"href": "https://qa.example.com/wiki/Foo_(bar)"}}],
                },
                {"type": "text", "text": " now"},
            ],
        )
        url = "https://qa.example.com/api/_search_/zones?sort=_name_"
        para = bug_ticket.markdown_to_adf(f"Open {url} and _this_")["content"][0]
        self.assertEqual(
            para["content"],
            [{"type": "text", "text": f"Open {url} and "}, {"type": "text", "text": "this", "marks": [{"type": "em"}]}],
        )

    def test_a_link_to_anything_but_the_web_is_never_a_link(self):
        doc = bug_ticket.markdown_to_adf("[x](javascript:alert(1)) [y](ftp://a/b)")
        self.assertFalse([m for c in doc["content"][0]["content"] for m in c.get("marks", []) if m["type"] == "link"])

    def test_adf_preserves_dash_table_rows_mailto_code_spaces_escapes_pipes_and_tabs(self):
        """#117: table rows of dashes/blanks stay, mailto links stay links, inline code keeps spaces, backslash
        escapes stay literal, escaped/coded pipes in tables stay in their cell, and tab-indented lists nest."""
        md = (
            "[the owner](mailto:owner@example.com) and `a  b` and \\*not em\\*\n\n"
            "- outer\n\t- inner\n- next\n\n"
            "| Field | Old | New |\n"
            "| --- | --- | --- |\n"
            "| Limit | 80 | 90 |\n"
            "| Notes | - | - |\n"
            "| - | - | - |\n"
            "|   |   |   |\n"
            "| a \\| b | `x|y` | ok |\n"
        )
        doc = bug_ticket.markdown_to_adf(md)
        para = doc["content"][0]["content"]
        mailto = next(m for c in para for m in c.get("marks", []) if m["type"] == "link")
        self.assertEqual(mailto["attrs"]["href"], "mailto:owner@example.com")
        code_nodes = [c["text"] for c in para if any(m["type"] == "code" for m in c.get("marks", []))]
        self.assertEqual(code_nodes, ["a  b"])
        self.assertIn("*not em*", "".join(c["text"] for c in para))
        self.assertFalse(any(m["type"] == "em" for c in para for m in c.get("marks", [])))

        blist = doc["content"][1]
        self.assertEqual(blist["type"], "bulletList")
        self.assertEqual(len(blist["content"]), 2)
        self.assertEqual([n["type"] for n in blist["content"][0]["content"]], ["paragraph", "bulletList"])

        table = doc["content"][2]
        rows = [["".join(texts(cell)) for cell in row["content"]] for row in table["content"]]
        self.assertEqual(
            rows,
            [
                ["Field", "Old", "New"],
                ["Limit", "80", "90"],
                ["Notes", "-", "-"],
                ["-", "-", "-"],
                ["", "", ""],
                ["a | b", "x|y", "ok"],
            ],
        )


class LocalRefs(unittest.TestCase):
    def test_local_paths_leave_the_description_and_become_attachments(self):
        md, paths, warnings = bug_ticket.strip_local_refs(TICKET, [])
        self.assertNotIn("../evidence", md)
        self.assertNotIn("/home/you", md)
        self.assertIn("(attachment: BUG-1.png)", md)
        self.assertIn("BUG-1-network.txt", md)  # its name stays, as an attachment to look for
        self.assertIn("https://wiki.example/spec", md)  # a web link stays
        self.assertEqual(len(paths), 2)
        self.assertTrue(warnings)
        self.assertEqual(bug_ticket.strip_local_refs("see file:///tmp/x.log", [])[0], "see x.log")

    def test_app_routes_under_local_root_names_stay_untouched(self):
        """#117(2): routes under /home, /workspace, /media, /tmp are kept, while file paths are still stripped."""
        sample = (
            "**Route:** /home/dashboard\n"
            "Open /workspace/projects/5 then /media/upload/new\n"
            "```\nPOST /tmp/upload/session\n```\n"
        )
        out, paths, warnings = bug_ticket.strip_local_refs(sample, [])
        self.assertEqual(out, sample)
        self.assertEqual((paths, warnings), ([], []))


class Staging(Base):
    def setUp(self):
        super().setUp()
        self.config(app="x", jiraProject="PROJ", jiraBaseUrl="https://jira.example")
        self.drafts = self.home / "bug-drafts"
        self.drafts.mkdir(parents=True)
        self.md = self.drafts / "speed.md"
        self.md.write_text(TICKET)

    def stage(self, **kw):
        return bug_ticket.stage_ticket(self.proj, bug_ticket.StageRequest(ticket=self.md, **kw))

    def test_a_ticket_is_staged_owner_only_with_a_hash_that_follows_every_change(self):
        out = self.stage()
        staged = Path(out["staged"])
        self.assertEqual(staged.parent, self.drafts.resolve())
        self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o600)
        env = json.loads(staged.read_text())
        payload = env["acli_payload"]
        self.assertEqual(
            (payload["projectKey"], payload["type"], payload["summary"]), ("PROJ", "Bug", "Speed field accepts 131")
        )
        self.assertEqual(payload["description"]["type"], "doc")
        self.assertNotIn("additionalAttributes", payload)  # nothing a project's screen may refuse, unless asked
        self.assertEqual(env["approval_hash"], out["approval_hash"])
        self.assertEqual(self.stage()["approval_hash"], out["approval_hash"])  # the same ticket: the same hash
        self.assertIsNone(env["submitted_key"])
        self.assertEqual(len(out["manual_attachments"]) + len(out["missing_attachments"]), 2)
        self.md.write_text(TICKET.replace("131", "132"))
        self.assertNotEqual(self.stage()["approval_hash"], out["approval_hash"])
        self.assertNotEqual(self.stage(labels=("qa",))["approval_hash"], self.stage()["approval_hash"])

    def test_secrets_are_scrubbed_before_staging(self):
        token = "Bearer " + "abcdefghij" * 3
        self.md.write_text(TICKET + f"\nAuthorization: {token}\n")
        out = self.stage()
        self.assertNotIn(token, Path(out["staged"]).read_text())
        self.assertNotIn(token, out["description_md"])

    def test_curls_credentials_in_a_repro_never_reach_the_staged_ticket(self):
        """Found by the audit: a repro's curl kept its `-b` cookie, `-uuser:pass`, `--data` password and a secret-named
        `-H` header in the Jira ADF bug-stage writes."""
        sec = "S3cr3t" + "FAKEvalue42"  # built here: this file is scanned for secret-shaped strings
        url = "https://qa.example.com/api"
        user = "admin" + ":" + sec
        repro = (
            f"\n## Repro\n\n```\ncurl '{url}' -b 'SESSION={sec}; theme=dark'\n"
            f"curl -u{user} {url}\ncurl --data 'password={sec}&username=bob' {url}\n"
            f"curl -H 'x-access-token: {sec}' {url}\n```\n"
        )
        self.md.write_text(TICKET + repro)
        out = self.stage()
        staged = Path(out["staged"]).read_text()
        self.assertNotIn(sec, staged)
        self.assertNotIn(sec, out["description_md"])
        self.assertIn("x-access-token: [REDACTED]", " ".join(texts(json.loads(staged)["acli_payload"]["description"])))

    def test_priority_and_the_ac_field_are_sent_only_when_asked(self):
        self.config(app="x", jiraProject="PROJ", jiraBugAcField="customfield_10042")
        self.md.write_text(TICKET + "\n## Acceptance Criteria\n\n- 131 is refused with an error\n")
        payload = json.loads(Path(self.stage(priority="High")["staged"]).read_text())["acli_payload"]
        self.assertEqual(payload["additionalAttributes"]["priority"], {"name": "High"})
        ac = payload["additionalAttributes"]["customfield_10042"]
        self.assertEqual(" ".join(texts(ac)), "131 is refused with an error")
        self.assertIn("131 is refused with an error", " ".join(texts(payload["description"])))  # still in the body

    def test_bad_input_is_refused(self):
        self.md.write_text("no title line\n\nbody")
        with self.assertRaisesRegex(core.BadInput, "first line"):
            self.stage()
        self.md.write_text(TICKET)
        self.config(app="x")  # no jiraProject
        with self.assertRaisesRegex(core.BadInput, "Jira project"):
            self.stage()
        with self.assertRaisesRegex(core.BadInput, "Jira project"):
            self.stage(jira_project="not a key")
        self.assertEqual(self.stage(jira_project="ab")["project"], "AB")
        with self.assertRaisesRegex(core.BadInput, "summary"):
            self.md.write_text("# " + "x" * 300 + "\n\nbody")
            self.stage(jira_project="AB")

    def test_a_secret_file_named_in_the_text_is_never_offered_as_an_attachment(self):
        """#72 E9: every existing file a ticket names was listed to attach by hand, a key or the qa-sdet config too."""
        key = self.home / ".ssh/id_ed25519"
        key.parent.mkdir(parents=True)
        key.write_text("not a real key\n")
        _, found, _ = bug_ticket.strip_local_refs(f"Seen after copying {key} in step 2.", [self.proj])
        self.assertEqual(found, [str(key)])
        self.assertEqual(bug_ticket._attachments(found), [])
        self.md.write_text(f"# Speed field accepts 131\n\nSeen after copying {key}.\n")
        self.assertEqual(self.stage()["manual_attachments"], [])

    def test_a_run_bug_brings_its_evidence_to_attach(self):
        """#72 E10: jira-bug-ticket.md keeps local paths out of the ticket, so a ticket written as it says staged no
        file to attach and bug-submit listed none: `--run <folder> --bug BUG-n` lists the bug's own evidence."""
        bug = {"route": "/form", "title": "Speed accepts 131", "severity": "HIGH", "classification": "CONFIRMED"}
        d = self.rundir("PROJ-1", plan=PLAN1, runs=[("form", {**RUN1, "bugs": [bug]})])
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n\nbody\n")
        for name in ("evidence/BUG-1.png", "evidence/BUG-1.webm", "repro/BUG-1.spec.ts"):
            (d / name).write_bytes(b"x")
        self.md.write_text("# Speed field accepts 131\n\nIt saves 131.\n")
        self.assertEqual(self.stage()["manual_attachments"], [])
        out = self.stage(run=str(d), bug="BUG-1")
        want = [str((d / x).resolve()) for x in ("evidence/BUG-1.png", "evidence/BUG-1.webm", "repro/BUG-1.spec.ts")]
        self.assertEqual(out["manual_attachments"], want)
        self.assertEqual(json.loads(Path(out["staged"]).read_text())["meta"]["manual_attachments"], want)
        self.assertEqual(self.stage(run=str(d), bug="1")["manual_attachments"], want)
        with self.assertRaisesRegex(core.BadInput, "bug-stage: not a bug id"):
            self.stage(run=str(d), bug="x")
        with self.assertRaisesRegex(core.BadInput, "bug-stage"):
            self.stage(run=str(self.t / "nowhere"), bug="BUG-1")

    def test_a_linked_bug_drafts_folder_is_refused(self):
        os.rename(self.drafts, self.t / "elsewhere")
        self.drafts.symlink_to(self.t / "elsewhere")
        self.md = self.t / "elsewhere/speed.md"
        with self.assertRaisesRegex(core.BadInput, "link"):
            self.stage()

    def test_discard_removes_an_unsubmitted_draft_only(self):
        staged = Path(self.stage()["staged"])
        self.assertTrue(bug_ticket.discard_staged(self.proj, staged))
        self.assertFalse(staged.exists())
        outside = self.t / "x.json"
        outside.write_text("{}")
        with self.assertRaisesRegex(core.BadInput, "bug-drafts"):
            bug_ticket.discard_staged(self.proj, outside)
        staged = Path(self.stage()["staged"])
        env = json.loads(staged.read_text())
        staged.write_text(json.dumps({**env, "submitted_key": "PROJ-9"}))
        with self.assertRaisesRegex(core.BadInput, "PROJ-9"):
            bug_ticket.discard_staged(self.proj, staged)


def acli_says(*answers):
    """A subprocess.run that answers each acli call in turn: (exit code, stdout, stderr)."""
    calls = []

    def run(argv, **kw):
        calls.append(list(argv))
        code, out, err = answers[min(len(calls), len(answers)) - 1]
        return subprocess.CompletedProcess(argv, code, out, err)

    return run, calls


class Submit(Staging):
    def submit(self, staged, confirm, *answers):
        run, calls = acli_says(*answers or [(0, json.dumps({"key": "PROJ-42"}), "")])
        with mock.patch("shutil.which", return_value="/usr/bin/acli"), mock.patch("subprocess.run", side_effect=run):
            try:
                return bug_ticket.submit_ticket(self.proj, staged, confirm), calls
            except core.BadInput as e:
                return str(e), calls

    def test_the_approved_ticket_is_created_once_and_its_key_reported(self):
        self.config(app="x", jiraProject="PROJ", jiraBaseUrl="https://jira.example", jiraBugLinkType="Blocks")
        out = self.stage(link="PROJ-1", bug_hash="f1ba5beb8c76")
        staged = Path(out["staged"])
        con = core.connect()
        con.execute("INSERT INTO bugs(hash, title, status) VALUES('f1ba5beb8c76', 't', 'OPEN')")
        con.commit()
        con.close()
        done, calls = self.submit(staged, out["approval_hash"], (0, json.dumps({"key": "PROJ-42"}), ""), (0, "{}", ""))
        self.assertEqual((done["key"], done["url"]), ("PROJ-42", "https://jira.example/browse/PROJ-42"))
        create = calls[0]
        self.assertEqual(create[1:5], ["jira", "workitem", "create", "--from-json"])
        self.assertEqual(calls[1][1:5], ["jira", "workitem", "link", "create"])
        self.assertIn("PROJ-1", calls[1])
        self.assertEqual(done["link"], "linked to PROJ-1 (Blocks)")
        self.assertIn("FILED", done["memory"])
        con = core.connect()
        self.assertEqual(con.execute("SELECT status, jira_key FROM bugs").fetchone()[:], ("FILED", "PROJ-42"))
        con.close()
        self.assertEqual(json.loads(staged.read_text())["submitted_key"], "PROJ-42")
        self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o600)
        self.assertFalse(list(self.drafts.glob(".*acli*")))  # the payload file is gone
        again, calls = self.submit(staged, out["approval_hash"])
        self.assertIn("already submitted as PROJ-42", again)
        self.assertEqual(calls, [])

    def test_nothing_reaches_jira_unless_the_approved_ticket_is_unchanged(self):
        out = self.stage()
        staged = Path(out["staged"])
        said, calls = self.submit(staged, "0" * 16)
        self.assertIn("approval", said)
        self.assertEqual(calls, [])
        env = json.loads(staged.read_text())
        env["acli_payload"]["summary"] = "changed after the review"
        staged.write_text(json.dumps(env))
        said, calls = self.submit(staged, out["approval_hash"])
        self.assertIn("changed since", said)
        self.assertEqual(calls, [])
        staged.write_text(json.dumps({**env, "acli_payload": json.loads(json.dumps(env["acli_payload"]))}))
        link = self.drafts / "link.json"
        link.symlink_to(staged)
        said, calls = self.submit(link, out["approval_hash"])
        self.assertIn("bug-drafts", said)
        self.assertEqual(calls, [])

    def test_a_live_run_blocks_submission(self):
        out = self.stage()
        (self.home / ".active").write_text(json.dumps({"run_dir": str(self.home / "PROJ-1"), "expires": 9e9}))
        import time

        (self.home / ".active").write_text(
            json.dumps({"run_dir": str(self.home / "PROJ-1"), "expires": time.time() + 600})
        )
        said, calls = self.submit(Path(out["staged"]), out["approval_hash"])
        self.assertIn("run is live", said)
        self.assertEqual(calls, [])

    def test_a_failure_is_reported_as_it_is_and_nothing_is_marked(self):
        out = self.stage()
        staged = Path(out["staged"])
        for answer, word in (
            ((1, "", "HTTP 400: Field 'priority' cannot be set"), "priority"),
            ((0, "created, but no key here", ""), "no ticket key"),
        ):
            said, calls = self.submit(staged, out["approval_hash"], answer)
            self.assertIn(word, said)
            self.assertEqual(len(calls), 1)
            self.assertIsNone(json.loads(staged.read_text())["submitted_key"])
        for n, shape in enumerate(({"issue": {"key": "PROJ-7"}}, {"workItem": {"key": "PROJ-8"}})):
            self.md = self.drafts / f"shape-{n}.md"  # a ticket once submitted is never staged over
            self.md.write_text(TICKET)
            staged = Path(self.stage()["staged"])
            done, _ = self.submit(staged, out["approval_hash"], (0, json.dumps(shape), ""))
            self.assertEqual(done["key"], next(iter(shape.values()))["key"])


class Context(Base):
    def setUp(self):
        super().setUp()
        self.config(app="x", jiraProject="PROJ", jiraBaseUrl="https://jira.example", jiraBugLinkType="Blocks")

    def context(self, **kw):
        with fake_acli(installed=False):  # no acli: no Jira search
            return bug_ticket.bug_context(self.proj, bug_ticket.ContextRequest(**kw))

    def test_a_run_draft_brings_its_run(self):
        bug = {"route": "/form", "title": "Speed accepts 131", "severity": "HIGH", "classification": "CONFIRMED"}
        run = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "bug": "BUG-1"}], "bugs": [bug]}
        d = self.rundir("PROJ-1", plan=PLAN1, runs=[("form", run)])
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n\nbody\n")
        (d / "evidence/BUG-1.png").write_bytes(b"png")
        (d / "evidence/BUG-1-after.png").write_bytes(b"png2")
        (d / "evidence/BUG-1.webm").write_bytes(b"")  # an interrupted video: nothing to attach
        run_folder.raw(d).mkdir(parents=True, exist_ok=True)
        (run_folder.raw(d) / "BUG-1.png").write_bytes(b"raw")  # unmodified original: never attached to Jira
        run_folder.jira_dups(d).write_text(json.dumps({"BUG-1": [{"key": "PROJ-3", "summary": "Speed 131"}]}))
        for kw in ({"file": d / "bugs/BUG-1.md"}, {"run": str(d), "bug": "BUG-1"}, {"ticket": "PROJ-1", "bug": "1"}):
            with self.subTest(kw=kw):
                ctx = self.context(**kw)
                self.assertEqual(ctx["source"]["kind"], "draft")
                self.assertEqual(ctx["run"]["bug"], "BUG-1")
                self.assertEqual(ctx["run"]["entry"]["title"], "Speed accepts 131")
                self.assertEqual([c["id"] for c in ctx["run"]["failed_cases"]], ["TC-2"])
                self.assertEqual(
                    ctx["manual_attachments"],
                    [str((d / "evidence/BUG-1.png").resolve()), str((d / "evidence/BUG-1-after.png").resolve())],
                )
                self.assertFalse(any(".data/raw" in p for p in ctx["manual_attachments"]))
                self.assertEqual(ctx["jira_duplicates"]["items"][0]["key"], "PROJ-3")
                self.assertTrue(ctx["audit_warnings"])  # the draft lacks bug-draft.md's sections
                self.assertEqual(ctx["jira_config"]["link_type"], "Blocks")
                self.assertEqual(ctx["link_ticket"], "PROJ-1")

    def test_a_drafts_title_off_its_first_line_is_still_its_title(self):
        """qa-bug reads a draft as REPORT.md does: its first `# ` line is the title wherever it is. The audit still
        warns that the format puts it on line 1."""
        d = self.rundir("PROJ-1", plan=PLAN1, runs=[("form", RUN1)])
        (d / "bugs/BUG-1.md").write_text("\n\n# Speed accepts 131\n\n## Steps to reproduce\n1. Open\n")
        ctx = self.context(file=d / "bugs/BUG-1.md")
        self.assertEqual(ctx["source"]["title"], "Speed accepts 131")
        self.assertIn("draft starts with a blank line: put its '# <title>' on line 1", ctx["audit_warnings"])

    def test_a_report_or_a_description_takes_its_title_from_its_first_line_only(self):
        """Only a run's draft is read leniently: in a report or a description a `# ` line further down is a fenced
        comment or a section (`# Steps`), never the Jira summary or the duplicate search's title."""
        md = self.proj / "notes/bug.md"
        md.parent.mkdir(parents=True)
        md.write_text("Zones total reads NaN after a save\n\n```sh\n# install deps first\n```\n\n# Steps\n1. Save\n")
        self.assertEqual(self.context(file=md)["source"]["title"], "Zones total reads NaN after a save")
        md.write_text("# Zones total reads NaN\n\n# Steps\n")
        self.assertEqual(self.context(file=md)["source"]["title"], "Zones total reads NaN")
        q = self.context(query="the zones total reads NaN\n# Steps\n1. Save")
        self.assertEqual(q["source"]["title"], "the zones total reads NaN")

    def test_a_run_in_tickets_is_named_by_its_folder_name_alone(self):
        d = self.rundir("tickets/PROJ-2-speed-form", plan=PLAN1, runs=[("form", RUN1)])
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n\nbody\n")
        for kw in (
            {"run": d.name, "bug": "BUG-1"},
            {"run": "tickets/" + d.name, "bug": "1"},
            {"ticket": "PROJ-2", "bug": "1"},
        ):
            with self.subTest(kw=kw):
                self.assertEqual(Path(self.context(**kw)["source"]["path"]).resolve(), (d / "bugs/BUG-1.md").resolve())
        self.rundir(d.name)  # the same name at qa-out's top too: the user names which
        with self.assertRaisesRegex(core.BadInput, "two folders"):
            self.context(run=d.name, bug="BUG-1")

    def test_a_markdown_report_and_a_description(self):
        md = self.proj / "notes/bug.md"
        md.parent.mkdir(parents=True)
        token = "Bearer " + "abcdefghij" * 3
        md.write_text(
            f"# Zones list shows NaN\n\nOn /zones the total reads NaN. Authorization: {token}\n![x](shot.png)"
        )
        (md.parent / "shot.png").write_bytes(b"png")
        ctx = self.context(file=md)
        self.assertEqual(ctx["source"]["kind"], "markdown")
        self.assertNotIn(token, json.dumps(ctx))
        self.assertIn("/zones", ctx["routes"])
        self.assertEqual(ctx["manual_attachments"], [str((md.parent / "shot.png").resolve())])
        self.assertFalse(ctx["memory"]["db"])
        self.assertFalse(Path(os.environ["QA_MEM_DB"]).exists())  # read-only: no DB made
        self.assertFalse(ctx["jira_duplicates"]["searched"])
        text = self.context(query="the zones total reads NaN", route="/zones")
        self.assertEqual((text["source"]["kind"], text["routes"]), ("text", ["/zones"]))
        self.assertFalse(self.home.exists())  # nothing written

    def test_secret_files_are_never_read(self):
        for name in (".env", "id_rsa.pem", "credentials.json", ".env.local"):
            f = self.proj / name
            f.write_text("SECRET=1")
            with self.subTest(name), self.assertRaisesRegex(core.BadInput, "secret"):
                self.context(file=f)


class TheMergedBug(Base):
    """bug-context and dup-check read a draft's bug and its failed cases from the folder's merged results
    (results.folder_results): the bug its sightings make, and every case that names it, by its id or its hash."""

    def setUp(self):
        super().setUp()
        self.config(app="x", jiraProject="PROJ")
        bug = {"title": "Speed accepts 131", "symptom": "131 saved", "classification": "CONFIRMED"}
        drafted = {**bug, "route": "/form", "severity": "MEDIUM", "draft_path": "bugs/BUG-1.md"}
        self.h = results.stored_hash(drafted)[:12]
        seen = {**bug, "route": "/list", "severity": "HIGH", "hash": self.h}  # re-sighted by its hash, no draft
        plan = {**PLAN1, "cases": [PLAN1["cases"][0], {**PLAN1["cases"][1], "route": "/list"}]}
        form = {**RUN1, "cases": [{"id": "TC-1", "status": "FAIL", "actual": "131 saved", "bug": "BUG-1"}]}
        lst = {**RUN1, "target": "/list", "cases": [{"id": "TC-2", "status": "FAIL", "actual": "131", "bug": self.h}]}
        runs = [("form", {**form, "bugs": [drafted]}), ("list", {**lst, "bugs": [seen]})]
        self.d = self.rundir("PROJ-1", plan=plan, runs=runs)
        (self.d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n\n**Route:** /form\n\n## Actual\n131 saved.\n")

    def test_bug_context_reads_the_merged_bug_and_every_case_naming_it(self):
        code, out, err = cli("bug-context", str(self.proj), "--run", str(self.d), "--bug", "BUG-1", "--no-dup-check")
        self.assertEqual(code, 0, err)
        run = json.loads(out)["run"]
        self.assertEqual([c["id"] for c in run["failed_cases"]], ["TC-1", "TC-2"])  # TC-2 names it by its hash
        self.assertEqual(run["entry"]["severity"], "HIGH")  # the highest of its sightings
        self.assertEqual(run["entry"]["seen_on"], ["/list", "/list"])
        self.assertTrue(run["entry"]["hash"].startswith(self.h), run["entry"])

    def test_a_route_filled_from_the_runs_target_comes_after_the_page_the_draft_or_route_names(self):
        """A merged bug's route is its run's target when its entry recorded none: that guess comes after the page the
        draft or --route names, so memory's lookup goes to the bug's own page; with neither, it is the only route."""
        run = {**RUN1, "target": "/list", "cases": [], "bugs": [{"title": "Zone list empties", "symptom": "empty"}]}
        d = self.rundir("PROJ-2", plan=PLAN1, runs=[("list", run)])
        draft = d / "bugs/BUG-1.md"
        for text, kw, first in (
            ("# Zone list empties\n\n**Route:** /zones/7\n", {}, "/zones/:id"),  # as memory spells it
            ("# Zone list empties\n\nbody\n", {"route": "/zones/7"}, "/zones/7"),
            ("# Zone list empties\n\nbody\n", {}, "/list"),
        ):
            with self.subTest(text=text, kw=kw):
                draft.write_text(text)
                with fake_acli(installed=False):
                    ctx = bug_ticket.bug_context(self.proj, bug_ticket.ContextRequest(file=draft, **kw))
                self.assertEqual(ctx["routes"][0], first)
                self.assertIn("/list", ctx["routes"])
        # a route the entry recorded itself still comes first
        ctx = bug_ticket.bug_context(self.proj, bug_ticket.ContextRequest(run=str(self.d), bug="BUG-1", route="/x"))
        self.assertEqual(ctx["routes"][0], "/form")

    def test_dup_check_and_bug_context_search_jira_with_the_same_bug_and_cases(self):
        searched = []
        real = jira_dups.extract_signals

        def spy(*args, **kw):
            searched.append((kw["entry"], [c["id"] for c in kw["failed_cases"]]))
            return real(*args, **kw)

        with mock.patch.object(jira_dups, "extract_signals", spy), fake_acli(returns=done(0, out="[]")):
            for argv in (
                ("dup-check", str(self.d), "--all", "--no-report"),
                ("dup-check", str(self.d), "BUG-1", "--search", "zone ceiling"),
                ("bug-context", str(self.proj), "--run", str(self.d), "--bug", "BUG-1"),
            ):
                with self.subTest(argv=argv[:3]):
                    code, _, err = cli(*argv)
                    self.assertEqual(code, 0, err)
        self.assertEqual([cases for _, cases in searched], [["TC-1", "TC-2"]] * 3)
        entries = [entry for entry, _ in searched]
        self.assertEqual(entries[0]["severity"], "HIGH")
        self.assertEqual(entries[1:], entries[:1] * 2)


class Cli(Staging):
    def test_the_commands(self):
        code, out, err = cli("bug-stage", str(self.proj), str(self.md))
        self.assertEqual(code, 0, err)
        staged = json.loads(out)["staged"]
        code, out, _ = cli("bug-context", str(self.proj), "--query", "speed accepts 131", "--no-dup-check")
        self.assertEqual((code, json.loads(out)["source"]["kind"]), (0, "text"))
        self.assertEqual(cli("bug-stage", str(self.proj), "--discard", staged)[0], 0)
        self.assertFalse(Path(staged).exists())
        self.assertEqual(cli("bug-submit", str(self.proj), staged)[0], 2)  # no --confirm-hash
        self.assertEqual(cli("bug-context", str(self.proj))[0], 2)  # nothing to work from
        for half in (("--run", str(self.proj)), ("--bug", "BUG-1")):  # a run's bug: the folder and the id, together
            self.assertEqual(cli("bug-stage", str(self.proj), str(self.md), *half)[0], 2)


class ReviewFixes(Submit):
    """Found by the review of 0.38's first cut."""

    def test_credential_files_and_non_text_files_are_never_read(self):
        home = Path(os.environ["HOME"])
        for rel in (".config/gcloud/application_default_credentials.json", ".git-credentials", ".config/gh/hosts.yml",
                    ".claude/.credentials.json", "notes/bug.json"):  # fmt: skip
            f = home / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("refresh_token=x")
            with self.subTest(rel), self.assertRaisesRegex(core.BadInput, "secret|Markdown or text"):
                bug_ticket.bug_context(self.proj, bug_ticket.ContextRequest(file=f))

    def test_the_approval_covers_the_link_and_the_memory_bug(self):
        out = self.stage(link="PROJ-1", bug_hash="f1ba5beb8c76")
        staged = Path(out["staged"])
        env = json.loads(staged.read_text())
        env["meta"]["link_ticket"] = "PROJ-666"
        staged.write_text(json.dumps(env))
        said, calls = self.submit(staged, out["approval_hash"])
        self.assertIn("changed since", said)
        self.assertEqual(calls, [])

    def test_a_submitted_ticket_is_never_staged_over(self):
        out = self.stage()
        self.submit(Path(out["staged"]), out["approval_hash"])
        with self.assertRaisesRegex(core.BadInput, "PROJ-42"):
            self.stage()

    def test_an_unconfirmed_create_is_never_sent_again_blindly(self):
        out = self.stage()
        staged = Path(out["staged"])

        def slow(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 60)

        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch("subprocess.run", side_effect=slow),
            self.assertRaisesRegex(core.BadInput, "may have been created"),
        ):
            bug_ticket.submit_ticket(self.proj, staged, out["approval_hash"])
        said, calls = self.submit(staged, out["approval_hash"])
        self.assertIn("check Jira", said)
        self.assertEqual(calls, [])

    def test_a_submit_stopped_while_acli_runs_is_unconfirmed_and_a_clear_failure_is_not(self):
        """Found by the audit: the mark was written only once acli had answered, so a submit stopped mid-call (Esc,
        Ctrl-C, a closed terminal) left none, and the next one filed the ticket a second time."""
        out = self.stage()
        staged = Path(out["staged"])
        before = staged.read_text()
        # acli never started, or Jira refused the ticket: nothing to check, the staged ticket as it was
        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch("subprocess.run", side_effect=OSError("Exec format error")),
            self.assertRaisesRegex(core.BadInput, "nothing sent"),
        ):
            bug_ticket.submit_ticket(self.proj, staged, out["approval_hash"])
        self.assertEqual(staged.read_text(), before)
        self.assertIn("priority", self.submit(staged, out["approval_hash"], (1, "", "HTTP 400: priority"))[0])
        self.assertEqual(staged.read_text(), before)

        def stopped(argv, **kw):
            self.assertTrue(json.loads(staged.read_text())["unconfirmed"])  # on disk before acli runs
            raise KeyboardInterrupt

        with (
            mock.patch("shutil.which", return_value="/usr/bin/acli"),
            mock.patch("subprocess.run", side_effect=stopped),
            self.assertRaises(KeyboardInterrupt),
        ):
            bug_ticket.submit_ticket(self.proj, staged, out["approval_hash"])
        self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o600)
        said, calls = self.submit(staged, out["approval_hash"])
        self.assertIn("check Jira", said)
        self.assertEqual(calls, [])

    def test_the_key_is_the_new_tickets_not_a_word_that_looks_like_one(self):
        self.assertEqual(bug_ticket._created_key("Created. Encoding UTF-8", "PROJ", ""), "")
        self.assertEqual(bug_ticket._created_key("Work item PROJ-12 created", "PROJ", "see PROJ-12"), "")
        self.assertEqual(bug_ticket._created_key("Work item PROJ-77 created", "PROJ", "see PROJ-12"), "PROJ-77")
        self.assertEqual(bug_ticket._created_key(json.dumps({"result": {"key": "PROJ-9"}}), "PROJ", ""), "PROJ-9")
        # #119(1): never read nested fields.parent.key or a multi-item list or a key echoed from sent payload
        nested_parent = json.dumps({"id": "10001", "fields": {"parent": {"key": "PROJ-1"}}})
        self.assertEqual(bug_ticket._created_key(nested_parent, "PROJ", '{"parentIssueId": "PROJ-1"}'), "")
        self.assertEqual(bug_ticket._created_key(nested_parent, "PROJ", ""), "")
        self.assertEqual(bug_ticket._created_key(json.dumps([{"key": "PROJ-1"}, {"key": "PROJ-42"}]), "PROJ", ""), "")
        self.assertEqual(bug_ticket._created_key(json.dumps({"key": "PROJ-1"}), "PROJ", "parent PROJ-1"), "")

    def test_memory_db_error_after_create_still_returns_created_ticket(self):
        """#119(2): a locked DB in _after_create reports the memory error without hiding the created ticket."""
        self.config(app="x", jiraProject="PROJ", jiraBaseUrl="https://jira.example", jiraBugLinkType="Blocks")
        out = self.stage(link="PROJ-1", bug_hash="f1ba5beb8c76")
        con = core.connect()
        con.execute("INSERT INTO bugs(hash, title, status) VALUES('f1ba5beb8c76', 't', 'OPEN')")
        con.commit()
        con.close()
        with mock.patch(
            "qa_sdet.bug_memory.set_status", side_effect=core.sqlite3.OperationalError("database is locked")
        ):
            done, _ = self.submit(
                Path(out["staged"]), out["approval_hash"], (0, json.dumps({"key": "PROJ-77"}), ""), (0, "{}", "")
            )
        self.assertEqual((done["key"], done["url"]), ("PROJ-77", "https://jira.example/browse/PROJ-77"))
        self.assertEqual(done["link"], "linked to PROJ-1 (Blocks)")
        self.assertIn("database is locked", done["memory"])
        self.assertIn("qa-mem bug-status f1ba5beb8c76 FILED PROJ-77", done["memory"])

    def test_stage_echoes_jira_fields_and_hashes_link_type(self):
        """#121(2): bug-stage returns fields for word-for-word review and freezes jiraBugLinkType in approval_hash."""
        self.config(
            app="x",
            jiraProject="PROJ",
            jiraBaseUrl="https://jira.example",
            jiraBugLinkType="Blocks",
            jiraBugAcField="customfield_10042",
        )
        self.md.write_text(TICKET + "\n## Acceptance Criteria\n\n- rejects 131\n")
        out = self.stage(
            parent="PROJ-10", link="PROJ-1", labels=("qa", "speed"), priority="High", bug_hash="abcd12345678"
        )
        self.assertEqual(
            out["fields"],
            {
                "type": "Bug",
                "labels": ["qa", "speed"],
                "parent": "PROJ-10",
                "priority": "High",
                "link": "PROJ-1",
                "link_type": "Blocks",
                "ac_field": "customfield_10042",
                "bug_hash": "abcd12345678",
            },
        )
        # changing config jiraBugLinkType after staging must NOT change what gets linked on submit
        self.config(app="x", jiraProject="PROJ", jiraBaseUrl="https://jira.example", jiraBugLinkType="Relates")
        done, calls = self.submit(
            Path(out["staged"]), out["approval_hash"], (0, json.dumps({"key": "PROJ-78"}), ""), (0, "{}", "")
        )
        self.assertEqual(done["link"], "linked to PROJ-1 (Blocks)")
        self.assertIn("Blocks", calls[1])
        # tampering meta.link_type invalidates approval_hash
        self.md = self.drafts / "speed2.md"
        self.md.write_text(TICKET)
        out2 = self.stage(link="PROJ-1")
        staged2 = Path(out2["staged"])
        env = json.loads(staged2.read_text())
        env["meta"]["link_type"] = "Duplicates"
        staged2.write_text(json.dumps(env))
        said, calls2 = self.submit(staged2, out2["approval_hash"])
        self.assertIn("changed since", said)
        self.assertEqual(calls2, [])

    def test_more_local_paths_leave_the_description_and_the_summary(self):
        here = self.t / "workspace/app"
        here.mkdir(parents=True)
        (here / "x.log").write_text("x")
        for text in ("./evidence/BUG-1.png", "qa-out/QA-1-x/evidence/BUG-1.png", "file:/home/bob/a.txt",
                     "path:/home/bob/a.txt", "$HOME/a.txt", f"{here}/x.log"):  # fmt: skip
            with self.subTest(text):
                md, found, _ = bug_ticket.strip_local_refs(f"see {text} now", [])
                self.assertEqual(len(found), 1, md)
                self.assertNotIn("/", md.replace("see ", "").replace(" now", ""))
        md, found, _ = bug_ticket.strip_local_refs("POST /api/zones/7 returns 500 on /form", [])
        self.assertEqual((md, found), ("POST /api/zones/7 returns 500 on /form", []))  # API paths and routes stay
        self.md.write_text("# Crash reading /home/bob/secret-project/file.csv\n\nbody")
        self.assertEqual(self.stage()["summary"], "Crash reading file.csv")

    def test_marks_jira_takes(self):
        doc = bug_ticket.markdown_to_adf("**`npm test`** and *see _this_ now*")
        marks = [[m["type"] for m in n.get("marks", [])] for n in doc["content"][0]["content"]]
        self.assertIn(["code"], marks)  # code takes no other mark but a link
        self.assertTrue(all(len(m) == len(set(m)) for m in marks))

    def test_odd_input_is_fast_and_never_crashes(self):
        import time

        for text in ("## a" + " " * 5000 + "x", "[" * 59000, "![s](data:image/png;base64," + "A" * 5000 + ")",
                     "[t](/tmp/" + "a" * 400 + ")", "\n".join("  " * k + "- x" for k in range(1200)),
                     "*" * 20000, "_" * 20000):  # fmt: skip
            with self.subTest(text[:12]):
                t = time.monotonic()
                md, _, _ = bug_ticket.strip_local_refs(text, [self.proj])
                bug_ticket.markdown_to_adf(md)
                self.assertLess(time.monotonic() - t, 2)
        self.assertNotIn("base64", bug_ticket.strip_local_refs("![s](data:image/png;base64,AAAA)", [])[0])

    def test_everything_the_context_returns_is_scrubbed(self):
        token = "abcdefghij" * 3  # in the shapes the scrubber knows: a header, a URL's token
        (self.proj / "qa-rules.md").write_text(f"use Authorization: Bearer {token}")
        ctx = bug_ticket.bug_context(
            self.proj, bug_ticket.ContextRequest(query="x", route=f"/a?access_token={token}", dup_check=False)
        )
        self.assertNotIn(token, json.dumps(ctx))


class DuplicateDetection(Base):
    """Unified context-aware duplicate search in `qa-mem bug-context`."""

    def setUp(self):
        super().setUp()
        self.config(app="x", jiraProject="PROJ", jiraBaseUrl="https://jira.example", jiraBugLinkType="Blocks")

    def _mock_acli(self, calls, *, open_hits=(), resolved_hits=(), views=None):
        views = views or {}

        def run(argv, **kw):
            calls.append(list(argv))
            if argv[1:4] == ["jira", "workitem", "search"]:
                jql = argv[argv.index("--jql") + 1]
                items = list(resolved_hits) if "statusCategory = Done" in jql else list(open_hits)
                return subprocess.CompletedProcess(argv, 0, json.dumps(items), "")
            if argv[1:4] == ["jira", "workitem", "view"]:
                key = argv[4]
                payload = views.get(
                    key,
                    {
                        "key": key,
                        "fields": {
                            "summary": f"Summary {key}",
                            "description": "Full defect description",
                            "status": {"name": "Open", "statusCategory": {"key": "new"}},
                            "resolution": None,
                            "issuetype": {"name": "Bug"},
                            "priority": {"name": "High"},
                            "labels": ["zones"],
                            "components": [{"name": "api"}],
                            "issuelinks": [],
                            "updated": "2026-11-28T10:00:00Z",
                        },
                    },
                )
                return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")
            raise AssertionError(f"unexpected acli call: {argv}")

        return run

    def test_uses_full_body_context_excludes_own_tickets_and_honors_jira_project_override(self):
        self.config(app="x")  # no jiraProject in config
        bug = {
            "route": "/zones",
            "title": "Zone max value saves 131",
            "endpoint": "POST /api/zones",
            "symptom": "payload persists 131",
            "severity": "HIGH",
            "classification": "CONFIRMED",
        }
        run = {**RUN1, "cases": [{"id": "TC-2", "status": "FAIL", "bug": "BUG-1"}], "bugs": [bug]}
        d = self.rundir("PROJ-1", plan=PLAN1, runs=[("zones", run)])
        (d / "bugs/BUG-1.md").write_text(
            "# Zone max value saves 131\n\n**Route:** /zones\n\n## Actual Behavior\n"
            "Payload persists 131.\n\n## Evidence\n- Network: POST /api/zones → 500\n- Console: TypeError: bad limit\n"
        )
        calls = []
        open_hits = [
            {
                "key": "PROJ-1",
                "fields": {"summary": "Self bug", "status": {"name": "Open", "statusCategory": {"key": "new"}}},
            },
            {
                "key": "OPS-88",
                "fields": {
                    "summary": "Velocity ceiling ignored",
                    "status": {"name": "Open", "statusCategory": {"key": "new"}},
                },
            },
        ]
        with (
            fake_acli(self._mock_acli(calls, open_hits=open_hits)),
        ):
            code, out, err = cli(
                "bug-context",
                str(self.proj),
                "--run",
                str(d),
                "--bug",
                "BUG-1",
                "--jira-project",
                "OPS",
                "--search",
                "velocity ceiling",
            )
        self.assertEqual(code, 0, err)
        ctx = json.loads(out)
        dups = ctx["jira_duplicates"]
        self.assertTrue(dups["searched"])
        self.assertEqual(dups["status"], "complete")
        self.assertFalse(dups["cached"])
        self.assertEqual(dups["project"], "OPS")
        self.assertIn("PROJ-1", dups["excluded_keys"])
        self.assertEqual([x["key"] for x in dups["items"]], ["OPS-88"])
        self.assertTrue(dups["items"][0]["enriched"])
        self.assertEqual(dups["items"][0]["lifecycle"], "open")
        self.assertIn("Full defect description", dups["items"][0]["description"])
        jqls = [c[c.index("--jql") + 1] for c in calls if c[1:4] == ["jira", "workitem", "search"]]
        self.assertTrue(any("project = OPS" in j for j in jqls), jqls)
        self.assertTrue(all("AND key != PROJ-1" in j for j in jqls), jqls)
        self.assertTrue(any("TypeError" in j for j in jqls), jqls)
        self.assertTrue(any('text ~ "velocity ceiling"' in j for j in jqls), jqls)

    def test_no_dup_check_bypasses_existing_cache(self):
        d = self.rundir("PROJ-1", plan=PLAN1, runs=[("form", RUN1)])
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n\nbody\n")
        v2_cache = {
            "version": 2,
            "bugs": {
                "BUG-1": {
                    "version": 2,
                    "status": "complete",
                    "checked_at": "2026-12-02T22:00:00Z",
                    "project": "PROJ",
                    "excluded_keys": ["PROJ-1"],
                    "truncated": False,
                    "errors": [],
                    "skip_reason": "",
                    "queries": [],
                    "items": [{"key": "PROJ-77", "summary": "Cached hit", "lifecycle": "open", "enriched": True}],
                    "assessment": None,
                }
            },
        }
        run_folder.jira_dups(d).write_text(json.dumps(v2_cache))
        ctx = bug_ticket.bug_context(self.proj, bug_ticket.ContextRequest(run=str(d), bug="BUG-1", dup_check=False))
        dups = ctx["jira_duplicates"]
        self.assertFalse(dups["searched"])
        self.assertEqual(dups["status"], "skipped")
        self.assertEqual(dups["why"], "disabled")
        self.assertEqual(dups["items"], [])

    def test_reuses_valid_v2_cache_and_refreshes_legacy_failed_or_search_override(self):
        d = self.rundir("PROJ-1", plan=PLAN1, runs=[("form", RUN1)])
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n\nbody\n")
        v2_ok = {
            "version": 2,
            "bugs": {
                "BUG-1": {
                    "version": 2,
                    "status": "complete",
                    "checked_at": "2026-12-02T22:00:00Z",
                    "project": "PROJ",
                    "excluded_keys": ["PROJ-1"],
                    "truncated": False,
                    "errors": [],
                    "skip_reason": "",
                    "queries": [
                        {"purpose": "open_core", "jql": "q", "count": 1, "limit": 20, "truncated": False, "error": ""}
                    ],
                    "items": [{"key": "PROJ-77", "summary": "Cached hit", "lifecycle": "open", "enriched": True}],
                    "assessment": None,
                }
            },
        }
        run_folder.jira_dups(d).write_text(json.dumps(v2_ok))
        calls = []
        with (
            fake_acli(self._mock_acli(calls)),
        ):
            ctx = bug_ticket.bug_context(self.proj, bug_ticket.ContextRequest(run=str(d), bug="BUG-1"))
        self.assertTrue(ctx["jira_duplicates"]["cached"])
        self.assertEqual(calls, [])  # valid v2 cache reused without hitting acli

        # Passing --search bypasses cache and searches live
        open_hit = [
            {
                "key": "PROJ-90",
                "fields": {"summary": "New synonym hit", "status": {"name": "Open", "statusCategory": {"key": "new"}}},
            }
        ]
        with (
            fake_acli(self._mock_acli(calls, open_hits=open_hit)),
        ):
            ctx2 = bug_ticket.bug_context(
                self.proj, bug_ticket.ContextRequest(run=str(d), bug="BUG-1", searches=("velocity",))
            )
        self.assertFalse(ctx2["jira_duplicates"]["cached"])
        self.assertTrue(calls)

        # Legacy v1 or failed cache triggers fresh live search when acli is present
        for bad_cache in (
            {"BUG-1": [{"key": "PROJ-3", "summary": "Old shallow"}]},
            {
                "version": 2,
                "bugs": {
                    "BUG-1": {"version": 2, "status": "failed", "project": "PROJ", "errors": ["err"], "items": []}
                },
            },
        ):
            run_folder.jira_dups(d).write_text(json.dumps(bad_cache))
            calls.clear()
            with (
                fake_acli(self._mock_acli(calls, open_hits=open_hit)),
            ):
                ctx3 = bug_ticket.bug_context(self.proj, bug_ticket.ContextRequest(run=str(d), bug="BUG-1"))
            self.assertFalse(ctx3["jira_duplicates"]["cached"])
            self.assertEqual(ctx3["jira_duplicates"]["items"][0]["key"], "PROJ-90")

    def test_multi_project_folder_does_not_reuse_single_project_cache(self):
        multi_plan = {
            **PLAN1,
            "tickets": [
                {"key": "PROJ-1", "summary": "Speed field"},
                {"key": "OPS-2", "summary": "Companion ops task"},
            ],
        }
        d = self.rundir("PROJ-1", plan=multi_plan, runs=[("form", RUN1)])
        (d / "bugs/BUG-1.md").write_text("# Speed accepts 131\n\nbody\n")
        single_proj_cache = {
            "version": 2,
            "bugs": {
                "BUG-1": {
                    "version": 2,
                    "status": "complete",
                    "checked_at": "2026-12-02T22:00:00Z",
                    "project": "PROJ",
                    "excluded_keys": ["PROJ-1", "OPS-2"],
                    "truncated": False,
                    "errors": [],
                    "skip_reason": "",
                    "queries": [
                        {"purpose": "open_core", "jql": "q", "count": 0, "limit": 20, "truncated": False, "error": ""}
                    ],
                    "items": [],
                    "assessment": None,
                }
            },
        }
        run_folder.jira_dups(d).write_text(json.dumps(single_proj_cache))
        calls = []
        with (
            fake_acli(self._mock_acli(calls)),
        ):
            ctx = bug_ticket.bug_context(self.proj, bug_ticket.ContextRequest(run=str(d), bug="BUG-1"))
        self.assertFalse(ctx["jira_duplicates"]["cached"])
        self.assertEqual(ctx["jira_duplicates"]["project"], "PROJ,OPS")
        self.assertTrue(calls)

    def test_archived_ticket_draft_keeps_run_context_attachments_and_run_scoped_stage_name(self):
        """Archived ticket drafts under qa-out/archive/<KEY>-<slug>/bugs/ keep full run context and run-scoped stage name."""
        self.config(jiraProject="PROJ", jiraKeyPrefix="PROJ")
        bug = {"route": "/form", "title": "Speed accepts 131", "severity": "HIGH", "classification": "CONFIRMED"}
        run = {**RUN1, "cases": [RUN1["cases"][0], {"id": "TC-2", "status": "FAIL", "bug": "BUG-1"}], "bugs": [bug]}
        archived = self.rundir("archive/PROJ-1-login", plan=PLAN1, runs=[("form", run)])
        draft = archived / "bugs/BUG-1.md"
        draft.write_text("# Speed accepts 131\n\n## Actual\nIt saves 131.\n")
        (archived / "evidence/BUG-1.png").write_bytes(b"png")
        self.assertFalse(core.is_run_dir(archived))
        self.assertTrue(bug_ticket._is_draft_dir(archived))

        # Symlinked folder under qa-out/archive/ is never treated as a draft dir
        link = self.proj / "qa-out/archive/PROJ-1-link"
        link.symlink_to(archived)
        self.assertFalse(bug_ticket._is_draft_dir(link))

        for req in (
            bug_ticket.ContextRequest(ticket="PROJ-1", bug="BUG-1", dup_check=False),
            bug_ticket.ContextRequest(file=str(draft), dup_check=False),
        ):
            ctx = bug_ticket.bug_context(self.proj, req)
            self.assertEqual(ctx["source"]["kind"], "draft")
            self.assertIsNotNone(ctx["run"])
            self.assertEqual(ctx["run"]["tickets"], ["PROJ-1"])
            self.assertEqual(ctx["run"]["entry"]["title"], "Speed accepts 131")
            self.assertEqual([c["id"] for c in ctx["run"]["failed_cases"]], ["TC-2"])
            self.assertEqual(ctx["link_ticket"], "PROJ-1")
            self.assertIn(str((archived / "evidence/BUG-1.png").resolve()), ctx["manual_attachments"])

        staged = bug_ticket.stage_ticket(self.proj, bug_ticket.StageRequest(ticket=str(draft)))
        self.assertEqual(Path(staged["staged"]).name, "PROJ-1-login-BUG-1.json")


if __name__ == "__main__":
    unittest.main()
