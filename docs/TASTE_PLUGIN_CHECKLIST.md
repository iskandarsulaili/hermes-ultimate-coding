# hermes-taste — plugin checklist

Port of [tasteskill](https://github.com/leonxlnx/taste-skill) (`design-taste-frontend` 2.5.1, MIT)
into the hermes-ultimate-coding pack as the 19th plugin, toolset `taste_*`.

Upstream is an agent **skill**: one SKILL.md, 22 references, 10 Node scripts (+2 html templates) and a 36 MB asset
library. A prompt file cannot run scripts or hand back photographs, so the plugin vendors the whole
skill directory verbatim and wraps each script as a tool. Nothing upstream was edited — the folder
is byte-identical, which is why `UPSTREAM.json` can pin a tree hash and the test can assert on it.

---

## 1. What shipped

| Item | Path | State |
|---|---|---|
| Manifest (declares `provides_tools`) | `plugins/hermes-taste/plugin.yaml` | ✅ |
| Toolset (12 tools + `/taste`) | `plugins/hermes-taste/__init__.py` | ✅ |
| Vendored skill (1631 files, 36,601,022 bytes) | `plugins/hermes-taste/skill/` | ✅ verbatim |
| Provenance (repo, commit, licence, tree sha256) | `plugins/hermes-taste/UPSTREAM.json` | ✅ |
| Test suite (stdlib, live script + browser cases) | `plugins/hermes-taste/tests/test_hermes_taste.py` | ✅ |
| Status-bar indicator (`🎨Taste:n`) | `plugins/hermes-tps/__init__.py` | ✅ |
| Core counter registration | `tools/plugin_usage.py` | ✅ (`rea` added in the same pass — it had drifted out) |
| Docs | `README.md` (feature 9, section, inventory row, tree, env vars) | ✅ |
| Skill | `skills/hermes-taste/SKILL.md` | ✅ |

Tools: `taste_status`, `taste_guide`, `taste_start`, `taste_gate`, `taste_check`, `taste_copy`,
`taste_perf`, `taste_effects`, `taste_moments`, `taste_photos`, `taste_icons`, `taste_shoot`.

## 2. Why a plugin and not a skill copy

* The scripts need a **process** (Node 22+, headless Chrome), and their outputs are the product:
  a palette deal, a FAIL list with element selectors, a byte budget.
* A skill directory under `~/.hermes/skills` is prompt text that curator/`import-agent` may rewrite;
  the vendored skill must stay byte-identical to upstream.
* One runner means one place that resolves Node, resolves Chrome, clamps timeouts, kills the whole
  Chrome process group on timeout, and reports the real exit code instead of "ok".

## 3. Defects found and fixed while building this

These were all caught by running the real scripts, not by reading them.

| # | Defect | Why it mattered | Fix |
|---|---|---|---|
| T1 | **Chrome probe false-positive.** A `--headless=new --dump-dom about:blank` probe succeeded on this host while every real check failed with `No usable sandbox!` | `taste_status` would have reported a healthy browser and all four browser tools would still fail. The scripts' own argv (`--remote-debugging-port=0`, swiftshader flags) is what triggers the AppArmor refusal | Probe now replicates the scripts' exact argv and waits for the `DevTools listening on ws://` banner they wait for |
| T2 | **Sandbox wrapper never applied.** The scripts pass no `--no-sandbox` and accept no flag for it, so a host with restricted unprivileged user namespaces cannot run them at all | Whole browser surface dead on Ubuntu 23.10+ | On probe failure, write `<state>/chrome` (a two-line `exec chrome --no-sandbox "$@"`) and point `CHROME_PATH` at it; cached in `<state>/chrome.json` with the mode reported by `taste_status` |
| T3 | **`gate.mjs` ran with no `CHROME_PATH`.** The gate spawns `consistency.mjs` + `assets/layout/check.mjs` as children | Gate returned `GATE: ERROR … No Chrome … set CHROME_PATH` (exit 2) while `taste_check` worked — a "could not check" that reads like a page failure | `_run_script` sets the browser env for any script in `BROWSER_SCRIPTS`, not only for ones flagged `needs_browser` |
| T4 | **Vendored-skill drift is silent.** Copying an updated upstream folder changes nothing visible | A stale or locally patched skill would keep "passing" | `UPSTREAM.json` pins file count + total bytes + tree sha256; the test asserts count and bytes, and the doc states where to update them |
| T5 | **`serve` actions block forever.** `effects.mjs serve` / `moments.mjs serve` start a static server with no exit | A synchronous tool call would hang the agent turn until timeout | Both actions are refused with an explanation that `taste_check`/`taste_shoot` start their own server |
| T6 | **`extra_args` as a shell string.** Passing flags as one string invites shell-style splitting/injection | A stray newline could smuggle a second command | `extra_args` is a list of argv tokens; NUL/newline and non-string entries are rejected before spawn |
| T7 | **Plugin manifest under-declared.** Registering tools without `provides_tools` fails `hermes plugins validate` (`undeclared tools registered`) | The pack's own gate rejects the plugin (every other pack plugin currently fails this too) | `plugin.yaml` declares all 12 tools + empty hooks/middleware lists |
| T8 | **`re` used without importing it** in the Node-version sort. The suite passed (it ran before the edit) and only `hermes plugins validate`'s isolated `register()` probe caught it: `capability probe — register() raised: name 're' is not defined` | A NameError in `_node_candidates` would surface on the FIRST tool call in a real session, not at install time | `import re` added; both gates now run in the loop — the suite for behaviour, `validate` for import/capability integrity |
| T9 | **Wrong script count in three docs** ("12 Node scripts"): `scripts/` holds 10 `.mjs` plus 2 `.html` templates | Cosmetic but it is the kind of claim a reader checks | All docs now say 10 scripts + 2 templates |

## 4. Verification (run on this box, 2026-12-03)

```
$ hermes plugins validate plugins/hermes-taste
✓ manifest            — plugin.yaml parses
✓ manifest fields     — name, version, description present
✓ loadable            — entry: __init__.py
✓ capability probe    — register() ran in isolation
✓ declared tools      — matches registrations
✓ declared hooks      — matches registrations
✓ declared middleware — matches registrations
✓ built-in tool collisions — no collisions
✓ security scan       — caution
✓ no core override    — no runtime rebinds of Hermes core
Validation passed.
```

```
$ python3 plugins/hermes-taste/tests/test_hermes_taste.py
17 passed, 3 skipped, 0 failed          # --fast (structure + live non-browser scripts)
20 passed, 0 skipped, 0 failed          # full, including real Chrome
```

MCP bridge re-measured in the same pass (`bash claude-code/launch.sh --selftest`): **169 tools across
18 toolsets**, `taste 12 taste_*` listed, 0 hermes-* load errors.

The full run is the authoritative one. It asserts on the scripts' own evidence:

* `start.mjs deal` yields a palette id, which is then fed back into `start.mjs css`, which must
  print a `:root` block with `--font-display` and record the choice in `.taste-skill/history.json`.
* `copy-lint.mjs` returns exit 0 on a hand-written page and **exit 1** on slop copy.
* `consistency.mjs` opens the vendored placeholder starter in a real Chrome and must report
  **exit 1** with the `lang` finding — a checker that passes everything fails the test.
* `gate.mjs` arms a build, writes `.taste-skill/build.json`, refuses to pass a placeholder page
  (**exit 1**, `GATE:` verdict line present), then closes on `mode=done` and reports unarmed.
* `perf.mjs` reaches a verdict and prints measurements.
* `photos/moments/effects/icons` read the vendored library and return real ids and credit lines.

Failure paths are tested too: unknown action, bad `project_dir`, empty target, refused `serve`,
unknown guide topic, `fetch` without ids, `find` without a query, `shoot` without a url, newline in
`extra_args`, and a resolver starved of Node (must produce an actionable error, not a silent pass).

## 5. Known limits (deliberate)

* **`security scan — caution`** on `hermes plugins validate`: the keyword scan flags the string
  `tunnel_service` inside upstream's `assets/icons/demo/icons-credits.json` and
  `assets/icons/**.json` (an ngrok/tunnel logo entry). Nothing in the plugin reads or executes those
  files; they are vendored upstream assets and are not modified.
* **First browser run is slow** on a CPU-only host: the checker walks every screen at each width
  (≈70 s for one page here). Timeouts default to 900 s for browser scripts for that reason.
* **`--no-sandbox` wrapper**: when a host needs it, the mode is reported by `taste_status` and the
  detail string says it is for local page checks only. Point `HERMES_TASTE_CHROME` at a browser whose
  sandbox works if that matters.
* **The skill's own judgement is the product**: the tools report FAIL/WARN honestly, but a genuine
  false positive is waived in `.taste-skill/waivers.json` with a stated reason (upstream's rule),
  never by editing the vendored kit.

## 6. Re-vendoring (when upstream moves)

```bash
git clone --depth 1 https://github.com/leonxlnx/taste-skill /tmp/taste-skill
rsync -a --delete /tmp/taste-skill/skills/taste-skill/ \
  plugins/hermes-taste/skill/
# then update UPSTREAM.json: commit, commit_date, files, bytes, tree_sha256
# (files/bytes are what the test asserts; tree_sha256 = sha256 over sorted path+content)
python3 plugins/hermes-taste/tests/test_hermes_taste.py
hermes plugins validate plugins/hermes-taste
```

Tool schemas are keyed to flags that exist in the vendored scripts; after a re-vendor, re-read each
script's header comment for added/renamed flags before extending the corresponding schema.
