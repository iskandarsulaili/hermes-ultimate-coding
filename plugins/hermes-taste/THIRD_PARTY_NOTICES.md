# Third-party notices

## tasteskill (upstream skill `design-taste-frontend`)

- Source: https://github.com/leonxlnx/taste-skill — `skills/taste-skill`
- Vendored at commit `952435f63acece7d2fcb4b4d3c1786c1c43603e0` (2026-11-27), unmodified
- Licence: MIT — full text in `licenses/tasteskill-LICENSE` (upstream `LICENSE`)
- Copyright (c) 2026 Leonxlnx

The vendored copy lives in `skill/` and is byte-identical to upstream (the test suite asserts the
file count and total byte size, and `UPSTREAM.json` pins the tree hash). Nothing in this plugin edits
it; upstream commands that publish (index / gallery / publish) run against a writable copy under the
plugin's state dir so the vendored tree cannot drift.

## Asset licences inside `skill/assets` (as declared upstream)

| set | licence |
|---|---|
| photographs (`assets/photos`) | per-photograph, recorded in the library; fetched credit lines name the author and the Wikimedia/CC licence |
| brand logos (`assets/icons`, Gil Barbara) | CC0-1.0 |
| Simple Icons | CC0-1.0 |
| vscode-icons (file types) | MIT |
| Lucide (UI icons) | ISC |
| fonts | served from Google Fonts by the page, never bundled |

`taste_photos action=credits` and `taste_icons action=fetch` write a credits file into the built site;
keep it in the shipped page (the skill's house rule is one footer credit line).
