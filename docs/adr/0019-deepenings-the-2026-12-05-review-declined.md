# Deepenings the 2026-12-05 review declined

Accepted 2026-12-05, in the architecture review and the grilling that followed it (#43, its slices #44–#60). Recorded with #51.

The review proposed deeper modules: more behaviour behind a smaller interface. The grilling accepted every recommendation except the ones below, which it declined or left out of scope. They are written down, each with its reason, so that a later review does not suggest them again.

## Declined

- **Positional counts checked by `usage`.** The usage lines are free-form (groups in parentheses, notes, literal subcommands, free text), so reading counts from them needs a small grammar, and one wrong count refuses a valid command in the middle of a run. The checks stay in the handlers.
- **One page-identity value handed to every plan-side reader.** After #44 (given cases) and #59 (a page's two routes), no reader is known to be wrong, and the plan lint keeps new plans on one spelling.
- **Pi resolving a subagent's model through `qa-mem agents`.** It would add a process start to every subagent start. The rule stays written twice, in `lib/qa_sdet/subagents.py` and `pi/bridge.ts`, and `tests/subagent_cases.json` holds both to the same cases (#51).

## Out of scope

- **C# and Java REST controllers in the crossing.** Backend crossings beyond GraphQL wait, as decided before.
- **Cuts to the ticket bundle.** They wait for measured block sizes; #60 adds the measurement.
- **Candidate 17 of the review**, one reader of the saved walk: skipped. Reopened 2026-12-07 (ADR 0022): an exploration's route walks now join in one saved walk, a second shape of the file, so `saved_walk` reads and writes it for every reader.
- **The guard** (ADRs 0001–0003): no slice touches `hooks/guard.py` or its `guard_*.py` modules.

## Consequences

- The two copies of the subagent config rule can still drift where no case reaches. Two differences are known. Only Python knows a Claude Code alias when one reaches Pi: the case file pins what each side does. Python collects every error where TypeScript returns the first: no case sees it, since a case pins whether a config fails, not how many errors it names.
