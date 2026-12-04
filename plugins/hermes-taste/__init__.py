"""
hermes-taste — design taste for building websites, as native Hermes tools.

Vendors ``tasteskill 2.5.1`` (upstream skill name ``design-taste-frontend``,
github.com/leonxlnx/taste-skill, MIT) inside this plugin and exposes its 12
command-line scripts as a ``taste`` toolset, so the agent can build, check and
finish a page without leaving the Hermes loop:

  taste_status   readiness: node, Chrome (+ sandbox mode), skill version, armed build
  taste_guide    read SKILL.md / any reference (the rules the build must obey)
  taste_start    deal palettes + type pairings, print the :root block
  taste_gate     the finish gate — arm a build, run the checks, close it, read state
  taste_check    consistency.mjs — the real-browser reviewer (layout/type/contrast/nav/...)
  taste_copy     copy-lint.mjs — model-written copy tells (slop words, stock phrases)
  taste_perf     perf.mjs — bytes, requests, FCP/LCP, layout shift, WebGL budget
  taste_effects  effects kit — list / pick / index / gallery / publish / shot
  taste_moments  moments kit — list / pick / check / index / gallery / shoot / sheet
  taste_photos   photograph library — list / pick / search (Wikimedia) / fetch / credits
  taste_icons    brand + file-type + UI icons — find / apps / list / fetch / scan / check
  taste_shoot    full-page screenshot + one tile per section

WHY A PLUGIN AND NOT A SKILL COPY
---------------------------------
The upstream skill is a set of Node scripts plus a 40 MB asset library
(photographs, brand icons, effects, scenes, components). Hermes skills are
prompt files; the scripts need a process. Vendoring the whole skill inside the
plugin keeps it self-contained and out of ``~/.hermes/skills`` (so
``hermes import-agent``/curator never rewrites it), and every invocation goes
through one supervised runner that resolves Node, resolves Chrome, and reports
exit codes honestly.

SURVIVES UPDATES: this plugin writes nothing outside
``$HERMES_TASTE_STATE_DIR`` (default ``~/.cache/hermes-taste``) and the project
directory the caller names. It touches no Hermes core file.
"""

from __future__ import annotations

import glob
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger("hermes-taste")

# ── Supervised subprocess helpers (own process group + whole-tree kill) ──────
# A checker or the gate launches its own headless Chrome; if the run is killed
# on timeout the Chrome tree must die with it or it keeps burning CPU.
_shared_dir = str(Path(__file__).resolve().parent.parent)
if _shared_dir not in sys.path:
    sys.path.insert(0, _shared_dir)
try:
    from _shared.procs import popen_supervised, kill_tree
except ImportError:  # degraded, never fatal
    popen_supervised = None  # type: ignore[assignment]

    def kill_tree(proc, *, grace: float = 5.0, reap: bool = True) -> None:  # type: ignore[misc]
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=grace)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass


def _spawn(args: Any, **kwargs: Any) -> "subprocess.Popen":
    if popen_supervised is not None:
        return popen_supervised(args, **kwargs)
    if os.name == "posix":
        kwargs.setdefault("start_new_session", True)
    return subprocess.Popen(args, **kwargs)


# =============================================================================
# Layout + configuration
# =============================================================================
PLUGIN_DIR = Path(__file__).resolve().parent
SKILL_DIR = PLUGIN_DIR / "skill"
SCRIPTS_DIR = SKILL_DIR / "scripts"
REFERENCES_DIR = SKILL_DIR / "references"

#: script name -> the script's own one-line purpose (used by taste_status)
SCRIPTS: Dict[str, str] = {
    "start.mjs": "deal palettes and type pairings, print the :root block",
    "gate.mjs": "the finish gate (arm / run / close a build)",
    "consistency.mjs": "real-browser reviewer: layout, type, contrast, nav, motion",
    "copy-lint.mjs": "count the tells of model-written copy",
    "perf.mjs": "bytes, requests, FCP/LCP, layout shift, WebGL budget",
    "effects.mjs": "shader / pattern effect kit",
    "moments.mjs": "scroll + entrance moments kit",
    "photos.mjs": "vetted photograph library + live Wikimedia search",
    "icons.mjs": "real brand / file-type / UI icons, written into the site",
    "shoot.mjs": "full-page screenshot + one tile per section",
}

#: scripts that drive a headless Chrome
BROWSER_SCRIPTS = {"gate.mjs", "consistency.mjs", "perf.mjs", "shoot.mjs"}


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default) or default


def _env_int(key: str, default: int) -> int:
    try:
        return int(os.environ.get(key, "") or default)
    except (TypeError, ValueError):
        return default


def _state_dir() -> Path:
    """Writable per-user state: Chrome wrapper, probe cache, script temp."""
    raw = _env("HERMES_TASTE_STATE_DIR")
    base = Path(os.path.expanduser(raw)) if raw else (
        Path(os.path.expanduser(_env("XDG_CACHE_HOME", "~/.cache"))) / "hermes-taste"
    )
    try:
        base.mkdir(parents=True, exist_ok=True)
    except Exception:
        # Last resort: the plugin's own folder (usually writable) rather than /tmp
        base = PLUGIN_DIR / ".state"
        base.mkdir(parents=True, exist_ok=True)
    return base


def _timeout_for(script: str, args: Dict[str, Any]) -> int:
    """Clamp a per-run timeout: browser runs get the browser budget."""
    if args.get("timeout") is not None:
        try:
            wanted = int(args["timeout"])
        except (TypeError, ValueError):
            wanted = 0
    else:
        wanted = _env_int(
            "HERMES_TASTE_TIMEOUT_BROWSER" if script in BROWSER_SCRIPTS else "HERMES_TASTE_TIMEOUT",
            900 if script in BROWSER_SCRIPTS else 240,
        )
    ceiling = _env_int("HERMES_TASTE_MAX_TIMEOUT", 1800)
    return max(5, min(wanted or 60, ceiling))


# =============================================================================
# Node resolution
# =============================================================================
_NODE_CACHE: Dict[str, Any] = {}


def _node_candidates() -> List[str]:
    """Candidate node binaries, best first.

    The version-suffixed tool directories must be ordered by PARSED version, not
    by name: a reverse string sort puts ``node-26.7.0`` above ``node-26.12.1``
    ('7' > '1') and would quietly pin an older runtime whenever PATH has none.
    """
    out: List[str] = []
    explicit = _env("HERMES_TASTE_NODE")
    if explicit:
        out.append(os.path.expanduser(explicit))
    found = shutil.which("node")
    if found:
        out.append(found)

    def _version_key(path: str) -> Tuple[int, ...]:
        match = re.search(r"node-v?(\d+)\.(\d+)\.(\d+)", path)
        if not match:
            return (0, 0, 0)
        return tuple(int(part) for part in match.groups())  # type: ignore[return-value]

    versioned: List[str] = []
    for pattern in (
        "~/.hermes/tools/node-*/bin/node",
        "~/.nvm/versions/node/*/bin/node",
    ):
        versioned.extend(glob.glob(os.path.expanduser(pattern)))
    for path in sorted(versioned, key=_version_key, reverse=True):
        out.append(path)
    for plain in ("~/.volta/bin/node", "/usr/local/bin/node", "/usr/bin/node",
                  "/opt/homebrew/bin/node", "/opt/local/bin/node"):
        out.append(os.path.expanduser(plain))

    seen: set = set()
    unique: List[str] = []
    for path in out:
        if path and path not in seen and os.path.isfile(path) and os.access(path, os.X_OK):
            seen.add(path)
            unique.append(path)
    return unique


def _node_version(exe: str) -> Optional[Tuple[int, int, int]]:
    try:
        proc = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=15)
        raw = (proc.stdout or proc.stderr or "").strip().lstrip("v")
        parts = raw.split(".")
        if len(parts) >= 3:
            return (int(parts[0]), int(parts[1]), int(parts[2]))
        if len(parts) == 2:
            return (int(parts[0]), int(parts[1]), 0)
    except Exception:
        return None
    return None


def _node_info(refresh: bool = False) -> Dict[str, Any]:
    """Resolve a Node >= 22 binary. The skill's scripts refuse anything older
    (they need global WebSocket + fetch), so report the version, not just a path."""
    if _NODE_CACHE.get("info") and not refresh:
        return _NODE_CACHE["info"]
    best: Optional[Dict[str, Any]] = None
    for exe in _node_candidates():
        version = _node_version(exe)
        if version is None:
            continue
        entry = {
            "path": exe,
            "version": ".".join(str(p) for p in version),
            "ok": version >= (22, 0, 0),
        }
        if entry["ok"]:
            best = entry
            break
        if best is None:
            best = entry
    info = best or {
        "path": "",
        "version": "",
        "ok": False,
        "error": (
            "No Node.js found. The taste scripts need Node 22+. Install one "
            "(e.g. `pip install nodejs-bin` is not enough — use nvm, apt, or point "
            "HERMES_TASTE_NODE at a node binary)."
        ),
    }
    _NODE_CACHE["info"] = info
    return info


# =============================================================================
# Chrome resolution + sandbox probe
# =============================================================================
_CHROME_CACHE: Dict[str, Any] = {}
_CHROME_PROBE_TTL_S = 7 * 24 * 3600


def _write_atomic(path: Path, body: str, mode: Optional[int] = None) -> bool:
    """Write a file so a concurrent reader never sees half of it.

    Two Hermes sessions (or a session and a cron run) resolve Chrome at the same
    time; a plain write_text can leave a truncated wrapper or an empty cache that
    the other process then trusts. Same-directory temp + os.replace is atomic on
    every platform we run on.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".tmp{os.getpid()}")
        tmp.write_text(body, encoding="utf-8")
        if mode is not None:
            tmp.chmod(mode)
        os.replace(tmp, path)
        return True
    except Exception:
        logger.warning("taste: could not write %s", path, exc_info=True)
        return False


def _prune_stale_profiles(max_age_s: int = 6 * 3600) -> int:
    """Remove Chrome profile dirs a killed run left behind.

    The scripts profile under $TASTE_SKILL_TMP (our state dir) and normally delete
    their own folder; a SIGKILL or a host reboot leaves `run-*` trees that grow
    forever. Returns how many were removed (reported by taste_status).
    """
    removed = 0
    root = _state_dir() / "tmp"
    if not root.is_dir():
        return 0
    now = time.time()
    for base in root.rglob("*"):
        if not base.is_dir():
            continue
        name = base.name
        if not (name.startswith("run-") or name in ("consistency", "perf", "fx", "moments", "shoot")):
            continue
        try:
            age = now - base.stat().st_mtime
        except OSError:
            continue
        if age < max_age_s:
            continue
        try:
            # a profile still in use is recent by definition: the mtime moves
            shutil.rmtree(base, ignore_errors=True)
            removed += 1
        except Exception:
            continue
    return removed


def _dir_size(path: Path) -> int:
    total = 0
    try:
        for entry in path.rglob("*"):
            try:
                if entry.is_file():
                    total += entry.stat().st_size
            except OSError:
                continue
    except Exception:
        return total
    return total


def _chrome_candidates() -> List[str]:
    out: List[str] = []
    for key in ("HERMES_TASTE_CHROME", "CHROME_PATH"):
        explicit = _env(key)
        if explicit:
            out.append(os.path.expanduser(explicit))
    home = os.path.expanduser("~")
    # Playwright / Puppeteer managed Chromium (the common case on a Linux box
    # with no system Chrome) — newest revision first.
    for pattern in (
        "~/.cache/ms-playwright/chromium-*/chrome-linux64/chrome",
        "~/.cache/ms-playwright/chromium-*/chrome-linux/chrome",
        "~/.cache/ms-playwright/chromium_headless_shell-*/chrome-linux/headless_shell",
        "~/.cache/puppeteer/chrome/*/chrome-linux64/chrome",
        "~/Library/Caches/ms-playwright/chromium-*/chrome-mac/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/snap/bin/chromium",
        "/usr/bin/microsoft-edge",
        "/opt/google/chrome/chrome",
    ):
        for path in sorted(glob.glob(os.path.expanduser(pattern)), reverse=True):
            out.append(path)
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
        found = shutil.which(name)
        if found:
            out.append(found)
    seen: set = set()
    unique: List[str] = []
    for path in out:
        if path and path not in seen and os.path.isfile(path) and os.access(path, os.X_OK):
            seen.add(path)
            unique.append(path)
    return unique


def _probe_chrome(exe: str, timeout: int = 40) -> Tuple[bool, str]:
    """Does this binary actually start the way the scripts start it?

    The flags below are the ones consistency.mjs/gate.mjs/perf.mjs pass. That
    matters: a plain ``--headless=new --dump-dom`` starts fine on a host whose
    user-namespace sandbox is blocked (Ubuntu 23.10+ AppArmor), while the
    scripts' own argv (``--remote-debugging-port=0`` and friends) aborts with
    "No usable sandbox!" — a probe that differs from the real launch reports a
    healthy Chrome and then every browser tool fails. Success is the DevTools
    banner the scripts themselves wait for.
    """
    profile = tempfile.mkdtemp(prefix="taste-probe-")
    argv = [
        exe,
        "--headless=new",
        "--remote-debugging-port=0",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--mute-audio",
        "--hide-scrollbars",
        "--disable-gpu",
        "--use-angle=swiftshader",
        "--enable-unsafe-swiftshader",
        "--window-size=1440,900",
        "about:blank",
    ]
    proc = None
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=(os.name == "posix"),
        )
        deadline = time.time() + timeout
        buf = ""
        while time.time() < deadline:
            line = proc.stderr.readline() if proc.stderr else ""
            if not line:
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
                continue
            buf += line
            if "DevTools listening on ws://" in buf:
                return True, ""
        return False, buf[:4000] or f"chrome exited with {proc.poll()}"
    except Exception as exc:  # pragma: no cover - environment dependent
        return False, str(exc)
    finally:
        if proc is not None and proc.poll() is None:
            try:
                if os.name == "posix":
                    os.killpg(os.getpgid(proc.pid), 9)
                else:
                    proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
        shutil.rmtree(profile, ignore_errors=True)


def _write_no_sandbox_wrapper(exe: str) -> Optional[str]:
    """Chrome on Ubuntu 23.10+ (AppArmor-restricted unprivileged user
    namespaces) aborts with "No usable sandbox!". The scripts pass no
    --no-sandbox and cannot be told to, but they DO honour CHROME_PATH — so
    point CHROME_PATH at a two-line wrapper that adds the flag.

    POSIX only: the shim is a `/bin/sh` script. On Windows a `#!/bin/sh` file is
    not executable by CreateProcess, so writing one there would turn a working
    browser into an unusable path — Windows gets the honest "no usable browser"
    answer instead (its Chrome starts without the user-namespace problem).
    """
    if os.name != "posix":
        return None
    wrapper = _state_dir() / "chrome"
    body = f'#!/bin/sh\nexec {shlex.quote(exe)} --no-sandbox "$@"\n'
    return str(wrapper) if _write_atomic(wrapper, body, 0o755) else None


def _chrome_info(refresh: bool = False) -> Dict[str, Any]:
    """Resolve Chrome and the flags this box needs, cached in the state dir."""
    if _CHROME_CACHE.get("info") and not refresh:
        return _CHROME_CACHE["info"]

    cache_file = _state_dir() / "chrome.json"
    cached: Dict[str, Any] = {}
    if not refresh:
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            cached = {}

    if not _CHROME_CACHE.get("pruned"):
        _CHROME_CACHE["pruned"] = True
        try:
            pruned = _prune_stale_profiles()
            if pruned:
                logger.info("taste: pruned %d stale Chrome profile(s)", pruned)
        except Exception:
            logger.debug("taste: profile prune skipped", exc_info=True)

    candidates = _chrome_candidates()
    cached_source = cached.get("source")
    if cached_source and cached_source in candidates and cached.get("chrome_path"):
        if os.path.isfile(cached.get("chrome_path") or ""):
            age = time.time() - float(cached.get("ts") or 0)
            if age < _CHROME_PROBE_TTL_S:
                info = dict(cached)
                info["cached"] = True
                _CHROME_CACHE["info"] = info
                return info

    info: Dict[str, Any] = {
        "source": "",
        "chrome_path": "",
        "mode": "unavailable",
        "ok": False,
        "detail": "",
    }
    for exe in candidates:
        ok, stderr = _probe_chrome(exe)
        if ok:
            info = {
                "source": exe,
                "chrome_path": exe,
                "mode": "sandbox",
                "ok": True,
                "detail": "Chrome starts headless as-is.",
                "ts": time.time(),
                "cached": False,
            }
            break
        needs_no_sandbox = ("sandbox" in stderr.lower()) or ("suid" in stderr.lower())
        wrapper = _write_no_sandbox_wrapper(exe) if needs_no_sandbox else None
        if wrapper:
            ok2, stderr2 = _probe_chrome(wrapper)
            if ok2:
                info = {
                    "source": exe,
                    "chrome_path": wrapper,
                    "mode": "no-sandbox",
                    "ok": True,
                    "detail": (
                        "This host blocks Chrome's user-namespace sandbox (AppArmor "
                        "restricts unprivileged user namespaces on Ubuntu 23.10+), so "
                        "CHROME_PATH points at a wrapper that adds --no-sandbox. Local "
                        "page checks only — never browse untrusted sites through it."
                    ),
                    "ts": time.time(),
                    "cached": False,
                }
                break
            stderr = stderr2
        info["detail"] = (stderr or "unknown failure")[:600]

    if info["mode"] == "unavailable":
        info["detail"] = (
            "No usable Chrome/Chromium/Edge found. Install one, or point "
            "HERMES_TASTE_CHROME (or CHROME_PATH) at a browser binary. The last "
            "probe said: " + (info.get("detail") or "nothing")
        )[:900]
    else:
        _write_atomic(cache_file, json.dumps(info, indent=2))

    _CHROME_CACHE["info"] = info
    return info


# =============================================================================
# Script runner
# =============================================================================
class TasteError(RuntimeError):
    """A precondition the caller can fix (no Node, no Chrome, bad folder)."""


def _project_dir(args: Dict[str, Any]) -> Path:
    raw = args.get("project_dir") or _env("HERMES_TASTE_PROJECT_DIR") or os.getcwd()
    path = Path(os.path.expanduser(str(raw))).resolve()
    if not path.is_dir():
        raise TasteError(f"project_dir is not a directory: {path}")
    return path


def _clip(text: str, limit: Optional[int] = None) -> Tuple[str, bool]:
    """Keep the head and the tail: script verdicts and FAIL lists live at the
    end, the deal/type output at the start — neither may be dropped."""
    limit = limit or _env_int("HERMES_TASTE_OUTPUT_CHARS", 12000)
    text = text or ""
    if len(text) <= limit:
        return text, False
    head = int(limit * 0.6)
    tail = limit - head
    omitted = len(text) - head - tail
    return (
        text[:head]
        + f"\n... [{omitted} chars omitted — output clipped, see the fields below] ...\n"
        + text[-tail:],
        True,
    )


def _hints(script: str, exit_code: Optional[int]) -> str:
    table: Dict[str, Dict[int, str]] = {
        "gate.mjs": {
            1: "GATE: FAILs remain (or the repair rounds are used up) — the build may not end. Fix them, or waive a genuine false positive in .taste-skill/waivers.json, then run again.",
            2: "the gate could not run: a bad flag value, an unreadable build marker, or the checks passed 9.5 minutes. This is not a pass.",
            3: "GATE: SETUP — the gate cannot check this target (not a local page, or the page is not a file it can serve). Arm the right target (mode=arm with a local page) and run again. Nothing was judged.",
        },
        "consistency.mjs": {
            1: "FAILs found — fix them; WARNs need a judgement call, not a fix.",
            2: "the page could not be checked at all (bad path, no Chrome, port busy, or the page threw). Nothing was judged.",
        },
        "copy-lint.mjs": {
            1: "copy FAILs (slop words, stock phrases, machine residue, a device used as a tic) — the gate blocks on these.",
            2: "usage error or an unreadable file (a strict parser: an unknown flag also lands here).",
        },
        "perf.mjs": {
            1: "a performance check FAILed — see the budget in references/perf.md.",
            2: "the run timed out; results below are partial.",
        },
        "start.mjs": {
            2: "that palette/type pairing is not on this kind's list (pass force=true only with a reason).",
        },
        "photos.mjs": {
            1: "usage error (a strict subcommand was given bad arguments), or the trade/library cannot answer — read the message.",
        },
        "icons.mjs": {
            1: "no icon resolved (the name is not in that set) or the fetch could not write.",
        },
    }
    if exit_code is None:
        return "the script did not finish (timeout or killed) — narrow the run (fewer widths/runs) or raise timeout."
    return table.get(script, {}).get(int(exit_code), "")


_PROJECT_LOCKS: Dict[str, Any] = {}


def _project_lock(project_dir: Path, wait_s: Optional[int] = None):
    """Exclusive lock per project directory.

    gate.mjs writes .taste-skill/build.json, start.mjs appends to history.json,
    consistency.mjs and shoot.mjs own crops/tiles. Two agent turns (or two
    sessions) running the same project concurrently clobber those files: the
    gate can read a half-written marker and report "unreadable", or two rounds
    can overwrite each other's verdict. Serializing per project costs nothing —
    a browser run is the expensive part and they cannot usefully overlap anyway.
    """
    import threading

    key = str(project_dir.resolve())
    entry = _PROJECT_LOCKS.setdefault(key, {"lock": threading.Lock(), "depth": 0})

    class _Guard:
        """In-process lock + an OS file lock.

        The thread lock alone only protects one Hermes process. Two sessions (or
        a CLI run next to the gateway) share the same `.taste-skill/`, so the
        marker/history/crops still raced. `flock` (POSIX) and `msvcrt.locking`
        (Windows) are held by the OS and released automatically when a process
        dies, so a killed run cannot leave the project locked forever.
        """

        def __enter__(self_inner):
            limit = float(wait_s if wait_s is not None else _env_int("HERMES_TASTE_LOCK_WAIT", 300))
            got = entry["lock"].acquire(timeout=max(1.0, limit))
            if not got:
                raise TasteError(
                    f"another taste run has been holding {project_dir} for over {int(limit)}s in this "
                    "session; let it finish (or raise HERMES_TASTE_LOCK_WAIT)"
                )
            self_inner._fh = None
            try:
                lock_dir = project_dir / ".taste-skill"
                lock_dir.mkdir(parents=True, exist_ok=True)
                fh = open(lock_dir / ".lock", "a+b")
                deadline = time.time() + max(1.0, limit)
                while True:
                    try:
                        if os.name == "posix":
                            import fcntl
                            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        else:  # pragma: no cover - Windows
                            import msvcrt
                            fh.seek(0)
                            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        self_inner._fh = fh
                        break
                    except OSError:
                        if time.time() > deadline:
                            fh.close()
                            entry["lock"].release()
                            raise TasteError(
                                f"another Hermes process is running taste tools in {project_dir} "
                                f"(waited {int(limit)}s). They share .taste-skill/ state, so the run "
                                "was refused rather than risking a clobbered marker or history."
                            )
                        time.sleep(0.25)
            except TasteError:
                raise
            except Exception:
                # a filesystem that cannot host the lock must not break the run
                logger.debug("taste: project file lock unavailable", exc_info=True)
            return self_inner

        def __exit__(self_inner, *exc_info):
            fh = getattr(self_inner, "_fh", None)
            if fh is not None:
                try:
                    if os.name == "posix":
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    else:  # pragma: no cover - Windows
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except Exception:
                    pass
                try:
                    fh.close()
                except Exception:
                    pass
            try:
                entry["lock"].release()
            except Exception:
                pass
            return False

    return _Guard()


def _run_script(
    script: str,
    argv: Sequence[str],
    *,
    project_dir: Path,
    timeout: int,
    needs_browser: bool = False,
    stdin_text: Optional[str] = None,
) -> Dict[str, Any]:
    """Run one vendored script and return a structured, honest result."""
    scripts_dir = SCRIPTS_DIR
    kit_root = SKILL_DIR
    action = str(argv[0]) if argv else ""
    if action in KIT_WRITING_ACTIONS.get(script, set()):
        # index / gallery / publish write next to the script; run the copy so the
        # vendored tree stays untouched (and a read-only install still works)
        kit_root = _kit_workdir()
        scripts_dir = kit_root / "scripts"
    path = scripts_dir / script
    if not path.is_file():
        raise TasteError(f"vendored script missing: {path}")

    node = _node_info()
    if not node.get("ok"):
        raise TasteError(node.get("error") or f"Node 22+ required (found {node.get('version') or 'nothing'})")

    env = dict(os.environ)
    env["PATH"] = str(Path(node["path"]).parent) + os.pathsep + env.get("PATH", "")
    env.setdefault("TASTE_SKILL_TMP", str(_state_dir() / "tmp"))
    env.setdefault("NO_COLOR", "1")
    env.setdefault("FORCE_COLOR", "0")
    Path(env["TASTE_SKILL_TMP"]).mkdir(parents=True, exist_ok=True)

    if needs_browser or script in BROWSER_SCRIPTS:
        # gate.mjs spawns consistency.mjs + the layout checker as children and
        # they inherit this process's env, so CHROME_PATH must be set for the
        # gate itself, not only for the scripts that open a browser directly.
        chrome = _chrome_info()
        if not chrome.get("ok"):
            raise TasteError(chrome.get("detail") or "no usable Chrome/Chromium found")
        env["CHROME_PATH"] = chrome["chrome_path"]
        # The scripts put their Chrome profiles under TASTE_SKILL_TMP when set.
        env["TASTE_SKILL_TMP"] = str(_state_dir() / "tmp")

    cmd = [node["path"], str(path)] + [str(a) for a in argv if a is not None]
    started = time.time()
    with _project_lock(project_dir):
        return _spawn_and_collect(
            cmd, script=script, project_dir=project_dir, timeout=timeout,
            stdin_text=stdin_text, kit_root=kit_root, started=started,
            env=env, needs_browser=needs_browser or script in BROWSER_SCRIPTS,
        )


def _spawn_and_collect(
    cmd: Sequence[str],
    *,
    script: str,
    project_dir: Path,
    timeout: int,
    stdin_text: Optional[str],
    kit_root: Path,
    started: float,
    env: Dict[str, str],
    needs_browser: bool,
) -> Dict[str, Any]:
    """Spawn the CLI, collect its output, kill the tree on timeout/interrupt."""
    try:
        proc = _spawn(
            cmd,
            cwd=str(project_dir),
            env=env,
            stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
    except Exception as exc:
        raise TasteError(f"could not start {script}: {exc}") from exc

    timed_out = False
    interrupted = False
    try:
        out, _ = proc.communicate(input=stdin_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_tree(proc)
        try:
            out, _ = proc.communicate(timeout=10)
        except Exception:
            out = ""
    except KeyboardInterrupt:
        # The agent's own turn was cancelled mid-run: the child tree (and its
        # Chrome) must die with it, then the interrupt is re-raised so the tool
        # call really stops instead of silently reporting empty output.
        interrupted = True
        kill_tree(proc, grace=2.0)
        raise
    except BaseException:
        kill_tree(proc)
        raise

    duration_ms = int((time.time() - started) * 1000)
    output, truncated = _clip(out or "")
    exit_code = None if timed_out else proc.returncode
    result: Dict[str, Any] = {
        "ok": bool(exit_code == 0),
        "exit_code": exit_code,
        "script": script,
        "kit_root": str(kit_root),
        "argv": cmd[2:],
        "cwd": str(project_dir),
        "duration_ms": duration_ms,
        "truncated": truncated,
        "output": output,
    }
    if timed_out:
        result["timeout"] = True
        result["ok"] = False
    if interrupted:  # pragma: no cover - defensive, the branch re-raises
        result["interrupted"] = True
    hint = _hints(script, exit_code)
    if hint:
        result["hint"] = hint
    if needs_browser or script in BROWSER_SCRIPTS:
        result["chrome"] = _chrome_info().get("mode")
    return result


def _fail(message: str, **extra: Any) -> str:
    payload = {"ok": False, "error": message}
    payload.update(extra)
    return json.dumps(payload, ensure_ascii=False)


def _ok(payload: Dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _extra_args(args: Dict[str, Any]) -> List[str]:
    """Optional advanced flags. Already a list of argv tokens — never a shell
    string, so a value can carry spaces without becoming two arguments."""
    raw = args.get("extra_args") or []
    if isinstance(raw, str):
        raw = shlex.split(raw)
    out: List[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise TasteError("extra_args must be strings")
        if "\x00" in item or "\n" in item:
            raise TasteError("extra_args may not contain NUL or newlines")
        out.append(item)
    return out


def _flag(args: Dict[str, Any], key: str, flag: Optional[str] = None) -> List[str]:
    """Append ``--flag value`` when the key is present and non-empty."""
    value = args.get(key)
    if value is None or value is False or value == "":
        return []
    token = flag or ("--" + key.replace("_", "-"))
    if value is True:
        return [token]
    if isinstance(value, (list, tuple)):
        return [token, ",".join(str(v) for v in value)]
    return [token, str(value)]


def _switch(args: Dict[str, Any], key: str, flag: Optional[str] = None) -> List[str]:
    """Append a bare ``--flag`` only when the key is truthy."""
    if not args.get(key):
        return []
    return [flag or ("--" + key.replace("_", "-"))]


# =============================================================================
# Tool: taste_status
# =============================================================================

#: Upstream commands that WRITE inside the skill folder (index.json, the
#: galleries, publish/). Running them against the vendored tree would dirty a
#: versioned, byte-identical copy — and fail outright on a read-only install.
KIT_WRITING_ACTIONS = {
    "effects.mjs": {"index", "gallery", "publish"},
    "moments.mjs": {"index", "gallery"},
}

_KIT_LOCK: Dict[str, Any] = {}


def _kit_workdir() -> Path:
    """A writable copy of the vendored skill for commands that publish.

    Built once per content version (the upstream tree hash decides staleness) and
    reused afterwards, so the vendored tree keeps its byte-identical invariant
    and a read-only install still works.
    """
    import hashlib
    import threading

    lock = _KIT_LOCK.setdefault("lock", threading.Lock())
    with lock:
        target = _state_dir() / "kit"
        stamp = target / ".source-sha256"
        try:
            desired = hashlib.sha256(
                ((PLUGIN_DIR / "UPSTREAM.json").read_text(encoding="utf-8")).encode()
            ).hexdigest()
        except Exception:
            desired = ""
        try:
            if stamp.is_file() and stamp.read_text(encoding="utf-8").strip() == desired:
                return target
        except Exception:
            pass
        shutil.rmtree(target, ignore_errors=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(SKILL_DIR, target, symlinks=True)
        _write_atomic(stamp, desired or "unknown")
        logger.info("taste: built the kit work copy at %s", target)
        return target



def _guard_write_target(target: Any, project_dir: Path, what: str) -> None:
    """Refuse to write into the vendored skill or the plugin folder.

    A real project can have `assets/` symlinked (or copied) from the skill, and
    `--out assets/img` then resolves *through* the link into a versioned tree:
    the fetch succeeded and silently modified the vendored asset library (an
    untracked `skill/assets/img/` broke the byte-identical invariant). Publishing
    must land in the caller's project; anything that resolves inside the skill is
    a mistake worth stopping with a fix, not a warning.
    """
    if target is None or target is True or str(target).strip() == "":
        return
    raw = Path(str(target))
    path = raw if raw.is_absolute() else (project_dir / raw)
    try:
        resolved = path.resolve()
    except Exception:
        return
    for guarded, label in ((SKILL_DIR, "the vendored skill"), (PLUGIN_DIR, "the plugin folder")):
        try:
            inside = resolved == guarded or guarded in resolved.parents
        except Exception:
            inside = False
        if inside:
            raise TasteError(
                f"{what}: refusing to write to {resolved} — that is inside {label}. "
                "Write into the project instead (a path under project_dir that is not the skill), "
                "or copy the assets into the site first; publishing into the vendored tree would "
                "modify a versioned, byte-identical copy."
            )


def _build_state(project_dir: Optional[Path]) -> Dict[str, Any]:
    """The gate keeps its build in .taste-skill/ — surface it so the agent does
    not have to guess whether a build is armed."""
    if project_dir is None:
        return {"armed": None}
    marker = project_dir / ".taste-skill" / "build.json"
    done_marker = project_dir / ".taste-skill" / "build.done.json"
    gate_marker = project_dir / ".taste-skill" / "gate.json"
    state: Dict[str, Any] = {"armed": False}
    try:
        if marker.is_file():
            data = json.loads(marker.read_text(encoding="utf-8"))
            state = {
                "armed": True,
                "page": data.get("page") or data.get("url") or "",
                "kind": data.get("kind") or data.get("page_kind") or "",
                "round": data.get("round"),
                "rounds": data.get("rounds"),
                "marker": str(marker),
            }
        elif done_marker.is_file():
            state = {"armed": False, "closed": True, "marker": str(done_marker)}
        elif gate_marker.is_file():
            data = json.loads(gate_marker.read_text(encoding="utf-8"))
            state = {"armed": False, "open_rounds": data.get("rounds"), "marker": str(gate_marker)}
    except Exception as exc:
        state = {"armed": None, "error": f"could not read build marker: {exc}"}
    return state


def _kit_counts() -> Dict[str, Any]:
    """Counts from the four vendored kits, so a caller knows what can be dealt
    without running a deal (and can spot an unindexed kit before it fails)."""
    out: Dict[str, Any] = {}
    for name, rel in (
        ("effects", "assets/effects/index.json"),
        ("moments", "assets/moments/index.json"),
        ("photos", "assets/photos/photos.json"),
        ("icons", "assets/icons/index.json"),
    ):
        path = SKILL_DIR / rel
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            out[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "path": str(path)}
            continue
        if isinstance(data, dict):
            listing = data.get("effects") or data.get("moments") or data.get("photos")
            if isinstance(listing, list):
                count = len(listing)
            elif isinstance(data.get("apps"), list):
                count = sum(len(v) for k, v in data.items() if isinstance(v, list))
            else:
                count = len(data)
        elif isinstance(data, list):
            count = len(data)
        else:
            count = 0
        out[name] = {"ok": True, "count": count, "path": str(path)}
    return out


def _handle_taste_status(args: Dict[str, Any], **kwargs: Any) -> str:
    try:
        refresh = bool(args.get("refresh"))
        project_dir: Optional[Path]
        try:
            project_dir = _project_dir(args)
        except TasteError:
            project_dir = None
        node = _node_info(refresh=refresh)
        chrome = _chrome_info(refresh=refresh)
        skill_md = SKILL_DIR / "SKILL.md"
        version = ""
        skill_name = ""
        try:
            text = skill_md.read_text(encoding="utf-8")[:2000]
            for line in text.splitlines():
                if line.startswith("name:"):
                    skill_name = line.split(":", 1)[1].strip()
                if "tasteskill" in line and not version:
                    for token in line.replace(",", " ").split():
                        if token.startswith("tasteskill"):
                            version = token.strip(" .`")
        except Exception:
            pass
        upstream: Dict[str, Any] = {}
        try:
            upstream = json.loads((PLUGIN_DIR / "UPSTREAM.json").read_text(encoding="utf-8"))
        except Exception:
            upstream = {}
        missing = [name for name in SCRIPTS if not (SCRIPTS_DIR / name).is_file()]
        refs = sorted(p.name for p in REFERENCES_DIR.glob("*.md")) if REFERENCES_DIR.is_dir() else []
        node_ready = bool(node.get("ok"))
        browser_ready = bool(chrome.get("ok"))
        build = _build_state(project_dir)
        state = _state_dir()
        kits = _kit_counts()
        kits_ok = all(v.get("ok") for v in kits.values())
        # The gate's own marker carries the verdict and the round it is on.
        gate_state: Dict[str, Any] = {}
        if project_dir is not None:
            try:
                raw = json.loads((project_dir / ".taste-skill" / "build.json").read_text(encoding="utf-8"))
                gate_state = {
                    "status": raw.get("status"),
                    "round": raw.get("round"),
                    "rounds": raw.get("rounds"),
                    "fails": raw.get("fails"),
                    "last_run": raw.get("lastRun") or raw.get("last_run"),
                }
            except Exception:
                gate_state = {}
        return _ok(
            {
                # `ok` is the whole toolset: every script present, node, browser, kits.
                "ok": bool(node_ready and browser_ready and not missing and kits_ok),
                "node_ready": node_ready,
                "browser_ready": browser_ready,
                "ready_without_browser": bool(node_ready and not missing),
                "plugin": "hermes-taste",
                "version": "1.0.0",
                "refreshed": refresh,
                "state_dir": str(state),
                "state_bytes": _dir_size(state),
                "node": node,
                "chrome": {
                    "ok": chrome.get("ok"),
                    "mode": chrome.get("mode"),
                    "source": chrome.get("source"),
                    "chrome_path": chrome.get("chrome_path"),
                    "cached": chrome.get("cached"),
                    "detail": chrome.get("detail"),
                },
                "skill": {
                    "dir": str(SKILL_DIR),
                    "name": skill_name,
                    "version": version,
                    "upstream": upstream,
                    "scripts_present": len(SCRIPTS) - len(missing),
                    "scripts_missing": missing,
                    "references": refs,
                    "references_count": len(refs),
                },
                "kits": kits,
                "project_dir": str(project_dir) if project_dir else None,
                "project_bytes": _dir_size(project_dir / ".taste-skill") if project_dir else None,
                "build": build,
                "gate": gate_state,
                "env": {
                    "HERMES_TASTE_NODE": _env("HERMES_TASTE_NODE"),
                    "HERMES_TASTE_CHROME": _env("HERMES_TASTE_CHROME"),
                    "HERMES_TASTE_STATE_DIR": _env("HERMES_TASTE_STATE_DIR"),
                    "HERMES_TASTE_PROJECT_DIR": _env("HERMES_TASTE_PROJECT_DIR"),
                    "HERMES_TASTE_TIMEOUT": _env_int("HERMES_TASTE_TIMEOUT", 240),
                    "HERMES_TASTE_TIMEOUT_BROWSER": _env_int("HERMES_TASTE_TIMEOUT_BROWSER", 900),
                },
            }
        )
    except Exception as exc:
        return _fail(f"status failed: {exc}")


# =============================================================================
# Tool: taste_guide
# =============================================================================
def _handle_taste_guide(args: Dict[str, Any], **kwargs: Any) -> str:
    try:
        topic = str(args.get("topic") or "skill").strip()
        refs = sorted(p.name for p in REFERENCES_DIR.glob("*.md")) if REFERENCES_DIR.is_dir() else []
        if topic in ("list", "index", "references"):
            return _ok(
                {
                    "ok": True,
                    "skill_md": str(SKILL_DIR / "SKILL.md"),
                    "skill_md_bytes": (SKILL_DIR / "SKILL.md").stat().st_size
                    if (SKILL_DIR / "SKILL.md").is_file()
                    else 0,
                    "references": refs,
                    "scripts": sorted(SCRIPTS.keys()),
                }
            )

        if topic in ("skill", "skill.md", "SKILL.md", ""):
            path = SKILL_DIR / "SKILL.md"
        else:
            name = str(topic).replace("references/", "").replace("\\", "/")
            path = None
            for candidate in (name, name + ".md"):
                for base in (REFERENCES_DIR, SKILL_DIR):
                    probe = (base / candidate)
                    try:
                        resolved = probe.resolve()
                        # a topic is a name, never a path: "../../etc/passwd"
                        # resolved fine and was served before this guard
                        if SKILL_DIR.resolve() not in resolved.parents and resolved != SKILL_DIR.resolve():
                            continue
                    except Exception:
                        continue
                    if resolved.is_file():
                        path = resolved
                        break
                if path is not None:
                    break
            if path is None:
                raise TasteError(
                    f"unknown topic {topic!r}. Use 'skill', 'list', or one of: " + ", ".join(refs)
                )

        text = path.read_text(encoding="utf-8")
        limit = _env_int("HERMES_TASTE_GUIDE_CHARS", 40000)
        clipped, truncated = _clip(text, limit)
        return _ok(
            {
                "ok": True,
                "file": str(path),
                "bytes": len(text),
                "truncated": truncated,
                "content": clipped,
            }
        )
    except TasteError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(f"guide failed: {exc}")


# =============================================================================
# Tool: taste_start
# =============================================================================
_START_ACTIONS = {"deal", "css", "types", "brand"}


def _handle_taste_start(args: Dict[str, Any], **kwargs: Any) -> str:
    try:
        action = str(args.get("action") or "types").strip()
        if action not in _START_ACTIONS:
            raise TasteError(f"action must be one of {sorted(_START_ACTIONS)}")
        argv: List[str] = [action]
        argv += _flag(args, "page")
        argv += _flag(args, "trade")
        argv += _flag(args, "palette")
        argv += _flag(args, "type")
        argv += _flag(args, "radius")
        argv += _flag(args, "bg")
        argv += _flag(args, "ink")
        argv += _flag(args, "accent")
        argv += _flag(args, "surface")
        argv += _flag(args, "muted")
        argv += _flag(args, "history")
        argv += _flag(args, "kind")
        argv += _switch(args, "no_record")
        mode = str(args.get("mode") or "").strip()
        if mode in ("dark", "light"):
            argv.append("--" + mode)
        argv += _switch(args, "axis")
        argv += _switch(args, "types_only")
        argv += _switch(args, "no_recent")
        argv += _switch(args, "force")
        argv += _switch(args, "mono")
        if args.get("no_mono"):
            argv.append("--no-mono")
        argv += _extra_args(args)
        project_dir = _project_dir(args)
        return _ok(
            _run_script("start.mjs", argv, project_dir=project_dir, timeout=_timeout_for("start.mjs", args))
        )
    except TasteError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(f"start failed: {exc}")


# =============================================================================
# Tool: taste_gate
# =============================================================================
def _handle_taste_gate(args: Dict[str, Any], **kwargs: Any) -> str:
    try:
        mode = str(args.get("mode") or "run").strip()
        project_dir = _project_dir(args)

        if mode == "status":
            return _ok({"ok": True, "build": _build_state(project_dir), "cwd": str(project_dir)})

        argv: List[str] = []
        if mode == "arm":
            argv.append("--start")
            argv += _flag(args, "page") or _flag(args, "url")
        elif mode == "run":
            argv += _flag(args, "page") or _flag(args, "url")
        elif mode == "done":
            argv.append("--done")
            text = args.get("done_text") or args.get("page") or ""
            if not text:
                raise TasteError("mode=done needs done_text: quote what the user said to close the build")
            argv.append(str(text))
        elif mode == "hook":
            host = str(args.get("hook") or "claude").strip().lower()
            if host not in ("claude", "codex", "antigravity"):
                raise TasteError("hook must be claude, codex or antigravity (gate.mjs rejects anything else)")
            target = str(args.get("page") or args.get("url") or "").strip()
            if not target:
                # without the page the gate takes its "nothing to check" path and
                # writes NOTHING to stdout, so the host receives no decision at all
                raise TasteError(
                    "mode=hook needs page (or url): the agent host passes the file that was being "
                    "stopped on, and gate.mjs prints its {decision, reason} JSON only when it has one"
                )
            argv += ["--hook", host, target]
        else:
            raise TasteError("mode must be arm | run | done | hook | status")

        for key in ("root", "kind", "category", "primary", "profile"):
            argv += _flag(args, key)
        if args.get("rounds") is not None and mode == "arm":
            argv += _flag(args, "rounds")
        if mode == "arm" and args.get("new_build"):
            argv.append("--new")
        if mode == "hook" and args.get("quick"):
            argv.append("--quick")
        argv += _extra_args(args)

        result = _run_script("gate.mjs", argv, project_dir=project_dir, timeout=_timeout_for("gate.mjs", args))
        if mode == "hook" and result.get("exit_code") == 0 and not (result.get("output") or "").strip():
            # upstream semantics: a hook that has nothing to object to stays
            # silent (exit 0 + no stdout = allow). Say so, or an empty result
            # reads as a broken hook.
            result["hook_decision"] = "allow (silent: nothing to object to, or the page was already reported)"
            result["hint"] = (
                "empty output with exit 0 IS the host's allow/continue. The gate only prints "
                "{decision, reason} when it has a build to judge or advice to give."
            )
        return _ok(result)
    except TasteError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(f"gate failed: {exc}")


# =============================================================================
# Tool: taste_check (consistency.mjs — the real-browser reviewer)
# =============================================================================
def _handle_taste_check(args: Dict[str, Any], **kwargs: Any) -> str:
    try:
        target = str(args.get("target") or args.get("page") or "").strip()
        if not target:
            raise TasteError("target is required: a page file, a folder holding index.html, or a URL")
        project_dir = _project_dir(args)
        _guard_write_target(args.get("out"), project_dir, "taste_check")
        argv: List[str] = [target]
        argv += _flag(args, "widths")
        argv += _flag(args, "kind", "--type")
        for key in ("category", "audience", "place", "products", "primary", "profile", "out", "root", "port"):
            argv += _flag(args, key)
        argv += _flag(args, "tiles_tol")
        argv += _flag(args, "narrow")
        argv += _flag(args, "address_allow")
        argv += _flag(args, "probe")
        argv += _switch(args, "no_narrow")
        argv += _switch(args, "no_rhythm_expand")
        argv += _flag(args, "rhythm_widths")
        argv += _switch(args, "quick")
        argv += _switch(args, "json")
        argv += _switch(args, "stops")
        argv += _switch(args, "known_brand")
        argv += _switch(args, "tech_subject")
        for off in ("no_sweep", "no_slow", "no_reduced", "no_hidden", "no_gl_fallback", "no_visuals",
                    "no_address", "no_rhythm", "no_rhythm_expand", "no_motion_hooks", "no_tiles"):
            argv += _switch(args, off)
        argv += _extra_args(args)
        return _ok(
            _run_script(
                "consistency.mjs", argv, project_dir=project_dir,
                timeout=_timeout_for("consistency.mjs", args), needs_browser=True,
            )
        )
    except TasteError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(f"check failed: {exc}")


# =============================================================================
# Tool: taste_copy (copy-lint.mjs)
# =============================================================================
def _handle_taste_copy(args: Dict[str, Any], **kwargs: Any) -> str:
    try:
        raw = args.get("files") or args.get("target") or ""
        base = _project_dir(args)
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                files = []
            elif "," in text and not (base / os.path.expanduser(text)).exists() and not Path(
                os.path.expanduser(text)
            ).exists():
                # A list of paths. Split only when the whole string is not itself
                # a path: a file legally named "a,b.html" must not become two.
                files = [p.strip() for p in text.split(",") if p.strip()]
            else:
                files = [text]
        elif isinstance(raw, (list, tuple)):
            files = [str(p) for p in raw]
        else:
            files = []
        if not files:
            raise TasteError("files is required: one or more page files, folders, .md or .txt drafts")
        project_dir = base
        argv: List[str] = list(files)
        argv += _flag(args, "kind")
        if not args.get("kind"):
            argv += _flag(args, "page")
        argv += _flag(args, "year")
        argv += _switch(args, "json")
        argv += _extra_args(args)
        return _ok(
            _run_script("copy-lint.mjs", argv, project_dir=project_dir, timeout=_timeout_for("copy-lint.mjs", args))
        )
    except TasteError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(f"copy failed: {exc}")


# =============================================================================
# Tool: taste_perf (perf.mjs)
# =============================================================================
def _handle_taste_perf(args: Dict[str, Any], **kwargs: Any) -> str:
    try:
        target = str(args.get("target") or args.get("page") or "").strip()
        if not target:
            raise TasteError("target is required: a page file, a folder, or a URL")
        project_dir = _project_dir(args)
        argv: List[str] = [target]
        widths = args.get("widths")
        if isinstance(widths, (list, tuple)):
            for w in widths:
                argv += ["--w", str(w)]
        elif widths:
            for w in str(widths).replace(" ", "").split(","):
                if w:
                    argv += ["--w", w]
        for key in ("profile", "port", "root"):
            argv += _flag(args, key)
        argv += _flag(args, "runs")
        argv += _flag(args, "json", "--json")
        argv += _extra_args(args)
        return _ok(
            _run_script(
                "perf.mjs", argv, project_dir=project_dir,
                timeout=_timeout_for("perf.mjs", args), needs_browser=True,
            )
        )
    except TasteError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(f"perf failed: {exc}")


# =============================================================================
# Tool: taste_effects
# =============================================================================
_EFFECT_ACTIONS = {"list", "pick", "index", "gallery", "publish", "shot", "perf", "serve"}


def _handle_taste_effects(args: Dict[str, Any], **kwargs: Any) -> str:
    try:
        action = str(args.get("action") or "list").strip()
        if action not in _EFFECT_ACTIONS:
            raise TasteError(f"action must be one of {sorted(_EFFECT_ACTIONS)}")
        if action == "serve":
            raise TasteError(
                "effects.mjs serve blocks forever serving the skill folder; not exposed as a tool. "
                "taste_check and taste_shoot start their own local server."
            )
        project_dir = _project_dir(args)
        _guard_write_target(args.get("out"), project_dir, f"taste_effects {action}")
        argv: List[str] = [action]
        for key in ("page", "palette", "family", "seed", "history", "slots", "count", "on", "out", "url",
                    "profile", "port", "w", "h", "dpr", "wait", "seconds", "palettes", "root",
                    "zoom", "factor"):
            argv += _flag(args, key)
        argv += _switch(args, "json")
        argv += _switch(args, "quiet")
        argv += _switch(args, "tech_subject")
        argv += _switch(args, "interactive")
        argv += _switch(args, "full")
        argv += _switch(args, "reduced")
        argv += _switch(args, "gpu")
        argv += _flag(args, "exclude")
        argv += _extra_args(args)
        needs_browser = action in {"shot", "perf"}
        return _ok(
            _run_script(
                "effects.mjs", argv, project_dir=project_dir,
                timeout=_timeout_for("effects.mjs", args), needs_browser=needs_browser,
            )
        )
    except TasteError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(f"effects failed: {exc}")


# =============================================================================
# Tool: taste_moments
# =============================================================================
_MOMENT_ACTIONS = {"list", "pick", "check", "index", "gallery", "shoot", "sheet", "serve"}


def _handle_taste_moments(args: Dict[str, Any], **kwargs: Any) -> str:
    try:
        action = str(args.get("action") or "list").strip()
        if action not in _MOMENT_ACTIONS:
            raise TasteError(f"action must be one of {sorted(_MOMENT_ACTIONS)}")
        if action == "serve":
            raise TasteError(
                "moments.mjs serve blocks forever serving the skill folder; not exposed as a tool. "
                "taste_check starts its own local server."
            )
        project_dir = _project_dir(args)
        _guard_write_target(args.get("out"), project_dir, f"taste_moments {action}")
        argv: List[str] = [action]
        if action == "check":
            target = str(args.get("target") or args.get("page_file") or "").strip()
            if not target:
                raise TasteError("action=check needs target: the built page .html")
            argv.append(target)
        for key in ("page", "count", "seed", "history", "scene", "effects", "contexts", "exclude",
                    "kind", "fits", "out", "only", "widths", "states", "port", "probe", "profile", "url"):
            argv += _flag(args, key)
        argv += _switch(args, "json")
        argv += _switch(args, "photo")
        argv += _switch(args, "reduced")
        argv += _extra_args(args)
        return _ok(
            _run_script(
                "moments.mjs", argv, project_dir=project_dir,
                timeout=_timeout_for("moments.mjs", args), needs_browser=action in {"shoot"},
            )
        )
    except TasteError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(f"moments failed: {exc}")


# =============================================================================
# Tool: taste_photos
# =============================================================================
_PHOTO_ACTIONS = {"list", "pick", "search", "fetch", "credits", "product-without-photos"}


def _handle_taste_photos(args: Dict[str, Any], **kwargs: Any) -> str:
    try:
        action = str(args.get("action") or "list").strip()
        if action not in _PHOTO_ACTIONS:
            raise TasteError(f"action must be one of {sorted(_PHOTO_ACTIONS)}")
        project_dir = _project_dir(args)
        for key in ("out", "dir"):
            _guard_write_target(args.get(key), project_dir, f"taste_photos {action}")
        argv: List[str] = [action]
        query = args.get("query") or args.get("words")
        if action == "search" and query:
            argv.append(str(query))
        if action == "fetch":
            ids = args.get("ids") or args.get("target")
            if not ids:
                raise TasteError("action=fetch needs ids: the frame ids from pick/search, e.g. 326,m61713103")
            argv.append(str(ids))
        for key in ("trade", "sections", "seed", "history", "count", "tone", "place", "setting",
                    "pictures", "out", "dir", "hero", "big", "adapted", "brief", "min", "orientation",
                    "trade_words", "href", "subject", "page"):
            argv += _flag(args, key)
        argv += _switch(args, "json")
        argv += _switch(args, "draft_lead")
        argv += _switch(args, "no_client_photos")
        argv += _switch(args, "own_land")
        argv += _switch(args, "shop")
        argv += _switch(args, "mono")
        argv += _switch(args, "commons_only")
        argv += _switch(args, "lqip")
        argv += _switch(args, "places")
        argv += _extra_args(args)
        argv += _switch(args, "write")
        argv += _switch(args, "text")
        argv += _switch(args, "no_recent")
        argv += _switch(args, "detail_only")
        if args.get("product_without_photos") or action == "product-without-photos":
            argv.append("--product-without-photos")
        return _ok(
            _run_script("photos.mjs", argv, project_dir=project_dir, timeout=_timeout_for("photos.mjs", args))
        )
    except TasteError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(f"photos failed: {exc}")


# =============================================================================
# Tool: taste_icons
# =============================================================================
_ICON_ACTIONS = {"find", "apps", "list", "fetch", "scan", "check", "measure"}


def _handle_taste_icons(args: Dict[str, Any], **kwargs: Any) -> str:
    try:
        action = str(args.get("action") or "find").strip()
        if action not in _ICON_ACTIONS:
            raise TasteError(f"action must be one of {sorted(_ICON_ACTIONS)}")
        project_dir = _project_dir(args)
        _guard_write_target(args.get("out"), project_dir, f"taste_icons {action}")
        argv: List[str] = [action]
        words = args.get("query") or args.get("names")
        if action == "find":
            if not words:
                raise TasteError("action=find needs query: words from the icon you want, e.g. 'google docs'")
            argv += [str(w) for w in (words.split() if isinstance(words, str) else words)]
        if action == "fetch":
            names = args.get("names") or args.get("ids")
            if names and not args.get("tag") and not args.get("all"):
                argv += [str(n) for n in (names.split(",") if isinstance(names, str) else names)]
        if action == "scan":
            pages = args.get("pages") or args.get("files")
            if not pages:
                raise TasteError("action=scan needs pages: the html files whose diagrams/data-icon tags name icons")
            argv += [str(p) for p in (pages.split(",") if isinstance(pages, str) else pages)]
        for key in ("set", "tag", "out", "base", "limit", "size", "tags", "profile"):
            argv += _flag(args, key)
        argv += _extra_args(args)
        argv += _switch(args, "all")
        argv += _switch(args, "mark")
        argv += _switch(args, "mask")
        argv += _switch(args, "mono")
        argv += _switch(args, "nocrop")
        argv += _switch(args, "tile")
        return _ok(
            _run_script(
                "icons.mjs", argv, project_dir=project_dir,
                timeout=_timeout_for("icons.mjs", args), needs_browser=action == "measure",
            )
        )
    except TasteError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(f"icons failed: {exc}")


# =============================================================================
# Tool: taste_shoot
# =============================================================================
def _handle_taste_shoot(args: Dict[str, Any], **kwargs: Any) -> str:
    try:
        url = str(args.get("url") or args.get("target") or "").strip()
        if not url:
            raise TasteError("url is required: a page file or a folder holding index.html")
        out = str(args.get("out") or "shots/page.png")
        project_dir = _project_dir(args)
        _guard_write_target(out, project_dir, "taste_shoot")
        _guard_write_target(args.get("tiles"), project_dir, "taste_shoot tiles")
        argv: List[str] = ["--url", url, "--out", out]
        for key in ("w", "h", "wait", "port", "root", "tiles", "profile"):
            argv += _flag(args, key)
        if args.get("no_tiles"):
            argv.append("--no-tiles")
        argv += _switch(args, "reduced")
        argv += _switch(args, "dark")
        argv += _extra_args(args)
        return _ok(
            _run_script(
                "shoot.mjs", argv, project_dir=project_dir,
                timeout=_timeout_for("shoot.mjs", args), needs_browser=True,
            )
        )
    except TasteError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(f"shoot failed: {exc}")


# =============================================================================
# /taste slash command
# =============================================================================
def _cmd_taste(raw: str = "") -> str:
    try:
        sub = (raw or "").strip().split(" ")[0] if (raw or "").strip() else "status"
        if sub in ("status", ""):
            return _handle_taste_status({})
        if sub in ("guide", "help", "rules"):
            topic = (raw or "").strip().split(" ", 1)
            if len(topic) > 1:
                return _handle_taste_guide({"topic": topic[1].strip()})
            return _handle_taste_guide({"topic": "list"})
        if sub == "probe":
            return _handle_taste_status({"refresh": True})
        return (
            "taste: usage — /taste [status|guide [reference]|probe]\n"
            "  status  readiness: node, chrome (+ sandbox mode), skill version, armed build\n"
            "  guide   list the references, or print one (e.g. /taste guide layout-v4)\n"
            "  probe   re-probe node/chrome and rewrite the cache"
        )
    except Exception as exc:
        return f"taste: error: {exc}"


# =============================================================================
# Registration
# =============================================================================
_PROJECT_DIR_PROP = {
    "type": "string",
    "description": (
        "Absolute path of the project folder the page lives in. Scripts write and read "
        ".taste-skill/ here (build marker, history, crops, tiles). Defaults to "
        "HERMES_TASTE_PROJECT_DIR or the process working directory."
    ),
}

_EXTRA_ARGS_PROP = {
    "type": "array",
    "items": {"type": "string"},
    "description": "Optional advanced flags, one argv token each (e.g. [\"--no-slow\"]). No shell parsing.",
}


def register(ctx: Any, **kwargs: Any) -> None:
    """Register the taste toolset, its status command, and the /taste command."""
    ready = _node_info().get("ok")

    # ── taste_status ────────────────────────────────────────────────────
    ctx.register_tool(
        name="taste_status",
        toolset="taste",
        schema={
            "description": (
                "Readiness + provenance for the taste (design) toolset: is Node 22+ on this box, which "
                "Chrome/Chromium it will drive and whether that browser needed a --no-sandbox wrapper, "
                "the vendored skill version and upstream commit, which scripts/references are present, "
                "and whether a build is currently armed in the project (.taste-skill/build.json). "
                "Call this first when a taste tool errors, and before promising a page is 'finished'."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "refresh": {
                        "type": "boolean",
                        "description": "re-probe Node and Chrome and rewrite the cache instead of using it",
                    },
                    "project_dir": _PROJECT_DIR_PROP,
                },
                "additionalProperties": False,
            },
        },
        handler=_handle_taste_status,
        description="Report taste readiness: node, chrome (+sandbox mode), skill version, armed build.",
        emoji="🎨",
    )

    # ── taste_guide ─────────────────────────────────────────────────────
    ctx.register_tool(
        name="taste_guide",
        toolset="taste",
        schema={
            "description": (
                "Read the design rules this toolset enforces, from the vendored skill. topic='list' returns "
                "the reference index; topic='skill' (default) returns SKILL.md; any other value returns that "
                "reference file (e.g. 'layout-v4', 'copy', 'photos', 'moments', 'perf', 'gate', 'sections'). "
                "Load SKILL.md BEFORE building a page and the relevant reference (layout-v4.md, copy.md, "
                "sections.md, photos.md, effects-usage.md, moments.md) before the section it governs."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "description": "'list' | 'skill' | a reference name (layout-v4, copy, sections, photos, moments, perf, gate, ...)",
                    }
                },
                "additionalProperties": False,
            },
        },
        handler=_handle_taste_guide,
        description="Read SKILL.md or any reference of the vendored taste skill.",
        emoji="🎨",
    )

    # ── taste_start ─────────────────────────────────────────────────────
    ctx.register_tool(
        name="taste_start",
        toolset="taste",
        schema={
            "description": (
                "Deal the design system for a page: action='deal' gives three palettes and three type "
                "pairings for a kind of page (page/trade), action='css' prints the Google Fonts link, the "
                "stylesheet links and the :root block for a chosen palette+type, action='types' lists every "
                "pairing allowed for the kind, action='brand' builds the same block from a client's own "
                "colours. page kinds: software | gaming | tech | product | service | place. Run this first; "
                "take the FIRST palette and the FIRST pairing unless it clashes with the client's logo."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["deal", "css", "types", "brand"]},
                    "page": {"type": "string", "description": "software|gaming|tech|product|service|place"},
                    "trade": {"type": "string", "description": "cafe, bakery, hotel, law, clinic, saas, devtool, ai, game, hardware, ..."},
                    "palette": {"type": "string", "description": "palette id from action=deal"},
                    "type": {"type": "string", "description": "type pairing id from action=deal"},
                    "radius": {"type": "string", "description": "sharp|soft|round"},
                    "mode": {"type": "string", "description": "dark|light (optional preference)"},
                    "bg": {"type": "string", "description": "action=brand: ground hex"},
                    "ink": {"type": "string", "description": "action=brand: ink hex"},
                    "accent": {"type": "string", "description": "action=brand: accent hex"},
                    "surface": {"type": "string", "description": "action=brand: surface hex"},
                    "muted": {"type": "string", "description": "action=brand: muted hex"},
                    "axis": {"type": "boolean", "description": "keep only faces with a weight/width axis (a word or editorial hero)"},
                    "types_only": {"type": "boolean", "description": "action=deal: only the type pairings"},
                    "no_recent": {"type": "boolean", "description": "do not consult or write the recent-deals history"},
                    "force": {"type": "boolean", "description": "action=css: allow a pairing not listed for the kind"},
                    "mono": {"type": "boolean"},
                    "no_mono": {"type": "boolean"},
                    "history": {"type": "string", "description": "history json path (default .taste-skill/history.json)"},
                    "kind": {"type": "string", "description": "alias of page for action=deal/css (start.mjs reads either)"},
                    "no_record": {"type": "boolean", "description": "do not write the deal into the history file (--no-record)"},
                    "extra_args": _EXTRA_ARGS_PROP,
                    "project_dir": _PROJECT_DIR_PROP,
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
        handler=_handle_taste_start,
        description="Deal palettes/type pairings and print the :root design-system block.",
        emoji="🎨",
    )

    # ── taste_gate ──────────────────────────────────────────────────────
    ctx.register_tool(
        name="taste_gate",
        toolset="taste",
        schema={
            "description": (
                "The finish gate for a build in .taste-skill/. mode='arm' starts a build for a page "
                "(--start page.html, kind/category/primary, rounds); mode='run' executes the checks and "
                "prints the open FAILs (exit 1 = the build may NOT end); mode='done' closes it, quoting "
                "what the user said; mode='status' reads the marker; mode='hook' behaves like an agent "
                "Stop hook. The gate runs the browser reviewer + the layout checker + copy-lint and "
                "blocks on any fixable FAIL. A page is NOT finished until this exits 0 or the user says ship it."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["arm", "run", "done", "status", "hook"]},
                    "page": {"type": "string", "description": "the page: index.html, a folder holding one, or a URL"},
                    "url": {"type": "string", "description": "alias for page when the page is a dev server"},
                    "root": {"type": "string", "description": "served root for a built site"},
                    "kind": {"type": "string", "description": "software|gaming|tech|product|service|place"},
                    "category": {"type": "string", "description": "what is sold, e.g. 'a cafe'"},
                    "primary": {"type": "string", "description": "the page's one main action, e.g. 'Book a table'"},
                    "rounds": {"type": "integer", "description": "mode=arm: how many repair rounds the build gets (default 3)"},
                    "new_build": {"type": "boolean", "description": "mode=arm: start a new build even if one is open"},
                    "done_text": {"type": "string", "description": "mode=done: the user's own words to close the build"},
                    "quick": {"type": "boolean", "description": "mode=hook: quick checks"},
                    "hook": {"type": "string", "enum": ["claude", "codex", "antigravity"],
                             "description": "mode=hook: which agent host is calling (gate.mjs rejects anything else)"},
                    "extra_args": _EXTRA_ARGS_PROP,
                    "profile": {"type": "string", "description": "Chrome profile dir (inside the project or temp)"},
                    "project_dir": _PROJECT_DIR_PROP,
                    "timeout": {"type": "integer", "description": "seconds (default 900 for the gate)"},
                },
                "required": ["mode"],
                "additionalProperties": False,
            },
        },
        handler=_handle_taste_gate,
        description="Arm, run, close or inspect the taste finish gate for a build.",
        emoji="🎨",
    )

    # ── taste_check ─────────────────────────────────────────────────────
    ctx.register_tool(
        name="taste_check",
        toolset="taste",
        schema={
            "description": (
                "The real-browser reviewer (consistency.mjs): opens the page in its own headless Chrome at "
                "each width and reports FAIL/WARN/PASS for layout (off-grid, stagger, right-edge, tilt, "
                "gaps, holes), containment (spill, fold-card, overlap), text (cut-text, orphan, contrast, "
                "heading-scale), nav, chrome (hover), motion, images, forms, a11y, plus the copy checks. "
                "FAIL = the builder must fix it; WARN = judge it. Exit 1 on any FAIL, 2 when the page could "
                "not be checked. Run it on every section you finish, not once at the end."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "page file, folder holding index.html, or URL"},
                    "widths": {"type": "string", "description": "comma list, default 1440,1024,820,768,390"},
                    "quick": {"type": "boolean", "description": "quick pass (fewer widths/checks)"},
                    "json": {"type": "boolean", "description": "machine-readable summary"},
                    "kind": {"type": "string", "description": "software|gaming|tech|product|service|place"},
                    "category": {"type": "string"},
                    "audience": {"type": "string"},
                    "place": {"type": "string", "description": "'Porto,Ribeira' for a place page"},
                    "products": {"type": "string", "description": "comma list of product names"},
                    "primary": {"type": "string"},
                    "root": {"type": "string"},
                    "out": {"type": "string", "description": "folder for the crops"},
                    "port": {"type": "integer"},
                    "profile": {"type": "string"},
                    "stops": {"type": "boolean", "description": "stop at the first FAILing screen"},
                    "known_brand": {"type": "boolean"},
                    "tech_subject": {"type": "boolean"},
                    "no_sweep": {"type": "boolean"},
                    "no_slow": {"type": "boolean"},
                    "no_reduced": {"type": "boolean"},
                    "no_hidden": {"type": "boolean"},
                    "no_gl_fallback": {"type": "boolean"},
                    "no_visuals": {"type": "boolean"},
                    "no_address": {"type": "boolean"},
                    "no_rhythm": {"type": "boolean"},
                    "no_rhythm_expand": {"type": "boolean", "description": "do not expand a collapsed rhythm to the next width"},
                    "narrow": {"type": "string", "description": "the 320px narrow pass width (default 320 whenever a phone width is checked, else off)"},
                    "no_narrow": {"type": "boolean", "description": "skip the 320px narrow pass"},
                    "probe": {"type": "string", "description": "debugging: a JS expression evaluated in the page after the first scroll pass"},
                    "address_allow": {"type": "string", "description": "address pairs allowed on the page, \"a|b\""},
                    "rhythm_widths": {"type": "string", "description": "the widths the vertical-rhythm check runs at (default 1440,768,390)"},
                    "tiles_tol": {"type": "integer", "description": "how far (px) a section may sit off one or two screens (default 24)"},
                    "no_motion_hooks": {"type": "boolean"},
                    "no_tiles": {"type": "boolean"},
                    "extra_args": _EXTRA_ARGS_PROP,
                    "project_dir": _PROJECT_DIR_PROP,
                    "timeout": {"type": "integer"},
                },
                "required": ["target"],
                "additionalProperties": False,
            },
        },
        handler=_handle_taste_check,
        description="Browser reviewer: layout, type, contrast, nav, motion, a11y FAIL/WARN per screen.",
        emoji="🎨",
    )

    # ── taste_copy ──────────────────────────────────────────────────────
    ctx.register_tool(
        name="taste_copy",
        toolset="taste",
        schema={
            "description": (
                "Copy linter (copy-lint.mjs): counts the tells of model-written copy in one or more pages "
                "or drafts — chatbot residue, left placeholders, the old slop words, stock phrases, and any "
                "device used as a tic. FAIL blocks (the gate calls this too); WARN is a judgement call. "
                "Use it on the headline/brief before writing the page, and on the page before the gate."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "files": {
                        "description": "one page/folder/.md/.txt, or a list of them",
                        "anyOf": [
                            {"type": "string"},
                            {"type": "array", "items": {"type": "string"}},
                        ],
                    },
                    "kind": {"type": "string", "description": "software|gaming|tech|product|service|place"},
                    "year": {"type": "integer", "description": "year the copyright line should carry"},
                    "json": {"type": "boolean"},
                    "page": {"type": "string", "description": "kind of page (--page, the same switch as kind); copy-lint accepts either"},
                    "extra_args": _EXTRA_ARGS_PROP,
                    "project_dir": _PROJECT_DIR_PROP,
                },
                "required": ["files"],
                "additionalProperties": False,
            },
        },
        handler=_handle_taste_copy,
        description="Count copy tells (slop words, stock phrases, residue, tics) in a page or draft.",
        emoji="🎨",
    )

    # ── taste_perf ──────────────────────────────────────────────────────
    ctx.register_tool(
        name="taste_perf",
        toolset="taste",
        schema={
            "description": (
                "Performance check (perf.mjs): serves the page, loads it in one headless Chrome at desktop "
                "and phone widths, scrolls it, and reports bytes by type, requests, fonts, images, WebGL "
                "contexts, long tasks, FCP/LCP, layout shift, modules loaded but never mounted. Verdicts "
                "are against the budget in references/perf.md. Exit 1 on a FAIL, 2 on timeout. Host CPU "
                "load caps the timing verdicts at WARN."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "page file, folder, or URL"},
                    "widths": {"description": "list or comma string, default [1440, 390]", "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "integer"}}]},
                    "runs": {"type": "integer", "description": "loads to median over (default 3)"},
                    "root": {"type": "string"},
                    "port": {"type": "integer"},
                    "profile": {"type": "string"},
                    "json": {"type": "string", "description": "write the result json to this file"},
                    "extra_args": _EXTRA_ARGS_PROP,
                    "project_dir": _PROJECT_DIR_PROP,
                    "timeout": {"type": "integer"},
                },
                "required": ["target"],
                "additionalProperties": False,
            },
        },
        handler=_handle_taste_perf,
        description="Performance budget check: bytes, requests, FCP/LCP, CLS, WebGL count.",
        emoji="🎨",
    )

    # ── taste_effects ───────────────────────────────────────────────────
    ctx.register_tool(
        name="taste_effects",
        toolset="taste",
        schema={
            "description": (
                "The shader/pattern effect kit. action='list' (families, cost, palettes, slots), "
                "action='pick' (deal effects for slots: --page + --slots hero,card,card), action='index' "
                "(rescan meta.json), action='gallery'/'publish' (rebuild the browsable gallery), "
                "action='shot'/'perf' (screenshot/measure ONE url). Effects fit tech, gaming and software "
                "pages only — never a cafe, shop or service page."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "pick", "index", "gallery", "publish", "shot", "perf"]},
                    "page": {"type": "string", "description": "tech|gaming|software"},
                    "slots": {"type": "string", "description": "pick: comma list e.g. hero,card,card"},
                    "palettes": {"type": "string", "description": "gallery: a palettes json to render the gallery with"},
                    "port": {"type": "integer", "description": "shot/perf: serve on this port"},
                    "zoom": {"type": "string", "description": "shot: \"x,y,w,h\" to also save an enlarged crop"},
                    "factor": {"type": "integer", "description": "shot: the zoom factor (default 3)"},
                    "root": {"type": "string", "description": "serve: folder to serve (default: the skill folder)"},
                    "extra_args": _EXTRA_ARGS_PROP,
                    "palette": {"type": "string", "description": "light|dark|colour"},
                    "family": {"type": "string"},
                    "count": {"type": "integer"},
                    "on": {"type": "string"},
                    "seed": {"type": "string"},
                    "history": {"type": "string"},
                    "exclude": {"type": "string"},
                    "tech_subject": {"type": "boolean"},
                    "interactive": {"type": "boolean"},
                    "json": {"type": "boolean"},
                    "quiet": {"type": "boolean"},
                    "url": {"type": "string", "description": "shot/perf: the url to capture"},
                    "out": {"type": "string", "description": "shot: output png"},
                    "profile": {"type": "string"},
                    "w": {"type": "integer"},
                    "h": {"type": "integer"},
                    "dpr": {"type": "integer"},
                    "wait": {"type": "integer"},
                    "seconds": {"type": "integer"},
                    "full": {"type": "boolean"},
                    "reduced": {"type": "boolean"},
                    "gpu": {"type": "boolean"},
                    "project_dir": _PROJECT_DIR_PROP,
                    "timeout": {"type": "integer"},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
        handler=_handle_taste_effects,
        description="List, deal, index or screenshot the shader/pattern effect kit.",
        emoji="🎨",
    )

    # ── taste_moments ───────────────────────────────────────────────────
    ctx.register_tool(
        name="taste_moments",
        toolset="taste",
        schema={
            "description": (
                "The scroll/entrance moments kit. action='list' (id, kind, fits, motion), action='pick' "
                "(deal 1-2 moments for a page kind, respecting the WebGL budget), action='check' (audit a "
                "built page: moments, the still rule, cards, WebGL budget), action='index', "
                "action='gallery', action='shoot'/'sheet' (visual sheet of the moments). Every page "
                "carries one dealt moment, two on a long page — the gate holds this."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "pick", "check", "index", "gallery", "shoot", "sheet"]},
                    "page": {"type": "string", "description": "tech|gaming|software|place|product|service"},
                    "target": {"type": "string", "description": "action=check: the built page html"},
                    "count": {"type": "integer", "description": "pick: 1 or 2"},
                    "seed": {"type": "string"},
                    "history": {"type": "string"},
                    "scene": {"type": "string"},
                    "effects": {"type": "string", "description": "comma list of effect ids the page already spends"},
                    "contexts": {"type": "integer"},
                    "exclude": {"type": "string"},
                    "kind": {"type": "string", "description": "text|scroll (list filter)"},
                    "fits": {"type": "string", "description": "hero|section (list filter)"},
                    "photo": {"type": "boolean", "description": "pick only photo-led moments (place/product/service)"},
                    "json": {"type": "boolean"},
                    "out": {"type": "string"},
                    "only": {"type": "string"},
                    "port": {"type": "integer", "description": "serve/shoot: the local port"},
                    "profile": {"type": "string", "description": "shoot: the Chrome profile dir (inside the project or .taste-skill)"},
                    "url": {"type": "string", "description": "shoot one other page of the skill, e.g. assets/moments/_demo/in-card.html"},
                    "extra_args": _EXTRA_ARGS_PROP,
                    "widths": {"type": "string"},
                    "states": {"type": "string"},
                    "probe": {"type": "string"},
                    "reduced": {"type": "boolean"},
                    "project_dir": _PROJECT_DIR_PROP,
                    "timeout": {"type": "integer"},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
        handler=_handle_taste_moments,
        description="List, deal, audit or screenshot the scroll/entrance moments kit.",
        emoji="🎨",
    )

    # ── taste_photos ────────────────────────────────────────────────────
    ctx.register_tool(
        name="taste_photos",
        toolset="taste",
        schema={
            "description": (
                "The vetted photograph library (413 frames, per trade) plus a live Wikimedia Commons "
                "search. action='list' (trades + counts), action='pick' (deal detail frames for a trade's "
                "sections), action='search' (live search for stand-ins, writes .taste-skill/found.json), "
                "action='fetch' (copy frames into the site), action='credits' (the ONE footer credit line). "
                "Real photographs are required — a place page with fewer than 8 frames drops to the short "
                "page; never a drawn or mood picture in their place."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "pick", "search", "fetch", "credits", "product-without-photos"]},
                    "trade": {"type": "string", "description": "cafe, hotel, bike, food, wellness, retail, ..."},
                    "sections": {"type": "string", "description": "pick: comma list in page order (bar,roastery,visit)"},
                    "seed": {"type": "string"},
                    "history": {"type": "string"},
                    "count": {"type": "integer"},
                    "tone": {"type": "string", "description": "light|dark"},
                    "place": {"type": "string", "description": "'Lofoten, Norway' — biases place names"},
                    "setting": {"type": "string"},
                    "pictures": {"type": "integer", "description": "how many pictures the page carries in all (default 12)"},
                    "query": {"type": "string", "description": "search: words, e.g. 'yoga studio interior'"},
                    "ids": {"type": "string", "description": "fetch: frame ids, e.g. 326,m61713103"},
                    "href": {"type": "string", "description": "credits: the credits page filename the footer links to (default credits.html)"},
                    "subject": {"type": "string", "description": "search: the subject word the stand-in must show"},
                    "page": {"type": "string", "description": "credits: the page whose credits to write (default: every .html in the folder)"},
                    "no_recent": {"type": "boolean", "description": "do not consult or write the recent-photos history file"},
                    "detail_only": {"type": "boolean", "description": "accepted and a no-op: detail frames are the default"},
                    "product_without_photos": {"type": "boolean", "description": "a physical product with no photographs: stand-ins of the same kind of thing"},
                    "extra_args": _EXTRA_ARGS_PROP,
                    "out": {"type": "string", "description": "fetch/credits/search: output folder"},
                    "dir": {"type": "string", "description": "fetch: assets/img"},
                    "hero": {"type": "string"},
                    "big": {"type": "string"},
                    "adapted": {"type": "string"},
                    "brief": {"type": "string"},
                    "min": {"type": "integer"},
                    "orientation": {"type": "string"},
                    "draft_lead": {"type": "boolean", "description": "draft path: a hero frame may be dealt"},
                    "no_client_photos": {"type": "boolean"},
                    "own_land": {"type": "boolean"},
                    "shop": {"type": "boolean"},
                    "mono": {"type": "boolean"},
                    "commons_only": {"type": "boolean"},
                    "lqip": {"type": "boolean"},
                    "places": {"type": "boolean"},
                    "write": {"type": "boolean", "description": "credits: write credits.html"},
                    "text": {"type": "boolean"},
                    "json": {"type": "boolean"},
                    "project_dir": _PROJECT_DIR_PROP,
                    "timeout": {"type": "integer"},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
        handler=_handle_taste_photos,
        description="Deal, search (Wikimedia), fetch or credit real photographs.",
        emoji="🎨",
    )

    # ── taste_icons ─────────────────────────────────────────────────────
    ctx.register_tool(
        name="taste_icons",
        toolset="taste",
        schema={
            "description": (
                "The one resolver for REAL icons as local SVG files (Gil Barbara logos CC0, Simple Icons "
                "CC0, vscode-icons MIT, Lucide ISC) — never a drawn icon. action='find' (which sets match), "
                "action='apps' (curated app/file-type names), action='list' (a set, filtered by tag), "
                "action='fetch' (write icons into the site + icons-credits.json), action='scan' (fetch every "
                "icon a page names), action='check' (do all entries resolve)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["find", "apps", "list", "fetch", "scan", "check", "measure"]},
                    "query": {"type": "string", "description": "find: words, e.g. 'google docs'"},
                    "names": {"type": "string", "description": "fetch: comma list (google-docs, slack, file:pdf2, ui:arrow-right)"},
                    "pages": {"type": "string", "description": "scan: comma list of html files"},
                    "set": {"type": "string", "description": "logos|si|file|ui"},
                    "base": {"type": "string", "description": "the src path written into the markup (default assets/icons)"},
                    "limit": {"type": "integer", "description": "fetch: stop after this many icons"},
                    "size": {"type": "integer", "description": "the icon size in px (24 32 40 48 56 72; with --tile, the tile size)"},
                    "tags": {"type": "boolean", "description": "action=list: print the tag histogram (tag (count) pairs) instead of the entries"},
                    "profile": {"type": "string", "description": "measure: the Chrome profile dir"},
                    "mask": {"type": "boolean", "description": "print the old <span class=\"ic-mask\"> form instead of the SVG"},
                    "mono": {"type": "boolean", "description": "print a multi-colour mark in the text colour"},
                    "nocrop": {"type": "boolean", "description": "do not trim the mark's padding"},
                    "tile": {"type": "boolean", "description": "wrap every icon in an .ic-tile, reading --size as the tile size"},
                    "extra_args": _EXTRA_ARGS_PROP,
                    "tag": {"type": "string", "description": "apps/list: tag filter, e.g. storage"},
                    "out": {"type": "string", "description": "fetch/scan: output folder, e.g. assets/icons"},
                    "all": {"type": "boolean", "description": "fetch: every curated icon"},
                    "mark": {"type": "boolean", "description": "action=check: also write wide/tone back into index.json"},
                    "project_dir": _PROJECT_DIR_PROP,
                    "timeout": {"type": "integer"},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
        handler=_handle_taste_icons,
        description="Find, list or fetch real brand/file-type/UI icons as local SVGs.",
        emoji="🎨",
    )

    # ── taste_shoot ─────────────────────────────────────────────────────
    ctx.register_tool(
        name="taste_shoot",
        toolset="taste",
        schema={
            "description": (
                "Full-page screenshot plus one tile per section (desktop and phone), so the page can be "
                "LOOKED at rather than inferred from the DOM. Serves the page over local http (module "
                "scripts and effects need it), scrolls it screen by screen, and writes shots/page.png and "
                "tiles/desktop-sec-NN-a.jpg + sections.json. Judge the tiles after every section."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "page file or folder holding index.html"},
                    "out": {"type": "string", "description": "output png path (default shots/page.png)"},
                    "w": {"type": "integer", "description": "viewport width (default 1440)"},
                    "h": {"type": "integer", "description": "viewport height (default 900)"},
                    "wait": {"type": "integer"},
                    "reduced": {"type": "boolean"},
                    "dark": {"type": "boolean"},
                    "root": {"type": "string"},
                    "port": {"type": "integer"},
                    "tiles": {"type": "string", "description": "tiles folder (default beside --out)"},
                    "no_tiles": {"type": "boolean"},
                    "profile": {"type": "string"},
                    "extra_args": _EXTRA_ARGS_PROP,
                    "project_dir": _PROJECT_DIR_PROP,
                    "timeout": {"type": "integer"},
                },
                "required": ["url"],
                "additionalProperties": False,
            },
        },
        handler=_handle_taste_shoot,
        description="Full-page screenshot + one tile per section (desktop and phone).",
        emoji="🎨",
    )

    # ── /taste slash command ────────────────────────────────────────────
    try:
        ctx.register_command(
            name="taste",
            handler=_cmd_taste,
            description="Taste design toolset: /taste [status|guide [reference]|probe]",
            args_hint="[status|guide [reference]|probe]",
        )
    except TypeError:  # older cores do not accept args_hint
        ctx.register_command(
            name="taste",
            handler=_cmd_taste,
            description="Taste design toolset: /taste [status|guide [reference]|probe]",
        )

    logger.info(
        "hermes-taste: registered 12 tools (toolset taste) — node=%s chrome=%s skill=%s",
        (_node_info().get("version") or "missing"),
        (_chrome_info().get("mode") or "missing"),
        str(SKILL_DIR),
    )
    return {"name": "hermes-taste", "version": "1.0.0", "node_ready": bool(ready)}
