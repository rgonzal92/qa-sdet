# A run has a stop condition, never a budget

Every run goes until the agent reaches its verdict; docs give it a stop condition (saturated, charter complete, diminishing returns, blocked), never a budget of turns, minutes or calls (AGENTS.md, "Hard rules"). Budgets existed and were removed because "the limits kept cutting test runs short, and --max-turns misbehaved" (a529c55); the stuck, spin and extras-budget nudges went later because "a run has no budget" (bf23d93). There is deliberately no cost ceiling on a run.

## Considered Options

- `--budget`, `--minutes`, `--max-turns`, run-wide `--total-*` caps and agent `maxTurns`: all removed in a529c55.
