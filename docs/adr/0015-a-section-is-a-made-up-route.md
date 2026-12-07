# A section of an app that keeps its URL is a made-up route, not a section column

Accepted 2026-12-04; built in v0.71.0 (`sectionHosts`, section routes in memory, page-start's `section`).

Memory keys everything by route: a page's card, facts, locators and their cap, coverage, page states and gaps. Some apps show many screens under one URL: a tree on a host page picks a record's section, and the address never changes. Every such section shared its host page's key, so its locators, facts, coverage and gaps mixed with the others', and no section could be explored under its own name.

A section is now its own page, under the made-up route `<host route>#/section/<group>/<title path>`: the section's tree titles as shown, with no record id (`/workspace#/section/group-a/settings/general`). The config key `sectionHosts` lists the host routes that hold sections, and only on those is `#/section/...` a key. There, route normalization keeps every title (a title such as `2` is never read as an id) and writes it in lower case with a space as `-`, so `General Settings` and `general-settings` are one key. Without the key, a `#/section/...` hash is the app's own route and its ids are masked as before: nothing changes for an app that doesn't set it. The host list is read once a process.

The route is also the way in. On a host route, `qa-mem page-start` opens the host page without the `#/section/...` part, maps none of the host page's states and links, and prints the click path. The brief tells the explorer to pick a record of the group, then click the titles in order; `run-cases` starts each case on the host page, so each case's steps begin with those clicks. The run file keeps the section route, and a locator found on the host page during the section's run is saved under the section. The plan names the sections a ticket touches by their routes (prep's `config` gives the key). `qa-mem doctor` checks the key's shape. The host page's existing rows stay as they are, with no migration.

The reason (decided by the maintainer, 2026-12-04, after an investigation of a real app): every memory table keeps working unchanged, and each section gets its own card, locator cap, coverage, page states and gaps. A laptop check confirmed the host page loads normally with an unknown `#/section/...` hash and keeps it, and that tree titles are not renamed per tenant (3 of 3 matched the source defaults), so a title is a stable key. `run-cases` does not replay the click path itself: picking a record and finding a tree item by a lower-cased title is the app's own knowledge, which the explorer has and the tool doesn't.

Amended 2026-12-05: a tree title may hold a slash of its own (`Entry/Exit`, `I/O`), and the title path split it into two titles to click. A title's own slash is now written `%2F` in the route (`entry%2fexit`): the key keeps it as one segment, and the click path gives the slash back. A route written without the escape reads as before, two titles.

Amended 2026-12-07 (the code audit): a tree title may hold a `?` of its own (`Faults? Active`), and route normalization cut the route there, so two titles that differ after it shared one key. A title's own `?` is now kept, written `%3F` in the route (`faults%3f-active`), and a section route's fragment has no query.

## Considered Options

- A section column on about 7 tables (among them pages, facts, locators, coverage, page_states and transitions): a schema change and a new argument on every read and write, for the same result.
- The plugin detecting the selected tree item itself: app-specific page reading that breaks when the tree's markup changes, and it would still need a key like this one.
- Section titles kept unmasked on every route, without the key: simpler, but an app whose own hash routes are `#/section/<record id>` would get one card per record.
