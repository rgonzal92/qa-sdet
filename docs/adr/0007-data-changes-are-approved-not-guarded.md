# Changes to the app's data are approved by the user, not enforced by the guard

A run changes the app's data only under a change the user approved before it started (the plan's `may_change`); a case whose change was not approved ends BLOCKED and the explorer never builds its own setup. This is a rule the explorer follows, not a guard check: "the guard cannot tell a Save click from any other", so the report and the handoff say what each run changed, and an explorer that stops with unaccounted write calls is sent back once (`docs/GUIDE.md`, "What a run may change"). A guard hold on Delete/Remove clicks existed (01c1858) and was removed.

Amended 2026-12-05 (REPORT.md's seven sections, #15): the handoff's Changes made in the app lists what each run changed; REPORT.md names only a change made without approval.
