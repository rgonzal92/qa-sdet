# A section of an app that keeps its URL is a made-up route, not a section column

Accepted 2026-12-04 (#26 decision 2, #28).

Memory keys everything by route: a page's card, facts, locators and their cap, coverage, page states and gaps. Some apps show many screens under one URL: a tree on a host page picks a record's section, and the address never changes. Every such section shared its host page's key, so its locators, facts, coverage and gaps mixed with the others', and no section could be explored under its own name.

A section is now its own page, under the made-up route `<host route>#/section/<group>/<title path>`: the section's tree titles as shown, lower case, a space as `-`, with no record id (`/devices/console#/section/gateway/network/ports`). The route is also the way in. The config key `sectionHosts` lists the host routes that hold sections. On one of them, `qa-mem page-start` opens the host page without the `#/section/...` part and prints the click path. The brief tells the explorer to pick a record of the group, then click the titles in order. The run file keeps the section route. The plan names the sections a ticket touches by their routes. Route normalization never masks a title as an id (a title such as `2` stays), whatever `sectionHosts` says: a key is the same with or without the config. Only page-start and the brief read `sectionHosts`. The host page's existing rows stay as they are, with no migration.

The reason (decided by the maintainer, 2026-12-04, after an investigation of a real app): every memory table keeps working unchanged, and each section gets its own card, locator cap, coverage, page states and gaps. A laptop check confirmed the host page loads normally with an unknown `#/section/...` hash and keeps it, and that tree titles are not renamed per tenant (3 of 3 matched the source defaults), so a title is a stable key.

Alternatives considered:
- A section column on about 7 tables (among them pages, facts, locators, coverage, page_states and transitions): a schema change and a new argument on every read and write, for the same result.
- The plugin detecting the selected tree item itself: app-specific page reading that breaks when the tree's markup changes, and it would still need a key like this one.
