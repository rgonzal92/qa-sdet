# A tenant scope on facts and decisions, not on locators

Accepted 2026-12-04; built in v0.72.0 (`facts.scope`, `questions.scope`, `env.tenant`, `answer --scope`, `remember --scope`).

Some apps hold several tenants, customers whose data is kept apart, and a tester switches between them in the app. Memory kept facts and decisions by page and text only, so a decision made under one tenant showed under every tenant, where its text may be wrong, and a fact true for one tenant's settings read as a rule of the app.

Facts and questions (decisions, once answered) now have a nullable `scope`: the one tenant the row holds for. NULL holds for every tenant, which is what every row meant before, so existing rows keep their meaning. One text is kept once per scope.

- The explorer reads the tenant the app's switcher shows and records it as `env.tenant` in its run file. Ingest keeps the newest run's tenant in `meta` as the last tenant; a run that read none leaves it, and a run ingested late never rolls it back.
- A fact a run saves holds for every tenant unless the explorer marks it `"scope": "tenant"`; ingest then stores the run's `env.tenant` as its scope. A marked fact in a run with no `env.tenant` holds for every tenant, with a warning line (and `qa-mem record` says so while the run can still record the tenant).
- A decision gets a scope only when the tester's answer (`qa-mem answer --scope`) or the plan's question (`scope`) says it holds for one tenant. `qa-mem remember --scope` loads a fact by hand.
- With a last tenant known, a card shows the rows with no scope plus that tenant's, and leaves other tenants' out in the query, before its caps count, so another tenant's rows never push this one's off. With none known it shows every row. A scoped line is labelled `[tenant: <name>]` either way; search and prep show every tenant's rows, labelled, for the planner.
- `qa-mem page-start` can't know the live tenant: the explorer reads it from the page, after the start. So the brief names the last tenant (`tenant:`, the one its card was filtered for), and the switch notice is printed where the plugin first learns the live tenant: `qa-mem record`, when the fragment's `env.tenant` differs from the brief's. The explorer then treats the card's scoped lines as possibly wrong. The instruction to record the tenant and when to mark a fact is a brief line, not the explorer's prompt, whose first read is at its size budget.

Storage. SQLite can't drop a table's `UNIQUE(page, kind, text)` (facts) or `UNIQUE(page, text)` (questions), and while it stands one text can't be kept for two tenants; a unique index added beside it doesn't lift it. So `connect()` rebuilds a table from before the scope once: a new table with the `scope` column and no table constraint, every row copied with its id (the facts search index points at the ids), the old table and its triggers dropped, the new one renamed, in one transaction per table. The key is a unique index on `(page, [kind,] text, coalesce(scope, ''))`, which the upserts name as their conflict target: NULL stays "every tenant" in the column, and the index still sees two unscoped rows of one text as the same row.

The reason (decided by the maintainer, 2026-12-04, after an investigation of a real app): a tenant's facts and decisions are true there and wrong elsewhere, and a filter needs a column, not a word in the text.

## Considered Options

- The tenant written into the fact's text: no filter, so every tenant's lines show everywhere and use up the card's slots.
- A scope on locators too: a locator's freshness and confirmation are per page and build, and the screens tenants see share their markup; scoping them would touch both for no gain seen.
- A NOT NULL scope with `''` for every tenant and a plain table constraint: the same rebuild, and "every tenant" spelled as an empty string in every query.
