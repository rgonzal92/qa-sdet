# One QA run at a time per machine

Explorers run one after another, and `dispatch` refuses a second live run marker, because runs share the `qa` browser session, the app's signed-in profile and the per-project run marker (`docs/GUIDE.md`, "Known limits"; `references/run-setup.md`). Testing several pages in parallel would need a separate signed-in session per explorer.
