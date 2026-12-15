# Vendored: Cloudflare `security-audit-skill`

Third-party code, **not ours**, kept byte-identical so an upstream upgrade is a
diff and not an archaeology exercise.

| | |
|---|---|
| Upstream | <https://github.com/cloudflare/security-audit-skill> |
| Pinned commit | `15939b9ecd55c2dcf402c1fb053d370ac94da467` |
| Commit date | 2026-12-14 |
| Commit subject | Merge pull request #227 from cloudflare/coverage-worktree |
| License | MIT, Copyright (c) 2025-2026 Cloudflare, Inc. (see `LICENSE` in upstream; the terms cover this copy) |
| Vendored at | 2026-12-15 |

## What is vendored, and why each path exists

| Path | Files | Why it is needed |
|---|---|---|
| `skills/security-audit/` | 81 | The skill itself: `SKILL.md`, the four workflow docs, 11 attack-class domain files, every zero-dependency CLI, the reviewer instruction sets, 18 test suites. This is what `hermes skills` loads and what the `hermes-cloudflare-audit` plugin drives. |
| `examples/sparse-checkout/` | 3 | A git fixture. Two upstream tests resolve it by relative path (`../../examples/…` from `skills/security-audit/`, `../../../examples/…` from `skills/security-audit/unit-review/`). Without it those two tests fail and the vendored tree stops being verifiable. Keeping it at repo root is what keeps the relative paths correct **without editing upstream files**. |
| `containers/` | 4 | `SKILL.md` and `DELEGATION.md` both tell the operator to read `containers/README.md` "in the repository of this skill". It is the disposable-container kit (Dockerfile, entrypoint, run) that the skill's own safety section relies on. |

Total 88 files, 2.2 MB. Manifest: `docs/vendor/security-audit.sha256`.

## What is deliberately NOT vendored

`bench/` — Cloudflare's measurement rig (451 labelled CVE-derived cases, 24
Python modules, ~5.5 MB). Excluded on purpose:

- it needs, per case, a **headless agent CLI plus a model** (`BENCH_MODEL`) and
  a clone of each upstream repository, with network access; we cannot run a
  single arm of it offline;
- upstream's own install instructions copy **only** `skills/security-audit`, so
  `bench/` is author-side tooling, not part of the shipped skill;
- shipping 451 dormant cases we never execute is exactly the "dormant code"
  this pack is supposed to have none of.

`CONTRIBUTING.md`, `.github/`, `SECURITY.md` are upstream's own project
housekeeping; they say nothing about running an audit.

## Local change policy

**Do not edit anything under `skills/security-audit/`, `examples/sparse-checkout/`
or `containers/`.** Local value is added *beside* the tree:

| Our addition | Purpose |
|---|---|
| `plugins/hermes-cloudflare-audit/` | Native Hermes tools wrapping every CLI (node/skill resolution, timeouts, workspace, approvals). |
| `docs/SECURITY_AUDIT_PLUGIN_CHECKLIST.md` | The integration checklist, decisions, benchmarks. |
| `tools/verify-security-audit-vendor.sh` | sha256 tripwire; `--write` regenerates the manifest after a sync. |

`security_audit_selftest` and `tools/verify-security-audit-vendor.sh` are what
prove the tree is still intact; run both after any sync.

## Sync procedure (upgrade to a newer upstream commit)

```bash
# 1. fetch the new upstream
git clone https://github.com/cloudflare/security-audit-skill /tmp/sa-upstream
git -C /tmp/sa-upstream checkout <new-commit>

# 2. replace the three trees wholesale (never merge by hand)
cd /path/to/hermes-ultimate-coding
rm -rf skills/security-audit examples/sparse-checkout containers
cp -a /tmp/sa-upstream/skills/security-audit  skills/
cp -a /tmp/sa-upstream/examples/sparse-checkout examples/
cp -a /tmp/sa-upstream/containers .

# 3. re-record and re-prove
bash tools/verify-security-audit-vendor.sh --write
bash tools/verify-security-audit-vendor.sh            # must be exit 0
cd skills/security-audit && for f in *.test.cjs */*.test.cjs; do node --test "$f"; done

# 4. refresh the installed copy and re-check the tools
bash tools/survive.sh                                  # or install-ultimate.sh
# then, from an agent session: security_audit_status + security_audit_selftest

# 5. update this file: new commit, date, subject, and any behaviour change
```

If a new upstream version renames a CLI or changes a flag, the plugin's tool
layer is what needs the update — `plugins/hermes-cloudflare-audit/__init__.py`,
plus its section of `docs/SECURITY_AUDIT_PLUGIN_CHECKLIST.md`. The vendored
tree itself still gets no edits.

## Upstream licence

MIT. Copyright (c) 2025-2026 Cloudflare, Inc.

The full permission notice is vendored verbatim at
`docs/vendor/security-audit-LICENSE.txt`, which is what MIT requires for a
redistribution: the copyright line and the permission notice travel with the
code. Keep that file with this tree if the repo is redistributed as a bundle,
and keep the upstream URL + pinned commit above with it.
