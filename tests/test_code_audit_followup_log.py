"""The follow-up pass of the code audit, reviewer C (Jira, the feedback log, the option parser, Pi): one failing test
per bug a fix in 966061e..HEAD introduced or left behind. Plain values only."""

import unittest

from support import Base, cli, core, done, fake_acli

from qa_sdet import bug_ticket, digest, jira, jira_dups, plugin_log


def _export(test):
    """The digest of the test project's whole log, as `plugin-log export --all --preview` prints it."""
    code, out, err = cli("plugin-log", "export", "--project", str(test.proj), "--all", "--preview")
    test.assertEqual(code, 0, err)
    return out


class DigestPaths(Base):
    def test_a_path_under_the_home_tilde_keeps_no_word(self):
        """Found by the follow-up pass: 91e6e9d added `~` (and `%+`) to `_PATH_RE`'s lookbehind, so a path written
        from `~/` no longer matches at its `/`; what is left is a short relative path the mask keeps whole, and a
        folder's name under the home (`~/acme-payroll/exports`) reaches the digest, where it was aliased before."""
        anon = digest.Anonymizer(self.proj, {})
        self.assertNotIn("payroll", anon.text("could not read ~/acme-payroll/exports"))
        self.assertNotIn("payroll", anon.text("could not read ~/acme-payroll"))
        home = core.ensure_qa_out(self.proj)
        plugin_log.append_event(
            home, "user_note", {"agent": "user", "kind": "bug", "text": "the export lands in ~/acme-payroll/exports"}
        )
        self.assertNotIn("payroll", _export(self))

    def test_a_configured_source_path_under_a_system_folder_is_masked_before_a_dot_or_a_dash(self):
        """Found by the follow-up pass: 91e6e9d replaces a configured path only when no name character (`.`, `-`, `_`)
        follows it; a source path under `/usr` (`/usr/local/src/acme-payroll`) at a sentence's end or before a
        sibling's suffix is then left to `_PATH_RE`, which keeps a `/usr/...` path whole, so the folder's name reaches
        the digest where it was `<src-1>` before."""
        anon = digest.Anonymizer(self.proj, {"sourcePaths": ["/usr/local/src/acme-payroll"]})
        self.assertNotIn("payroll", anon.text("cloned into /usr/local/src/acme-payroll."))
        self.assertNotIn("payroll", anon.text("read /usr/local/src/acme-payroll-admin/billing failed"))


class HandEditedLog(Base):
    def test_a_count_too_large_for_a_whole_number_is_read_without_a_traceback(self):
        """Found by the follow-up pass: 91e6e9d's `_as_written` keeps any float count, so a hand-edited run summary
        whose `turns` is `1e999` (JSON's way to write a number past a float: Python reads it as infinity) still ends
        analyze and export in OverflowError, the traceback the fix was for."""
        home = core.ensure_qa_out(self.proj)
        line = '{"ts": "2026-11-20T10:00:01Z", "type": "run_summary", "status": "BLOCKED", "turns": 1e999}\n'
        (home / plugin_log.LOG_NAME).write_text(line)
        for argv in (["analyze"], ["export", "--all", "--preview"], ["show"]):
            with self.subTest(argv=argv):
                try:
                    code, _, err = cli("plugin-log", *argv, "--project", str(self.proj))
                except Exception as e:  # noqa: BLE001 - the finding: the command raises
                    self.fail(f"plugin-log {argv[0]} raised {type(e).__name__}: {e}")
                self.assertEqual(code, 0, err)


class NoteText(Base):
    def test_a_note_whose_text_starts_with_an_option_and_an_equals_sign_is_logged(self):
        """Found by the follow-up pass: 91e6e9d reads an argument with whitespace as text only when the whitespace is
        before its first `=`, so the note `'--since=7d dropped my older events'` (one quoted argument, as the skill
        passes it) is still refused with `unknown option` and never logged."""
        core.ensure_qa_out(self.proj)
        text = "--since=7d dropped my older events"
        code, _, err = cli("plugin-log", "note", "--project", str(self.proj), text)
        self.assertEqual(code, 0, err)
        self.assertIn(text, plugin_log.show_log(self.proj))


class AcliErrors(Base):
    def test_a_jira_error_naming_a_project_whose_key_is_auth_is_no_sign_in_failure(self):
        """Found by the follow-up pass: 093011b gave ACLI_AUTH_RE word boundaries so that Jira's error for a project
        key holding AUTH is no sign-in failure, but a key that is the word itself (`AUTH`, `LOGIN`) is still one whole
        word: the duplicate check fails the search as `Jira authentication failed ... run acli jira auth login`."""
        said = "The value 'AUTH' does not exist for the field 'project'."
        self.assertEqual(jira.classify_acli_error(said), "query")
        self.config(app="x")
        with fake_acli(returns=done(1, err=said)):
            out = jira_dups.dup_query("Speed field accepts 131 on the zone form", jira_project="AUTH")
        self.assertNotIn("auth login", out)


class AdfKeepsTheApprovedText(unittest.TestCase):
    def test_a_code_block_fenced_with_four_backticks_stays_a_code_block(self):
        """Found by the follow-up pass: 093011b's fence rule refuses a backtick fence whose line holds another
        backtick, and a four-backtick fence (````json, CommonMark's fence for code that holds ```) holds one, so the
        approved code block reaches Jira as paragraphs: its `#` lines as headings, its `-` lines as a list."""
        md = "Steps:\n\n````json\n# not a heading\n- not a list\n````\n\nAfter.\n"
        types = [n["type"] for n in bug_ticket.markdown_to_adf(md)["content"]]
        self.assertEqual(types, ["paragraph", "codeBlock", "paragraph"])


if __name__ == "__main__":
    unittest.main()
