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

    def test_tests_path_is_a_whole_word_of_a_segment(self):
        for path in (
            "e2e/a.ts",
            "ui-tests/a.ts",
            "UiTests/a.cs",
            "__tests__/a.js",
            "page-objects/a.ts",
            "qa-automation/x",
        ):
            self.assertTrue(source_files.tests_path(path), path)
        for path in ("inspections/a.ts", "LatestIncidents/a.tsx", "speedtest/a.js"):
            self.assertFalse(source_files.tests_path(path), path)

    def test_shell_menu_is_a_nav_config_without_secrets_specs_or_test_stubs(self):
        menu = '{"nav": [{"key": "zones", "module": {"url": "/z"}}]}'
        self.assertTrue(source_files.shell_menu("config.json", menu))
        self.assertFalse(source_files.shell_menu("cypress/fixtures/config.json", menu))
        self.assertFalse(source_files.shell_menu("config.json", menu[:-1] + ', "apiKey": "1234567890"}'))
        self.assertFalse(source_files.shell_menu("openapi-config.json", '{"openapi": "3.0", ' + menu[1:]))
        self.assertFalse(source_files.shell_menu("settings.json", menu))


if __name__ == "__main__":
    unittest.main()
