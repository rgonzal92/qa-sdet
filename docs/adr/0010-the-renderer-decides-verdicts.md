# Verdicts are decided by fixed rules from the run files, never by an agent

`qa-mem report` decides each ticket's verdict and outcome from the plan and run files with fixed rules (`lib/qa_sdet/results.py`; `docs/GUIDE.md`, "Verdict per ticket"); agents report the verdict as rendered, never their own (`references/ticket-stages.md`). The reason (confirmed by the maintainer, 2026-12-03): an agent's judgment varies from run to run and leans optimistic, while fixed rules give the same verdict for the same evidence and can be tested.
