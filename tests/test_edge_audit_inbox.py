"""The edge-case audit's inbox and archive findings (F1): Jira's done rule, chunked key searches that isolate a bad
key, multi-ticket folders, and --stdin's restore and output."""

import json
import unittest

from test_inbox import DONE, OPEN

from support import PLAN1, Base, cli, done, fake_acli

from qa_sdet import jira

RESOLVED_OPEN = {"name": "Resolved", "statusCategory": {"key": "indeterminate"}}


def plan_of(key):
    """PLAN1 for ticket `key`: a ticket folder's tickets are its plan's."""
    return {**PLAN1, "tickets": [{**PLAN1["tickets"][0], "key": key}]}


class DoneRule(unittest.TestCase):
    def test_a_category_says_open_whatever_the_status_name(self):
        """A team's "Resolved" or "Verified" status in the In Progress category was read as done: an open inbox
        ticket's folder was archived and a filed bug marked FIXED."""
        for name in ("Resolved", "Verified", "Closed"):
            status = {"name": name, "statusCategory": {"key": "indeterminate"}}
            self.assertEqual(jira.classify_jira_state(status)[0], "open", name)
        self.assertEqual(jira.classify_jira_state({"name": "Resolved"})[0], "resolved_fixed")  # no category: the name
        self.assertEqual(jira.classify_jira_state({"name": "Rejected"})[0], "resolved_rejected")

    def test_a_rejection_word_is_a_word_not_a_substring(self):
        for name in ("Invalidation Complete", "Cancellable Review", "Duplicates Check"):
            self.assertFalse(jira.says_rejected(name), name)
        for name in ("Closed as Duplicate", "Won't Do", "WONTFIX", "Invalid", "Cancelled", "Not a Bug", "Obsolete"):
            self.assertTrue(jira.says_rejected(name), name)


def key_search(states, bad=(), calls=None, error="Error: the value '{}' does not exist for the field 'key'"):
    """acli answering `key in (...)` searches: each key its state in `states`; a search naming a key in `bad` is refused
    whole, as Jira refuses a JQL naming one deleted key. Every ticket is the signed-in user's: the search narrowed to
    `assignee = currentUser()` answers alike."""

    def run(argv, **kw):
        if argv[0] == "git":
            return done(128)
        if calls is not None:
            calls.append(list(argv))
        jql = argv[argv.index("--jql") + 1]
        if not jql.startswith("key in ("):
            return done(0, out="[]")
        keys = jql.partition(" AND ")[0].removeprefix("key in (").removesuffix(")").split(", ")
        if hit := [k for k in keys if k in bad]:
            return done(1, err=error.format(hit[0]))
        return done(0, out=json.dumps([{"key": k, "fields": {"status": states[k]}} for k in keys if k in states]))

    return run


class ChunkedKeySearch(Base):
    def test_one_bad_key_in_a_hundred_is_named_and_the_rest_read(self):
        keys = [f"PROJ-{n}" for n in range(1, 101)]
        states = dict.fromkeys(keys, DONE)
        calls = []
        with fake_acli(key_search(states, bad=("PROJ-37",), calls=calls)):
            items, warnings, err = jira.search_keys("/usr/bin/acli", keys, "key,status")
        self.assertEqual(err, "")
        self.assertEqual(len(items), 99)
        self.assertEqual(len(warnings), 1)
        self.assertIn("PROJ-37", warnings[0])
        self.assertTrue(all(len(c[c.index("--jql") + 1].split(", ")) <= 50 for c in calls))

    def test_a_signed_out_acli_fails_the_whole_search(self):
        with fake_acli(key_search({}, bad=("PROJ-1",), error="401 Unauthorized {}")):
            items, warnings, err = jira.search_keys("/usr/bin/acli", ["PROJ-1", "PROJ-2"], "key,status")
        self.assertIn("401", err)
        self.assertEqual(items, [])

    def test_invalid_key_error_bisects_batch_and_reads_valid_keys(self):
        for err_fmt in (
            "The issue key '{}' for field 'key' is invalid.",
            "Error: invalid key '{}'",
        ):
            with self.subTest(err_fmt=err_fmt):
                self.assertEqual(jira.classify_acli_error(err_fmt.format("PROJ-99")), "query")
                self.assertFalse(jira.is_auth_error(err_fmt.format("PROJ-99")))
                states = {"PROJ-1": DONE, "PROJ-2": DONE, "PROJ-3": DONE}
                with fake_acli(key_search(states, bad=("PROJ-99",), error=err_fmt)):
                    found, warnings, err = jira.search_keys(
                        "/usr/bin/acli", ["PROJ-1", "PROJ-99", "PROJ-2", "PROJ-3"], "key,status"
                    )
                self.assertEqual(err, "")
                self.assertEqual(sorted(x["key"] for x in found), ["PROJ-1", "PROJ-2", "PROJ-3"])
                self.assertEqual(len(warnings), 1)
                self.assertIn("PROJ-99", warnings[0])

    def test_the_inbox_archives_the_other_folders_beside_a_deleted_ticket(self):
        self.config(jiraKeyPrefix="PROJ")
        a = self.rundir("tickets/PROJ-1-a", plan=PLAN1)
        gone = self.rundir("tickets/PROJ-2-gone", plan=plan_of("PROJ-2"))
        with fake_acli(key_search({"PROJ-1": DONE}, bad=("PROJ-2",))):
            code, out, err = cli("inbox", str(self.proj))
        self.assertEqual(code, 0, err)
        self.assertFalse(a.exists())
        self.assertTrue((self.home / "archive/PROJ-1-a").is_dir())
        self.assertTrue(gone.is_dir())
        self.assertIn("PROJ-2", out)


class Fields(Base):
    def test_the_inbox_search_omits_updated_and_a_cut_list_says_so(self):
        self.config(jiraKeyPrefix="PROJ")
        calls = []
        page = {"issues": [{"key": "PROJ-1", "fields": {"status": OPEN, "updated": "2026-12-01"}}], "isLast": False}

        def run(argv, **kw):
            if argv[0] == "git":
                return done(128)
            calls.append(list(argv))
            return done(0, out=json.dumps(page))

        with fake_acli(run):
            code, out, err = cli("inbox", str(self.proj))
        self.assertEqual(code, 0, err)
        # acli 1.3.40+ rejects `updated` in `workitem search --fields` ("field 'updated' is not allowed")
        self.assertNotIn("updated", calls[0][calls[0].index("--fields") + 1].split(","))
        self.assertIn("| Updated |", out)
        self.assertIn("the list may be", out.splitlines()[1])


class MultiTicketFolders(Base):
    PLAN2 = {
        **PLAN1,
        "tickets": [{**PLAN1["tickets"][0], "key": "PROJ-1"}, {**PLAN1["tickets"][0], "key": "PROJ-2"}],
    }

    def test_a_folder_moves_only_when_every_ticket_in_it_is_done(self):
        self.config(jiraKeyPrefix="PROJ")
        both = self.rundir("tickets/PROJ-1-pair", plan=self.PLAN2)
        with fake_acli(key_search({"PROJ-1": DONE, "PROJ-2": OPEN})):
            self.assertEqual(cli("inbox", str(self.proj))[0], 0)
        self.assertTrue(both.is_dir())
        with fake_acli(key_search({"PROJ-1": DONE, "PROJ-2": DONE})):
            self.assertEqual(cli("inbox", str(self.proj))[0], 0)
        self.assertFalse(both.exists())
        archived = self.home / "archive/PROJ-1-pair"
        self.assertTrue(archived.is_dir())
        with fake_acli(key_search({"PROJ-1": DONE, "PROJ-2": RESOLVED_OPEN})):
            self.assertEqual(cli("inbox", str(self.proj))[0], 0)
        self.assertTrue(both.is_dir())  # one of its tickets open again: back in tickets/


class Stdin(Base):
    def test_stdin_restores_nothing_it_cannot_verify_is_assigned_to_the_user(self):
        """--stdin's JSON says a ticket is open, never that it is assigned to the signed-in user: no archived folder
        comes back (found by the user: an inbox restored folders of other people's tickets), and the line says why."""
        self.config(jiraKeyPrefix="PROJ")
        back = self.rundir("archive/PROJ-5-back", plan=plan_of("PROJ-5"))
        stays = self.rundir("tickets/PROJ-6-stays", plan=plan_of("PROJ-6"))
        listed = [{"key": "PROJ-5", "fields": {"summary": "Back", "status": OPEN, "priority": {"name": "High"}}}]
        code, out, err = cli("inbox", str(self.proj), "--stdin", stdin=json.dumps(listed))
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(back.is_dir())
        self.assertFalse((self.home / "tickets/PROJ-5-back").exists())
        self.assertTrue(stays.is_dir())  # not listed: --stdin knows nothing of it
        lines = out.splitlines()
        nxt = next(i for i, x in enumerate(lines) if x.startswith("Next:"))
        arch = lines.index("archive: skipped restoring (--stdin cannot verify the assignee); restored nothing")
        wrote = next(i for i, x in enumerate(lines) if x.startswith("qa-mem inbox: wrote"))
        self.assertLess(nxt, arch)
        self.assertLess(arch, wrote)


if __name__ == "__main__":
    unittest.main()
