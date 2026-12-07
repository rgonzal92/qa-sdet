"""The code audit's memory-read findings (the page card, search, gaps, the code-map scan): one failing test per bug."""

import json
import os
import unittest
from unittest import mock

from support import CodeMapCase, MemBase, cli, core, git_repo, run

from qa_sdet import cards, gaps, ingest, memory


def bind_shell(con):
    """The app shell's menu binds /shell/zones to the module page /zones (one page, codemap.page_group)."""
    with con:
        con.execute(
            "INSERT INTO codemap(page,kind,label,value,file,repo,area,ts,src) VALUES(?,?,?,?,?,?,?,?,?)",
            ("/shell/zones", "route", "Zones", "module zones at /zones", "menu.json:3", "/repo", "frontend", "t", "m"),
        )
        con.execute("INSERT OR IGNORE INTO pages(route, name) VALUES('/shell/zones', 'Zones')")
        con.execute("INSERT OR IGNORE INTO pages(route, name) VALUES('/zones', 'Zones module')")


class ScanReadsCredentialFolders(CodeMapCase):
    def test_a_file_in_a_credential_folder_is_never_opened_or_listed(self):
        """Found by the code audit: codemap-scan opens every source-suffixed file git lists, also one inside a
        credential folder (.docker, .aws, .azure: source_files.SECRET_DIRS, "a file never read ... in a credential
        folder anywhere"), and lists one with a server signal for a mapper to read and quote."""
        repo = git_repo(
            self.dir / "ui",
            {
                "src/A.jsx": "export const A = () => <input data-testid='x'/>;\n",
                ".docker/config.json": '{"auths": {"registry.example.com": {}}}',
                "deploy/.aws/handler.py": "class ZoneService:\n    pass\n",
            },
        )
        opened = []
        real_open = open

        def spy(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)

        with mock.patch("builtins.open", spy):
            self.scan(repo)
        listed = [
            f
            for a in ("frontend", "backend", "tests")
            if (self.out / f"scan-{a}.json").exists()
            for r in json.loads((self.out / f"scan-{a}.json").read_text())["repos"]
            for f in r["files"]
        ]
        self.assertNotIn("deploy/.aws/handler.py", listed)
        self.assertFalse([p for p in opened if f"{os.sep}.docker{os.sep}" in p or f"{os.sep}.aws{os.sep}" in p], opened)


class CardFreshness(MemBase):
    def test_a_fact_a_spot_check_saw_on_the_deployed_build_is_not_marked_stale(self):
        """Found by the code audit: after a spot-check on a new build (ADR 0021 keeps the page row's build), the card
        marks every unpinned fact stale and says everything is from the old build, also the fact the spot-check just
        observed on the deployed build (its row: build 1.1, stale 0); `search` marks it stale too."""
        ingest.ingest(self.con, run("1.0", facts=[{"kind": "rule", "text": "Old rule A"}]))
        spot = run("1.1", facts=[{"kind": "rule", "text": "Zone name is required"}])
        spot["mode"] = "spot-check"
        ingest.ingest(self.con, spot)
        card = cards.card(self.con, "/form")
        line = next(x for x in card.splitlines() if "Zone name is required" in x)
        self.assertFalse(line.endswith(" *"), card)
        self.assertFalse(memory.search(self.con, "zone name").endswith(" *"))

    def test_a_build_scoped_fact_remembered_before_any_build_goes_stale_on_a_new_build(self):
        """Found by the code audit: `remember --build-scoped` on a page no run visited, before memory knew a build,
        stores no build; `qa-mem stale 1.44` then leaves it fresh for good. GUIDE 7.5: 'once a new build is set,
        cards still show it, marked stale (*)'."""
        self.assertEqual(cli("remember", "/zones", "rule", "Cap is 90", "--build-scoped")[0], 0)
        self.assertEqual(cli("stale", "1.44")[0], 0)
        card = cards.card(self.con, "/zones")
        line = next(x for x in card.splitlines() if "Cap is 90" in x)
        self.assertTrue(line.endswith(" *"), card)

    def test_a_locator_saved_on_an_unreadable_build_stays_on_the_card_after_a_week(self):
        """Found by the code audit: a locator a run confirmed on a page whose build it couldn't read is fresh for a
        week (locators.FRESH); after that it is on no LOCATORS line at all (_prior_lines asks only for stale rows of a
        current page), while a known build's locators stay listed as 'seen on build X; try first'."""
        ingest.ingest(
            self.con, run("unknown", locators=[{"name": "Save", "locator": "getByRole('button', { name: 'Save' })"}])
        )
        with self.con:
            self.con.execute("UPDATE locators SET last_verified='2026-01-01T00:00:00Z'")
        card = cards.card(self.con, "/form")
        self.assertIn("Save=getByRole('button', { name: 'Save' })", card)


class ShellRouteGroup(MemBase):
    def test_last_tenant_line_counts_the_module_pages_rows_it_left_out(self):
        """Found by the code audit: the card filters the facts of the page's whole group (a shell route and its module
        page) by the last tenant, but its LAST TENANT line counts only the shell route's own rows: '0 lines for other
        tenants left out' while it left out one. ADR 0016: the LAST TENANT line counts the rows it left out."""
        bind_shell(self.con)
        memory.remember(self.con, "/zones", "rule", "Tenant A cap is 90", tenant="Tenant A")
        memory.remember(self.con, "/zones", "rule", "Tenant B cap is 50", tenant="Tenant B")
        with self.con:
            core.set_meta(self.con, "tenant", "Tenant B")
        card = cards.card(self.con, "/shell/zones")
        self.assertNotIn("Tenant A cap is 90", card)
        self.assertIn("LAST TENANT: Tenant B (the last run's): 1 line for other tenants left out", card)

    def test_route_risk_says_a_bug_of_the_module_page_regressed(self):
        """Found by the code audit: prep's route_risk counts a shell route's module page in its hotspot and open bugs,
        as gaps does, but reads `regressed` from the shell route alone: gaps says 'a bug regressed', the plan's risk
        entry leaves it out."""
        bind_shell(self.con)
        with self.con:
            self.con.execute(
                "INSERT INTO bugs(hash,page,title,status,severity) VALUES('aaaabbbbcccc','/zones','t','REGRESSED','high')"
            )
        self.assertIn("a bug regressed", gaps.gaps(self.con))
        risk = gaps.route_risk(self.con, ["/shell/zones"])
        self.assertTrue(risk and risk[0].get("regressed"), risk)


if __name__ == "__main__":
    unittest.main()
