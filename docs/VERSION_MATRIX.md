# Dependency version matrix

Tracks the external tools this pack depends on, and the state on this machine after the
**2026-12-15 sweep**. Verified by running the tools — `rea_native` on a real ELF, a live
SearXNG query, the plugins' own status calls — not by reading version strings out of a
file. A version that is installed but cannot be reached by its consumer is recorded as
not current, whatever `--version` says.

## Core stack

| component | installed | latest checked | state |
|---|---|---|---|
| Hermes Agent | v1.0.4 (3158e0779a) | same | an update "tail" was owed (stale lock, dead pid); finished with `hermes update --no-gateway-restart`, then the four fork-local patches verified byte-identical |
| Node (pack runtime) | **26.15.0** | 26.15.0 (LTS "Lithium") | upgraded from 26.12.1 in `~/.hermes/tools` and from 26.10.0 on `PATH`; v27 is a prerelease and was not taken |
| Python runtime | 3.14.9 | 3.14.11 | **not swapped**: Hermes' pinned PM runtime, under a running gateway; a separate change with its own rollback |
| rea-agents | **7.1.0** | 7.1.0 | upgraded from 6.5.0; all 57 commands the plugin invokes still exist |
| Ghidra | **12.2** | 12.2 (2026-10-16) | upgraded from 12.1.4 — rea 7.1.0 refuses to run without ≥ 12.2 |
| JDK | **25.0.5.1 LTS** (`~/tools/jdk25`) | 25 LTS | added beside `~/tools/jdk21`, which stays the Gradle toolchain; REA requires 25+ and the plugin scopes `JAVA_HOME` to it |
| SearXNG | **24d2ed5** (2026-12-12) | same | upgraded from 19ffbcd (2026-10-02); local settings merged onto the new file, not swapped in place of it |
| semble (pip) | **0.9.1** | 0.9.1 | upgraded from 0.9.0 in the PM venv; search verified afterwards |
| security-audit skill | 15939b9e | 15939b9e | upstream HEAD unchanged since the pin; vendored tree 88/88 |
| taste skill | 2.5.1 | 2.5.1 | latest upstream release |
| @tobilu/qmd (npm) | 2.9.0 | 2.9.0 | current |
| hermes-mobile-app-connector | **2.0.3** (b9edfe2e) | same | catalog update applied; it adds an `on_tool_start` hook, so the gateway gate required an interactive confirm |
| git (for `plan_units` / `diff_packet`) | system | — | required by upstream; a non-repo target is refused with a clear message |

## hermes-rea engines (all free; installed by tools/rea-install-engines.sh)

| component | installed | source | state |
|---|---|---|---|
| Ghidra | **12.2 PUBLIC** | GitHub release zip (570 MB) | `GHIDRA_INSTALL_DIR` now resolves to the newest `~/tools/ghidra_*_PUBLIC` |
| JADX headless MCP jar | **0.8.1** | GitHub release (published sha256 pinned) | `REA_JADX_MCP_JAR` resolves to the newest jar in `~/tools/rea-providers` |
| jadx CLI | **1.5.7** | GitHub release zip | optional convenience; on `PATH_EXTRA` |
| Rizin | 0.9.1 static | GitHub release tar.xz | already the latest release |
| WABT | **1.0.42** | GitHub release tar.xz (sha256 checked) | REA pins 1.0.42 exactly; the distro build (1.0.36) is rejected |
| binwalk | **3.1.0** | `cargo install binwalk --version 3.1.0` | REA verifies with 3.1.0; Debian's 2.4.3 is a different CLI |
| Wakaru | **1.18.0 (native)** | GitHub release `wakaru-linux-x64.tar.gz` | upgraded from 1.14.0; REA fingerprints the file, so the npm shim is rejected |
| apktool / tshark / capinfos / gdb / sigrok-cli | distro | apt | on PATH |
| pwntools / mitmproxy / frida-tools / unblob | current | pipx | `pwn`, `mitmdump`, `frida`, `unblob` |
| .NET SDK + ilspycmd | 8.0 | dotnet-install + tool | managed decompilation |
| Hopper / IDA / JEB / Kuna | n/a | paid, closed or caller-supplied | deliberately never installed; readiness reports them as caller-supplied |

## Checked, and deliberately not applied

| component | installed | latest | why not |
|---|---|---|---|
| Python runtime | 3.14.9 | 3.14.11 | Hermes owns this runtime (`~/.hermes/tools/python-3.14.9+…`); it changes through `hermes pm`, and doing that under a running gateway is its own change with its own rollback |
| omniroute | 3.8.51 | 3.8.55 | carries a seven-section local patch chain (`~/.local/bin/omniroute-dsv4-think-patch.sh`) that is version-specific; every section must be re-derived before the gateway may restart |
| graphifyy | 0.9.129 | 0.9.130 | lives in the plugin's own venv, not the PM venv; a patch bump needs that environment's install path for one patch release |
| codegraphcontext | not in the PM venv | 0.6.15 | same, plus the protobuf conflict below makes any bump a two-sided change |

## A stale CLI copy exists (not fixed — see below)

`~/.local/bin/graphify` is generated for **system python3 (/usr/bin/python3)**, and an
older `graphifyy` copy sits in that interpreter's site-packages, while the plugin's own
venv has the current release. The `graphify` on PATH can therefore report a version
different from the one the plugin loads in-process.

The plugin imports the library directly (which is what matters, and it is current). The
stale user-site copy is left in place deliberately rather than removed: the `graphify`
CLI is invoked as a subprocess by the plugin's auto-build path, and re-pointing it is a
change with its own failure modes. Noted here so the mismatch is not mistaken for a
broken upgrade later.

## Known dependency conflict (declared, not functional)

`codegraphcontext` pins `protobuf<3.21,>=3.20`, while `onnxruntime` declares
`protobuf>=4.25.8`. Installing that combination downgrades protobuf to 3.20.3, and pip
then reports conflicts for onnxruntime, google-api-core and proto-plus.

Verified at runtime in the environment where they are installed together: all imports
succeed, so this is a metadata conflict rather than a functional break. It is recorded
because a future `pip install -U protobuf` (or a dependency that needs protobuf 4+ APIs,
gRPC in particular) would resolve it in the other direction and could break
codegraphcontext. Do not "fix" one side without checking the other.

## Post-upgrade verification (2026-12-15)

- `claude-code/test_security_audit.py`: **22/22 on Node 26.15.0** — the vendored 525
  upstream assertions run inside it, under the new runtime node.
- SearXNG: `/search?q=…&format=json` → 200, **69 results, 0 unresponsive engines**; the
  plugin reports `{"ready": true, "searxng_url": "http://localhost:8888"}`.
- `rea_native` on `/bin/true`, run through the CLI with the plugin's own environment:
  exit 0, an evidence bundle. Two failures had to be cleared first: rea 7.1 requires
  JDK 25 (the box's Gradle toolchain is 21), and the plugin's cached `engine_env.json`
  still named the old Ghidra tree because that cache only ever *added* missing keys.
- `claude-code/test_rea_taste_meet.py` against rea 7.1.0 + Ghidra 12.2 + JDK 25:
  **71 exercised, 70 OK, 1 declared guard, 0 backend, 0 FAIL** (the guard is
  `rea_adb_bugreport`, which pulls minutes and hundreds of MB off a phone).
- Pack gates: `verify-pack-completeness.sh` PACK COMPLETE; vendored tree 88/88.
