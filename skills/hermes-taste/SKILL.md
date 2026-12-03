---
name: hermes-taste
description: |
  Design taste for building websites with the hermes-taste plugin (toolset
  taste_*): deal a palette and type pairing, pick real photographs, real brand
  icons, shader effects and scroll moments, then hold the page to the
  tasteskill rules with a real-browser checker, a copy linter, a perf budget
  and a finish gate.
---

Build a company site the way a studio ships one, not the way a model assembles a landing page, using
the `taste_*` tools of the hermes-taste plugin (vendored `tasteskill 2.5.1`, upstream
github.com/leonxlnx/taste-skill, MIT).

## The loop (do not skip steps)

1. **`taste_status`** — is Node 22+ present, which browser will be driven, is a build already armed?
   A missing precondition here means every later tool fails; fix it first, do not guess.
2. **`taste_guide topic=skill`** — the house rules. Then the reference that governs the next step:
   `layout-v4` before the page skeleton, `sections` before choosing sections, `copy` before writing
   words, `photos` before pictures, `effects-usage` / `moments` before motion, `perf` before
   shipping. Do not build a section before reading its reference.
3. **`taste_start action=deal page=<kind> trade=<trade>`** — take the FIRST palette and the FIRST
   pairing unless they clash with the client's own logo or photographs (and then say why on plan
   line 2). Then `taste_start action=css` with the ids it gave you.
4. **`taste_copy`** — run it on the brief/headline draft first; a slop word in the h1 is caught in
   one second, and it blocks at the gate later.
5. **Assets, from the library, never invented**: `taste_photos` (place pages lead with 8-20 real
   photographs), `taste_icons` (real brand icons, never a drawn SVG), `taste_effects` (tech, gaming,
   software only) and `taste_moments` (one dealt moment per page, two on a long page).
6. **`taste_check target=<page>`** after every finished section, at `1440,390` at minimum. FAIL must
   be fixed; WARN is a judgement call. Do not batch this to the end — a layout fault found on screen
   four invalidates screens one to three.
7. **`taste_shoot`** — look at the tiles. A page nobody looked at is not finished, and the DOM will
   happily describe a broken screen.
8. **`taste_gate mode=arm`** when the build starts (kind, category, primary action), **`mode=run`**
   to see the blocking FAILs, and **`mode=done done_text="<what the user said>"`** only when the user
   tells you to ship it as-is. Exit 1 means the page may not be called finished; exit 2 means the
   gate could not check it, which is not a pass either.

## Rules that come from the tools, not from preference

* **Every page carries a dealt moment** and the gate holds it — `taste_moments action=pick`.
* **Effects fit tech, gaming and software.** A cafe, shop, service or product page gets photographs,
  flat ground and type; asking for an effect there is refused by design.
* **One section per screen, equal left and right edges, no caption under any image.** `taste_check`
  reports these as `section-height`, `right-edge`, `off-grid`.
* **Real photographs, real icons, real product UI.** `taste_photos action=search` finds licensed
  Wikimedia stand-ins; `taste_photos action=credits` produces the ONE footer credit line.
* **A waivable false positive goes in `.taste-skill/waivers.json`** with a reason (max 5, never
  `kit-edited`/`checker-gaming`) — never by editing the vendored kit, and never by hiding the page.

## Failure modes seen in practice

| Symptom | Cause |
|---|---|
| `No usable Chrome` / `Chrome exited early` | host blocks Chrome's user-namespace sandbox; the plugin wraps the browser automatically — check `taste_status` reports `no-sandbox` |
| `GATE: ERROR … consistency.mjs gave no report` | the gate's child checkers got no browser; fix the browser first, the gate is not judging the page |
| `serve` action refused | those actions block forever by design; `taste_check`/`taste_shoot` start their own server |
| check passes but the page looks wrong | the checker is a proxy, not a designer: read the tiles from `taste_shoot` |
| `could not read a pairing id` | ids come from `deal`/`types`; never invent one |

Project state (build marker, history, crops, tiles) lives in `<project>/.taste-skill/` — pass
`project_dir` explicitly when the process working directory is not the site folder.

Full plugin record: `docs/TASTE_PLUGIN_CHECKLIST.md` in the hermes-ultimate-coding repo.
