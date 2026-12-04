# Jira is read-only for the plugin, except one bug ticket the user approves

qa-sdet reads Jira and never writes to it on its own: it prints the `acli` command that files a bug or posts a comment, and the user runs it (AGENTS.md, "Hard rules"). The one exception is `qa-mem bug-submit`, which creates a bug ticket the user approved word for word, from the main session only, with the guard asking first. The reason (confirmed by the maintainer, 2026-12-03): every Jira write is visible to the whole team and hard to take back, and the plugin's text may be wrong, so a person must own each one.
