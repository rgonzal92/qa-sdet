"""Which source files may be read (qa_sdet.source_files): secret paths and names, the folders a walk skips, the
readers every source walk shares."""

import os
import unittest

from support import Base, git, git_repo

from qa_sdet import core, source_files


class SecretPaths(Base):
    """A secret store, a credential folder, qa-sdet's own data and config are never read; a repo holding them neither."""

    def setUp(self):
        super().setUp()
        self.h = self.t / "home"
        (self.h / ".ssh").mkdir(parents=True)
        core.DATA_DIR.mkdir(parents=True)
        core.CONFIG.parent.mkdir(parents=True)

    def test_secret_file_names_are_refused_by_name_wherever_they_sit(self):
        for name in (".env", "id_rsa", "cert.pem", "secrets.json", "credentials.py", "secrets.ts", "credentials.vue"):
            self.assertTrue(source_files.is_secret_path(self.t / "repo" / name), name)
        for name in ("form.jsx", "SecretsPage.tsx", "secret-santa.ts", "credentials-form.vue"):
            self.assertFalse(source_files.is_secret_path(self.t / "repo" / name), name)

    def test_a_credential_folder_and_qa_sdets_own_files_are_refused(self):
        self.assertTrue(source_files.is_secret_path(self.h / ".ssh" / "notes.md"))
        self.assertTrue(source_files.is_secret_path(self.t / "elsewhere" / ".aws" / "notes.md"))  # anywhere
        self.assertTrue(source_files.is_secret_path(core.DATA_DIR / "bug.md"))
        self.assertTrue(source_files.is_secret_path(core.CONFIG.parent / "bug.md"))
        self.assertFalse(source_files.is_secret_path(self.t / "proj" / "bug.md"))

    def test_a_link_into_a_credential_folder_is_judged_where_it_points(self):
        (self.h / ".ssh" / "key.md").write_text("x")
        link = self.t / "proj" / "bug.md"
        link.symlink_to(self.h / ".ssh" / "key.md")
        self.assertTrue(source_files.is_secret_path(link))

    def test_home_root_data_and_a_folder_holding_a_secret_one_are_no_repo(self):
        roots = source_files.forbidden_roots()
        for real in ("/", str(self.h), os.path.realpath(core.DATA_DIR), os.path.realpath(self.h / ".ssh")):
            self.assertTrue(source_files.repo_forbidden(real, roots), real)
        self.assertTrue(source_files.repo_forbidden(os.path.realpath(self.t)))  # it holds the data folder
        self.assertFalse(source_files.repo_forbidden(os.path.realpath(self.proj), roots))

    def test_a_symlink_anywhere_on_the_path_is_found(self):
        (self.proj / "src").mkdir()
        (self.proj / "src" / "a.js").write_text("x")
        (self.proj / "linked").symlink_to(self.proj / "src")
        self.assertFalse(source_files.has_symlink_component(str(self.proj), "src/a.js"))
        self.assertTrue(source_files.has_symlink_component(str(self.proj), "linked/a.js"))


class Walk(Base):
    """rel_files lists what a scan reads: git's tracked and unignored files, else a walk, never build output."""

    def test_a_page_folder_named_like_build_output_is_walked(self):
        """A file-routed page named `vendor`, `build` or `coverage` (`app/vendor/page.tsx` is /vendor) is the app's code,
        in a git repo and in a plain folder. Build output folders (`build/`, `vendor/`, a bundle in `dist/`) and
        non-source files in them are still skipped."""
        page = "export default function P() { return <form data-testid='a'/> }"
        files = {f"src/pages/{d}/index.tsx": page for d in ("vendor", "build", "coverage", "zones")}
        files.update({"vendor/lib/x.tsx": page, "build/app.js": page, "src/pages/dist/a.png": "x"})
        want = [f"src/pages/{d}/index.tsx" for d in ("build", "coverage", "vendor", "zones")]
        git_repo(self.t / "g", files)
        self.assertEqual(sorted(source_files.rel_files(str(self.t / "g"))), want)
        for rel, text in files.items():
            (self.t / "w" / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.t / "w" / rel).write_text(text)
        self.assertEqual(sorted(source_files.rel_files(str(self.t / "w"))), want)

    def test_a_submodule_lists_its_own_files(self):
        sub = git_repo(self.t / "web", {"src/A.jsx": "a"})
        top = git_repo(self.t / "top", {"src/B.jsx": "b"})
        git(top, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "web")
        self.assertEqual(sorted(source_files.rel_files(str(top))), [".gitmodules", "src/B.jsx", "web/src/A.jsx"])

    def test_skipped_folders(self):
        self.assertTrue(source_files.skipped("node_modules/x/a.js"))
        self.assertTrue(source_files.skipped("dist", is_dir=True))
        self.assertFalse(source_files.skipped("app/vendor/page.tsx"))  # the /vendor page
        self.assertTrue(source_files.skipped("app/vendor/data.png"))  # not page code


class Reading(unittest.TestCase):
    def test_decode_source_follows_a_bom(self):
        self.assertEqual(source_files.decode_source("é".encode("utf-16")), "é")
        self.assertEqual(source_files.decode_source(b"\xef\xbb\xbfx"), "x")
        self.assertEqual(source_files.decode_source(b"a\xffb"), "ab")

    def test_shell_menu_is_a_nav_config_without_secrets_specs_or_test_stubs(self):
        menu = '{"nav": [{"key": "zones", "module": {"url": "/z"}}]}'
        self.assertTrue(source_files.shell_menu("config.json", menu))
        self.assertFalse(source_files.shell_menu("cypress/fixtures/config.json", menu))
        self.assertFalse(source_files.shell_menu("config.json", menu[:-1] + ', "apiKey": "1234567890"}'))
        self.assertFalse(source_files.shell_menu("openapi-config.json", '{"openapi": "3.0", ' + menu[1:]))
        self.assertFalse(source_files.shell_menu("settings.json", menu))


class Classes(unittest.TestCase):
    """source_files.classes: what a source file is by its name alone, the one classifier the scanner and the consumer
    finder read (each states which classes it reads)."""

    WALKED = {"frontend", "walked"}  # a JS or TS module both read
    TABLE = (  # (path, the scanned folder's own name, its classes)
        ("src/api/zones.ts", "", WALKED),
        ("src/pages/Zones.tsx", "", WALKED | {"ui"}),
        ("src/ZoneTable.vue", "", WALKED | {"ui"}),
        ("src/app/zone.component.ts", "", WALKED | {"ui"}),
        ("src/app/zone.component.html", "", {"frontend", "ui"}),
        ("src/index.html", "", {"frontend"}),  # the scanner's alone
        ("src/n.mts", "", {"walked"}),  # the walk's alone
        ("src/n.cts", "", {"walked"}),
        ("src/Zones.TS", "", {"frontend"}),  # the walk's extensions are exact, as its imports resolve them
        ("src/types.d.ts", "", WALKED | {"generated", "declaration"}),
        ("src/gql/zones.generated.ts", "", WALKED | {"generated"}),
        ("bundle.min.js", "", WALKED | {"generated"}),
        ("package-lock.json", "", {"generated"}),
        ("svc/Orders/Limits.cs", "", {"backend"}),
        ("app/zones.PY", "", {"backend"}),
        ("svc/Api.g.cs", "", {"backend", "generated"}),
        ("views/zones.blade.php", "", set()),  # a server-rendered template, no backend source
        ("schema/schema.graphql", "", {"graphql"}),
        ("web/src/gql/sites.gql", "", {"graphql"}),
        ("api/Zones/secrets.cs", "", {"secret", "backend"}),
        (".env.local", "", {"secret"}),
        ("certs/server.pem", "", {"secret"}),
        ("src/secrets.ts", "", WALKED | {"secret", "config"}),
        ("application.yml", "", {"config"}),
        ("src/environments/environment.prod.ts", "", WALKED | {"config"}),
        ("src/Form.test.tsx", "", WALKED | {"ui", "test-name", "test-path"}),
        ("src/zone.po.ts", "", WALKED | {"test-name"}),
        ("svc/OrdersTests.cs", "", {"backend", "test-path"}),  # a test by its own name
        ("e2e/a.ts", "", WALKED | {"test-path"}),
        ("ui-tests/a.ts", "", WALKED | {"test-path"}),
        ("UiTests/a.cs", "", {"backend", "test-path"}),
        ("__tests__/a.js", "", WALKED | {"test-path"}),
        ("page-objects/a.ts", "", WALKED | {"test-path"}),
        ("qa-automation/x", "", {"test-path"}),
        ("tests/components/ZoneForm.tsx", "", WALKED | {"ui", "test-path"}),
        ("inspections/a.ts", "", WALKED),  # letters inside a word are no test word
        ("LatestIncidents/a.tsx", "", WALKED | {"ui"}),
        ("speedtest/a.js", "", WALKED),
        ("src/zones.ts", "e2e", WALKED | {"test-path"}),  # the scanned folder's name counts
        # #215: a test word inside an app component's or feature folder's name is no test
        ("src/components/SelfTest.tsx", "", WALKED | {"ui"}),
        ("src/components/ProductSpecs.tsx", "", WALKED | {"ui"}),
        ("src/speed-test/Panel.tsx", "", WALKED | {"ui"}),
        ("src/TestResults/index.tsx", "", WALKED | {"ui"}),
        ("src/api/selfTest.ts", "", WALKED),
        ("svc/TestResultsController.cs", "", {"backend"}),
        # a test folder by its whole name, a test file by its name
        ("test/a.ts", "", WALKED | {"test-path"}),
        ("src/tests/a.ts", "", WALKED | {"test-path"}),
        ("spec/zones_spec.rb", "", {"backend", "test-path"}),
        ("cypress/support/commands.js", "", WALKED | {"test-path"}),
        ("Orders.IntegrationTests/Limits.cs", "", {"backend", "test-path"}),
        ("svc/OrdersTest.java", "", {"backend", "test-path"}),
        ("pkg/zones_test.go", "", {"backend", "test-path"}),
        ("app/test_zones.py", "", {"backend", "test-path"}),
        ("src/Button.stories.tsx", "", WALKED | {"ui", "noise"}),
        ("src/__mocks__/api.ts", "", WALKED | {"noise"}),
        ("src/setupTests.js", "", WALKED | {"noise", "test-path"}),
        ("schema/__mocks__/schema.graphql", "", {"graphql", "noise"}),
        ("server/routes/zones.js", "", WALKED | {"server-path"}),
        ("app/api/zones/route.ts", "", WALKED | {"server-path"}),
        ("pages/api/zones.ts", "", WALKED | {"server-path"}),
        ("routes/zones.js", "backend", WALKED | {"server-path"}),
        ("src/logo.png", "", set()),
    )

    def test_each_name_gets_its_classes(self):
        for rel, folder, want in self.TABLE:
            got = source_files.classes(rel, folder)
            self.assertEqual(got, frozenset(want), (rel, folder))
            self.assertLessEqual(got, set(source_files.CLASSES), rel)


if __name__ == "__main__":
    unittest.main()
