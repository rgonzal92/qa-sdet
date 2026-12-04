# The plugin runs on the system python3 with the standard library only

Code in `lib/`, `hooks/` and `bin/` imports nothing outside Python's standard library and never relies on `.venv`; `make test-runtime` checks it (`.claude/CLAUDE.md`). Pillow is the one optional extra: used for labelled screenshots when present, never required. The reason (confirmed by the maintainer, 2026-12-03): the plugin must install and run on a locked-down work laptop where no packages can be installed, from a plain plugin install.
