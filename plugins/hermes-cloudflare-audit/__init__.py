"""
hermes-cloudflare-audit — deterministic tools for Cloudflare's security-audit skill.

WHY THIS EXISTS
---------------
The vendored skill (``skills/security-audit/``) is a *method*: a reviewer
contract, attack-class documents and 12 zero-dependency Node CLIs. An agent can
follow it with nothing but ``bash``, and that is how upstream intends it. Used
that way from an agent session, three things reliably go wrong:

* **Shell glue drift.** Every step has 6-10 flags (``--scope``, ``--baseline``,
  ``--stale-only``, ``--results`` twice, ``--show-low``…). Reconstructed from a
  doc each time, one flag gets dropped and the run silently degrades — a
  ``--results`` pointing at the wrong directory produces an empty report, not
  an error.
* **Wrong Node.** Hermes sessions do not always inherit a PATH with Node ≥ 18,
  and the failure mode is a half-written artifact rather than a clear refusal.
* **Writes into the audited repository.** The skill's own rule is that output
  goes outside the target (or into a git-ignored directory inside it). A
  hand-typed ``--out`` breaks that quietly.

This plugin removes all three: one tool per step, with Node resolution, argument
construction, workspace allocation, artifact inspection, timeouts that kill the
whole process group, and explicit approvals for the only two things that leave
the machine (network calls to OSV/registries, and spawning reviewer agents).

WHAT IT DOES NOT DO
-------------------
It does not review code. It runs the skill's own deterministic scripts and
returns what they produced. The reasoning stays with the agent, which reads the
packets and the skill's documents. ``security_audit_status`` is the entry point:
it says whether the stack is ready and which workflow to run.

LAYOUT
------
    ~/.hermes/security-audit/<repo-slug>/
        run-1/
            hermes-run.json     this plugin's record (paths, timestamps)
            plan/               plan.json + packets/ (plan_units)
            results/            reviewer outputs, one per unit (your agents write here)
            report/             findings.json, baseline.json, report.md (merge_units)
            checks/             second-check prompts (merge_units --check-packets)
            verdicts/           second-check verdicts (your agents write here)
            cross/              cross-unit.json, cross-unit.md, items.json
            deps/               deps.json, deps.md
            diff/               packet.md, packet.meta.json, gate outputs
            FINAL-REPORT.md     final.json

The target repository is never written to. ``out`` may point inside it only when
git ignores that path — the skill's rule, enforced here.

SAFETY
------
* Every subprocess runs in its own process group; a timeout kills the group so
  no ``node``/agent subtree is orphaned.
* Output is capped at 256 KB per stream (full output stays on disk / in files).
* ``scan_deps`` without ``approve_network`` refuses to send package names to
  OSV or a registry. ``delegate`` without ``approve`` refuses to spawn agents.
* Nothing here installs packages, executes target code, or touches a target
  repository's git state.

DEPENDENCIES: stdlib only, plus Node ≥ 18 on the host (resolved, not assumed).
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from functools import lru_cache, wraps
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

# Hermes loads plugins in isolation; _shared is a sibling package of this one.
_shared_dir = str(Path(__file__).resolve().parent.parent)
if _shared_dir not in sys.path:
    sys.path.insert(0, _shared_dir)

try:  # process-group helpers (timeout must not orphan a node/agent subtree)
    from _shared.procs import kill_tree, popen_supervised
except Exception:  # pragma: no cover — _shared ships with the pack
    popen_supervised = None  # type: ignore[assignment]
    kill_tree = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

__all__ = ["register"]


# ── Configuration ─────────────────────────────────────────────────────────
HOME = Path.home()
HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(HOME / ".hermes")))


def _env(*keys: str, default: str = "") -> str:
    for key in keys:
        value = os.environ.get(key, "").strip()
        if value:
            return value
    return default


WORKSPACE_ROOT = Path(
    _env("HERMES_SECURITY_AUDIT_WORKSPACE", default=str(HERMES_HOME / "security-audit"))
).expanduser()

MIN_NODE = (18, 0, 0)
CAPTURE_BYTES = 256 * 1024          # per stream; bigger output lives in files
MAX_TIMEOUT = 3600
DEFAULT_TIMEOUT = 300

# Exit codes the skill documents; kept here so a tool can explain them instead
# of dumping a number (an exit 1 from gate.cjs is a blocking finding, not a
# crash, and confusing the two is how CI gets wired backwards).
EXIT_SYMLINKS = 11          # advise.cjs / plan-units.cjs: tracked symlink, no decision
EXIT_NOTHING_TO_REVIEW = 10  # plan-units.cjs: the scope produced no unit
GATE_EXIT_MEANING = {
    0: "pass — no blocking finding",
    1: "blocked — at least one blocking finding",
    2: "error — reviewer output missing or malformed",
    4: "partial — the packet did not hold every changed line (see --allow-partial)",
}


class SecurityAuditError(Exception):
    """A failure with a stable code, a message, and an action the caller can take."""

    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint

    def as_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"ok": False, "error": self.code, "message": self.message}
        if self.hint:
            payload["hint"] = self.hint
        return payload


def _safe(handler: Callable[..., Dict[str, Any]]) -> Callable[..., Dict[str, Any]]:
    """Turn exceptions into a structured payload; a tool never raises into Hermes."""

    @wraps(handler)
    def wrapper(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        started = time.time()
        try:
            result = handler(*args, **kwargs)
        except SecurityAuditError as exc:
            payload = exc.as_dict()
            payload["duration_ms"] = int((time.time() - started) * 1000)
            return payload
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("security-audit tool failed", exc_info=True)
            return {
                "ok": False,
                "error": "internal_error",
                "message": f"{type(exc).__name__}: {exc}",
                "hint": "Re-run with security_audit_status to check the Node and skill installation.",
                "duration_ms": int((time.time() - started) * 1000),
            }
        if isinstance(result, dict):
            result.setdefault("ok", True)
            result.setdefault("duration_ms", int((time.time() - started) * 1000))
        return result

    return wrapper


# ── Node resolution ───────────────────────────────────────────────────────
def _node_candidates() -> Iterable[Path]:
    explicit = _env("HERMES_SECURITY_AUDIT_NODE")
    if explicit:
        yield Path(explicit).expanduser()

    # Hermes keeps its own Node builds under ~/.hermes/tools/node-<version>/.
    # Newest first: a version-sorted key, not a name sort ("node-26.7" > "node-26.12"
    # lexicographically, which would silently pick the older one).
    tools = HERMES_HOME / "tools"
    if tools.is_dir():
        found: List[tuple] = []
        for entry in tools.glob("node-*"):
            match = re.match(r"node-(\d+)\.(\d+)\.(\d+)", entry.name)
            binary = entry / "bin" / "node"
            if match and binary.is_file():
                found.append((tuple(int(part) for part in match.groups()), binary))
        for _version, binary in sorted(found, reverse=True):
            yield binary

    which = shutil.which("node")
    if which:
        yield Path(which)


@lru_cache(maxsize=1)
def _node() -> tuple:
    """``(path, version_tuple, version_text)`` for a Node that satisfies the skill."""
    tried: List[str] = []
    for candidate in _node_candidates():
        if not candidate.is_file():
            tried.append(f"{candidate} (missing)")
            continue
        try:
            probe = subprocess.run(
                [str(candidate), "--version"],
                capture_output=True, text=True, timeout=20,
            )
        except Exception as exc:
            tried.append(f"{candidate} ({exc})")
            continue
        text = (probe.stdout or "").strip().lstrip("v")
        match = re.match(r"(\d+)\.(\d+)\.(\d+)", text)
        if not match:
            tried.append(f"{candidate} (unreadable version)")
            continue
        version = tuple(int(part) for part in match.groups())
        if version >= MIN_NODE:
            return str(candidate), version, text
        tried.append(f"{candidate} (v{text} < 18)")
    raise SecurityAuditError(
        "node_missing",
        "No Node.js 18+ found for the security-audit scripts.",
        "Install Node 18+ or point HERMES_SECURITY_AUDIT_NODE at the binary; "
        "Hermes' bundled builds live in ~/.hermes/tools/node-*/bin/node. Tried: "
        + (", ".join(tried) if tried else "no candidates"),
    )


# ── Skill resolution ──────────────────────────────────────────────────────
def _repo_root_candidates() -> List[Path]:
    """Where the pack's repository may live (env override, installer default, a manual clone, plugin layout).

    The installer puts the clone at ``<HERMES_HOME>/hermes-ultimate-coding``, but a
    hand clone (this machine, for one) sits at ``~/hermes-ultimate-coding`` — and the
    installed plugin cannot see its own repo through ``__file__`` because it runs
    from ``~/.hermes/plugins``. Missing that root silently downgrades ``selftest``
    to the installed copy, where two upstream suites cannot pass.
    """
    roots: List[Path] = []
    explicit = _env("HERMES_SECURITY_AUDIT_REPO")
    if explicit:
        roots.append(Path(explicit).expanduser())
    roots.append(HERMES_HOME / "hermes-ultimate-coding")
    roots.append(HOME / "hermes-ultimate-coding")
    # <repo>/plugins/hermes-cloudflare-audit/__init__.py → two levels up.
    roots.append(Path(__file__).resolve().parents[2])
    return roots


@lru_cache(maxsize=1)
def _skill_dir() -> str:
    """Absolute path of the vendored skill, preferring the installed copy.

    The installed copy (``~/.hermes/skills/security-audit``) is what Hermes
    loads, so the tools and the agent must read the same files; the repo clone is
    the fallback for a machine that has the pack but has not installed skills yet.
    """
    candidates: List[Path] = []
    explicit = _env("HERMES_SECURITY_AUDIT_SKILL_DIR")
    if explicit:
        candidates.append(Path(explicit).expanduser())
    candidates.append(HERMES_HOME / "skills" / "security-audit")
    for root in _repo_root_candidates():
        candidates.append(root / "skills" / "security-audit")

    for candidate in candidates:
        if (candidate / "SKILL.md").is_file() and (candidate / "advise.cjs").is_file():
            return str(candidate.resolve())
    raise SecurityAuditError(
        "skill_missing",
        "The security-audit skill is not installed.",
        "Run the pack installer (install-ultimate.sh) or tools/survive.sh, which copies "
        "skills/security-audit into ~/.hermes/skills/; or set HERMES_SECURITY_AUDIT_SKILL_DIR. "
        "Looked in: " + ", ".join(str(c) for c in candidates),
    )


def _skill_script(*parts: str) -> str:
    path = Path(_skill_dir()).joinpath(*parts)
    if not path.is_file():
        raise SecurityAuditError(
            "script_missing",
            f"Skill script not found: {path.relative_to(_skill_dir())}",
            "The vendored tree is incomplete or a newer upstream layout renamed it. "
            "Re-run tools/verify-security-audit-vendor.sh and the sync procedure in "
            "docs/vendor/security-audit-UPSTREAM.md.",
        )
    return str(path)


# ── Subprocess runner ─────────────────────────────────────────────────────
def _trim(text: Optional[str]) -> tuple:
    """``(text, truncated_bytes)`` — keeps a tool result inside the context budget."""
    if not text:
        return "", 0
    if len(text) <= CAPTURE_BYTES:
        return text, 0
    return text[:CAPTURE_BYTES], len(text) - CAPTURE_BYTES


def _mkdir_private(path: Path) -> Path:
    """Create a directory only its owner can enter.

    Audit artifacts quote the source they analyse and can carry secrets (a finding
    is, after all, a description of a vulnerability). `mkdir` is masked by the
    process umask — usually 022 — which is why these directories were coming out
    755/775 and readable by any other account on the machine. 0700 on the run
    directory is enough: without traversal permission nothing inside it can be read,
    whatever mode the individual files have.
    """
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:  # pragma: no cover - a filesystem without modes
        pass
    return path


@contextmanager
def _run_lock(run_dir: Optional[Path]):
    """Serialise the mutating steps of ONE run.

    Upstream writes its artifacts non-atomically (`findings.json`, `baseline.json`,
    the packets). Two steps running at once for the same run — a merge while another
    session merges, or a `cross_unit` while a `final_report` reads — can interleave
    those writes and leave a half-written baseline, which the diff gate then reads as
    "no known findings" and re-reports everything on the next merge request.

    An advisory lock costs one lock file and removes the class. Windows has no
    `fcntl`, so there the lock degrades to a no-op rather than failing an audit.
    """
    if run_dir is None:
        yield
        return
    try:
        import fcntl
    except ImportError:  # pragma: no cover - Windows
        yield
        return
    handle = None
    try:
        _mkdir_private(run_dir)
        handle = open(run_dir / ".hermes-run.lock", "a+")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except OSError:  # pragma: no cover - unwritable workspace
        if handle is not None:
            handle.close()
        yield
        return
    try:
        yield
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def _run_script(
    script_parts: Sequence[str],
    args: Sequence[str],
    *,
    timeout: int = DEFAULT_TIMEOUT,
    cwd: Optional[str] = None,
    lock_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run one skill CLI; return exit code, captured output, timing and the argv.

    A timeout kills the whole process group: several of these scripts spawn node
    children (``node --test`` runs a runner per file, agents spawn agents), and a
    plain ``kill()`` would leave those running.
    """
    node, _version, _text = _node()
    script = _skill_script(*script_parts)
    argv = [node, script, *[str(a) for a in args if a is not None]]
    timeout = max(1, min(int(timeout or DEFAULT_TIMEOUT), MAX_TIMEOUT))

    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    env.pop("FORCE_COLOR", None)

    started = time.time()
    timed_out = False
    with _run_lock(lock_dir):
        if popen_supervised is not None:
            proc = popen_supervised(argv, cwd=cwd, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, env=env, text=True)
        else:  # pragma: no cover - only if _shared is absent
            proc = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, env=env, text=True)

        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            if kill_tree is not None:
                kill_tree(proc)
            else:  # pragma: no cover
                proc.kill()
            try:
                out, err = proc.communicate(timeout=10)
            except Exception:
                out, err = "", ""
    duration_ms = int((time.time() - started) * 1000)

    stdout, cut_out = _trim(out)
    stderr, cut_err = _trim(err)
    payload: Dict[str, Any] = {
        "ok": (proc.returncode == 0) and not timed_out,
        "exit_code": proc.returncode,
        "timed_out": timed_out,
        "duration_ms": duration_ms,
        "command": " ".join(argv),
        "stdout": stdout,
        "stderr": stderr,
    }
    if cut_out or cut_err:
        payload["truncated_bytes"] = {"stdout": cut_out, "stderr": cut_err}
        payload["hint"] = ("Output was truncated in this result; the artifacts on disk "
                           "hold the full text.")
    if timed_out:
        payload["hint"] = (f"The step exceeded {timeout}s and its process group was killed. "
                           "Raise timeout_s, or narrow scope/the unit count.")
    return payload


# ── Path helpers ──────────────────────────────────────────────────────────
def _as_dir(value: Optional[str], what: str) -> Optional[str]:
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_dir():
        raise SecurityAuditError(f"{what}_not_a_directory", f"{what} is not a directory: {path}",
                                 "Pass an existing directory path.")
    return str(path.resolve())


def _as_file(value: Optional[str], what: str) -> Optional[str]:
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_file():
        raise SecurityAuditError(f"{what}_not_a_file", f"{what} is not a file: {path}",
                                 "Pass an existing file path.")
    return str(path.resolve())


def _repo(value: Optional[str]) -> str:
    """Target repository: explicit path, else the resolved project root, else cwd."""
    if value:
        resolved = _as_dir(value, "repo")
        if resolved is None:  # _as_dir only returns None for an empty value
            raise SecurityAuditError("repo_missing", "repo is empty.")
        return resolved
    try:
        from _shared.project import resolve_project  # one resolver for the pack
        return resolve_project(None, env_keys=("HERMES_SECURITY_AUDIT_REPO",))
    except Exception:
        return str(Path.cwd().resolve())


def _git(repo: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=60)


def _is_git_repo(repo: str) -> bool:
    try:
        return _git(repo, "rev-parse", "--git-dir").returncode == 0
    except Exception:
        return False


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def _guard_out_dir(out: Path, repo: Optional[str]) -> None:
    """The skill's write rule: output outside the target, or into an ignored path.

    Writing audit artifacts into a reviewed repository is how findings end up in
    the next diff, get committed by accident, and re-reported by the next audit.
    """
    if not repo:
        return
    repo_path = Path(repo)
    if not _inside(out, repo_path):
        return
    if not _is_git_repo(repo):
        raise SecurityAuditError(
            "out_inside_target",
            f"Refusing to write inside the reviewed repository: {out}",
            "The target is not a git repository, so an ignored path cannot be proven. "
            "Write outside it (omit `out` to use the workspace).",
        )
    ignored = _git(repo, "check-ignore", "-q", str(out))
    if ignored.returncode != 0:
        raise SecurityAuditError(
            "out_inside_target",
            f"Refusing to write inside the reviewed repository: {out}",
            "The skill allows an output directory inside the target only when version "
            "control ignores it. Add it to .gitignore, or omit `out` to use the "
            "workspace (~/.hermes/security-audit/...).",
        )


# ── Workspace ─────────────────────────────────────────────────────────────
def _repo_slug(repo: str) -> str:
    import hashlib
    resolved = str(Path(repo).resolve())
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(resolved).name) or "repo"
    return f"{name}-{hashlib.sha1(resolved.encode()).hexdigest()[:8]}"


def _runs_under(repo: str) -> List[Path]:
    base = WORKSPACE_ROOT / _repo_slug(repo)
    if not base.is_dir():
        return []
    return sorted((p for p in base.iterdir() if p.is_dir() and re.fullmatch(r"run-\d+", p.name)),
                  key=lambda p: int(p.name.split("-")[1]))


def _allocate_run(base: Path, start: int) -> Path:
    """Atomically create the next free ``run-N``.

    ``mkdir`` without ``exist_ok`` is the lock: two concurrent audits (or two
    sessions) that both computed "run-4" cannot end up sharing one directory, which
    would interleave two runs' packets, findings and baseline.
    """
    _mkdir_private(base)
    number = max(1, start)
    for _ in range(500):
        candidate = base / f"run-{number}"
        try:
            candidate.mkdir(exist_ok=False)
        except FileExistsError:
            number += 1
            continue
        try:
            os.chmod(candidate, 0o700)
        except OSError:  # pragma: no cover
            pass
        return candidate
    raise SecurityAuditError(
        "run_alloc_failed",
        f"Could not allocate a run directory under {base} (500 numbers are taken).",
        "Prune old runs, or pass run=<number> explicitly.",
    )


def _resolve_run(repo: str, run: Any, *, create: bool = False) -> Path:
    """``run`` may be an int, "latest", "new", or empty.

    * empty / "latest" → the newest existing run (create one when *create*).
    * "new"            → allocate the next run-N.
    * N                → that run, created on demand when *create*.
    """
    base = WORKSPACE_ROOT / _repo_slug(repo)
    existing = _runs_under(repo)
    text = "" if run is None else str(run).strip().lower()

    if text in ("", "latest"):
        if existing:
            return existing[-1]
        if not create:
            raise SecurityAuditError(
                "no_run",
                f"No audit run exists yet for {repo}.",
                "Start one with security_audit_plan_units (it allocates run-1), "
                "or pass run=\"new\".",
            )
        return _allocate_run(base, 1)
    if text == "new":
        if not create:
            raise SecurityAuditError(
                "bad_run",
                "run=\"new\" only makes sense for a step that starts a run (plan_units, "
                "diff_packet, scan_deps).",
                "Omit run to use the newest run, or pass its number.",
            )
        number = (int(existing[-1].name.split("-")[1]) + 1) if existing else 1
        return _allocate_run(base, number)
    if not re.fullmatch(r"run-\d+|\d+", text):
        raise SecurityAuditError("bad_run", f"run must be an integer, 'latest' or 'new' (got {run!r}).")
    number = int(text.split("-")[-1])
    target = base / f"run-{number}"
    if target.is_dir():
        return target
    if not create:
        raise SecurityAuditError(
            "no_run", f"run-{number} does not exist for {repo}.",
            f"Existing runs: {[p.name for p in existing] or 'none'}.",
        )
    _mkdir_private(base)
    try:
        target.mkdir(exist_ok=False)
        try:
            os.chmod(target, 0o700)
        except OSError:  # pragma: no cover
            pass
    except FileExistsError:  # another caller won the race for the same number
        pass
    return target


def _run_record(run_dir: Path, repo: str, **updates: Any) -> Dict[str, Any]:
    """Read/merge this plugin's own record file (never an upstream artifact name).

    Written atomically (temp + rename): a reader — `security_audit_runs`, the next
    step — must never see a half-written record, and two steps updating different
    keys must not lose one another's write.
    """
    path = run_dir / "hermes-run.json"
    record: Dict[str, Any] = {}
    if path.is_file():
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            record = {}
    record.setdefault("version", 1)
    record.setdefault("repo", str(Path(repo).resolve()))
    record.setdefault("created_at", time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    if updates:
        record.setdefault("steps", {})
        for key, value in updates.items():
            record["steps"][key] = {**(record["steps"].get(key) or {}), **value,
                                    "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        try:
            temp = path.with_name(path.name + ".tmp")
            temp.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
            os.replace(temp, path)
        except OSError:  # a read-only workspace must not fail the audit step
            logger.debug("could not write %s", path)
    return record


def _out_dir(explicit: Optional[str], run_dir: Path, default_name: str,
             repo: Optional[str]) -> Path:
    """Resolve an output directory: explicit (guarded) or the run's default slot."""
    if explicit:
        out = Path(explicit).expanduser()
        _guard_out_dir(out, repo)
        out.mkdir(parents=True, exist_ok=True)
        return out
    out = run_dir / default_name
    out.mkdir(parents=True, exist_ok=True)
    return out


def _json_file(path: Path) -> Optional[Any]:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _artifacts(paths: Dict[str, Path]) -> Dict[str, Dict[str, Any]]:
    """Report each expected artifact as present/absent with its size."""
    result: Dict[str, Dict[str, Any]] = {}
    for name, path in paths.items():
        if path.is_file():
            result[name] = {"path": str(path), "bytes": path.stat().st_size}
        elif path.is_dir():
            entries = sorted(p.name for p in path.iterdir())
            result[name] = {"path": str(path), "entries": len(entries), "files": entries[:30]}
        else:
            result[name] = {"path": str(path), "missing": True}
    return result


# ── Argument helpers ──────────────────────────────────────────────────────
def _flag(args: List[str], flag: str, value: Any) -> None:
    """Append ``flag value`` unless the value is empty/None/False."""
    if value is None or value is False or value == "":
        return
    if value is True:
        args.append(flag)
        return
    args.extend([flag, str(value)])


def _flags(args: List[str], flag: str, values: Optional[Sequence[str]]) -> None:
    for value in values or []:
        if value:
            args.extend([flag, str(value)])


def _symlink_flags(args: List[str], decision: Optional[str]) -> None:
    """The skill's one-answer-covers-the-audit symlink decision."""
    if not decision:
        return
    choice = str(decision).lower()
    if choice in ("accept", "follow", "--accept-symlinks"):
        args.append("--accept-symlinks")
    elif choice in ("skip", "ignore", "--skip-symlinks"):
        args.append("--skip-symlinks")
    elif choice not in ("ask", "none", "unset"):
        raise SecurityAuditError(
            "bad_symlinks",
            f"symlinks must be 'accept', 'skip' or None (got {decision!r}).",
            "The skill asks the operator once per audit: follow the repository's "
            "tracked symlinks, or continue without reading them.",
        )


def _symlink_decision_needed(result: Dict[str, Any]) -> bool:
    return result.get("exit_code") == EXIT_SYMLINKS


# ── Summarisers ──────────────────────────────────────────────────────────
def _leading_number(value: Any) -> float:
    """Leading number in a value, or 0.

    ``advise.cjs`` reports most steps with integer ``agents``/``hours``, but the
    chain step says "1 agent when the second checks found 2 or more primitives,
    else none". Summing must not crash on prose, and must not invent a count
    either — the raw value stays in the payload for the operator to read.
    """
    if isinstance(value, bool) or value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    match = re.match(r"\s*(\d+(?:\.\d+)?)", str(value))
    return float(match.group(1)) if match else 0.0


def _summarise_plan(plan: Any) -> Dict[str, Any]:
    if not isinstance(plan, dict):
        return {}
    units = plan.get("units") or []
    if isinstance(units, dict):
        units = list(units.values())
    ids = [u.get("id") for u in units if isinstance(u, dict)]
    packet_paths = [u.get("packet") for u in units if isinstance(u, dict) and u.get("packet")]
    return {
        "units_count": len(units),
        "unit_ids": ids[:60],
        "packets_count": len(packet_paths),
        "packet_examples": packet_paths[:3],
        "scope": plan.get("scope"),
        "scope_source": plan.get("scope_source"),
        "file_source": plan.get("file_source"),
        "threat_model": plan.get("threat_model"),
        "baseline": plan.get("baseline"),
        "skipped": plan.get("skipped"),
        "checkout": plan.get("checkout"),
        "symlinks": plan.get("symlinks"),
        "commit": plan.get("commit"),
        "skill_version": plan.get("skill_version"),
    }


def _summarise_findings(document: Any) -> Dict[str, Any]:
    if not isinstance(document, dict):
        return {}
    findings = document.get("findings")
    summary: Dict[str, Any] = {"keys": sorted(document.keys())}
    if isinstance(document.get("summary"), dict):
        summary["summary"] = document["summary"]
    if isinstance(findings, list):
        summary["findings"] = len(findings)
        by_severity: Dict[str, int] = {}
        by_verdict: Dict[str, int] = {}
        for item in findings:
            if not isinstance(item, dict):
                continue
            severity = str(item.get("severity") or "unknown")
            by_severity[severity] = by_severity.get(severity, 0) + 1
            verdict = str(item.get("verdict") or item.get("second_check") or "unchecked")
            by_verdict[verdict] = by_verdict.get(verdict, 0) + 1
        summary["by_severity"] = by_severity
        summary["by_verdict"] = by_verdict
        titles = [str(f.get("title") or f.get("summary") or "")[:120]
                  for f in findings if isinstance(f, dict)]
        summary["first_titles"] = [t for t in titles if t][:8]
    for key in ("health", "units", "not_seen_again", "leads", "open", "notes", "commit", "scope"):
        if key in document:
            summary[key] = document[key]
    return summary


def _summarise_deps(document: Any) -> Dict[str, Any]:
    """Counts for bulk collections, but never a bare number where the answer matters.

    This used to turn *every* collection into a length, so the tool whose purpose is
    dependency advisories answered `{"advisories": 5}` and nothing else — an agent
    asking "which vulnerabilities?" had to open the artifact by hand. Advisories and
    outdated packages now carry a bounded sample as well, and the count is named so
    it cannot be mistaken for the list.
    """
    if not isinstance(document, dict):
        return {}
    out: Dict[str, Any] = {"keys": sorted(document.keys())}
    for key in ("ecosystems", "packages", "sources", "unreadable"):
        value = document.get(key)
        if isinstance(value, (list, dict)):
            out[key] = len(value)
        elif value is not None:
            out[key] = value
    for key in ("advisories", "outdated"):
        value = document.get(key)
        if isinstance(value, list):
            out[f"{key}_count"] = len(value)
            out[key] = value[:12]
        elif isinstance(value, dict):
            out[f"{key}_count"] = len(value)
            out[key] = list(value.items())[:12]
        elif value is not None:
            out[f"{key}_count"] = value
    return out


# ── Vendored-tree facts ───────────────────────────────────────────────────
@lru_cache(maxsize=1)
def _vendor_pin() -> Optional[Dict[str, Any]]:
    """Pinned upstream commit, wherever the manifest and the skill happen to live.

    Two layouts are real: the repo (``<repo>/skills/security-audit`` with
    ``<repo>/docs/vendor/…`` beside it), and the installed copy in
    ``~/.hermes/skills/security-audit`` whose manifest stayed in the repo. Only
    looking beside the skill lost the pin the moment the skill was installed.
    """
    skill = Path(_skill_dir())
    manifests: List[Path] = [skill.parent.parent / "docs" / "vendor" / "security-audit.sha256"]
    for root in _repo_root_candidates():
        manifests.append(root / "docs" / "vendor" / "security-audit.sha256")
    for manifest in manifests:
        if not manifest.is_file():
            continue
        try:
            for line in manifest.read_text(encoding="utf-8").splitlines()[:6]:
                match = re.search(r"@\s*([0-9a-f]{40})", line)
                if match:
                    return {"manifest": str(manifest), "commit": match.group(1)}
        except OSError:
            continue
        return {"manifest": str(manifest), "commit": None}
    return None


@lru_cache(maxsize=1)
def _guard_verdict() -> Dict[str, Any]:
    """What Hermes' own skill guard says about the vendored tree (informational).

    The scan flags a security skill's own prose (attack classes, cloudflared
    config docs, CI examples with curl + job token) as dangerous. It does not
    block loading — the loader's quarantine gate covers project-tier skills only
    — but an operator should see the number rather than discover it later, and
    should know that `hermes skills install` would refuse this tree.

    This is the plugin's ONE touch of a Hermes internal (``tools.skills_guard``),
    kept lazy and fail-soft: if a release moves or renames it, the probe reports
    ``available: False`` and every tool keeps working. Hermes' public
    ``hermes skills audit`` only covers hub-installed skills, so there is no
    public surface that answers this question for a local skill.
    """
    try:
        sys.path.insert(0, str(HERMES_HOME / "hermes-agent"))
        from tools.skills_guard import scan_skill  # type: ignore
    except Exception:
        return {"available": False,
                "reason": "tools.skills_guard is not importable in this Hermes build"}
    try:
        result = scan_skill(Path(_skill_dir()), source="cloudflare/security-audit-skill")
    except Exception as exc:  # pragma: no cover
        return {"available": False, "reason": f"scan failed: {exc}"}
    rules: Dict[str, int] = {}
    for finding in getattr(result, "findings", []):
        rule = finding.__dict__.get("pattern_id") or "unknown"
        rules[rule] = rules.get(rule, 0) + 1
    return {
        "available": True,
        "source": "tools.skills_guard (Hermes internal, fail-soft, lazy)",
        "verdict": getattr(result, "verdict", None),
        "findings": len(getattr(result, "findings", [])),
        "rules": rules,
        "blocks_loading": False,
        "note": ("expected for a security skill: its prose names attacks. Loading from "
                 "~/.hermes/skills is not gated (the quarantine gate is project-tier only); "
                 "`hermes skills install` would refuse it."),
    }


@lru_cache(maxsize=4)
def _threat_model_paths(repo: str) -> Tuple[str, ...]:
    """The skill's authoritative list, asked from the skill itself (no drift).

    Cached per skill directory: this spawns Node, and `status` was paying ~1.5 s for
    a list that cannot change between two calls in one process.
    """
    node, _v, _t = _node()
    code = (
        "const p=require(process.argv[1]);"
        "process.stdout.write(JSON.stringify(p.THREAT_MODEL_PATHS||[]));"
    )
    try:
        probe = subprocess.run(
            [node, "-e", code, _skill_script("unit-review", "plan-units.cjs")],
            capture_output=True, text=True, timeout=60,
        )
        if probe.returncode == 0 and probe.stdout.strip().startswith("["):
            return tuple(json.loads(probe.stdout))
    except Exception:
        logger.debug("could not read THREAT_MODEL_PATHS from plan-units.cjs", exc_info=True)
    return ()


# ── Tools ─────────────────────────────────────────────────────────────────
@_safe
def _h_status(repo: Optional[str] = None) -> Dict[str, Any]:
    node_path, _version, node_text = _node()
    skill = Path(_skill_dir())
    files = [p for p in skill.rglob("*") if p.is_file()]

    payload: Dict[str, Any] = {
        "node": {"path": node_path, "version": node_text, "ok": True},
        "skill": {
            "dir": str(skill),
            "files": len(files),
            "skill_md_bytes": (skill / "SKILL.md").stat().st_size,
            "installed_copy": _inside(skill, HERMES_HOME / "skills"),
            "vendor": _vendor_pin(),
        },
        "workspace": {"root": str(WORKSPACE_ROOT)},
        "guard": _guard_verdict(),
        "workflows": {
            "diff_review": "one change, one agent, minutes — needs `gate`",
            "unit_review": "default full audit: one reviewer per unit + merge + passes",
            "six_phase": "reproduced findings, coverage ledger; needs a sandbox",
        },
    }

    # SKILL.md tells the operator to read `containers/README.md` "in the repository
    # of this skill". For the installed copy there is no such sibling (the skills
    # directory holds skills only), so name the kit's real path instead of leaving a
    # dangling reference.
    for root in _repo_root_candidates():
        kit = root / "containers"
        if (kit / "README.md").is_file():
            payload["skill"]["container_kit"] = str(kit)
            break

    if repo:
        target = _repo(repo)
        paths = []
        for rel in _threat_model_paths(target)[:14]:
            if (Path(target) / rel).is_file():
                paths.append(rel)
        lockfiles = [name for name in (
            "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "go.sum",
            "Cargo.lock", "poetry.lock", "uv.lock", "requirements.txt", "Pipfile.lock",
            "pom.xml", "gradle.lockfile", "Gemfile.lock", "composer.lock", "pubspec.lock",
        ) if (Path(target) / name).is_file()]
        runs = _runs_under(target)
        payload["target"] = {
            "repo": target,
            "git": _is_git_repo(target),
            "threat_model": paths,
            "org_context": (Path(target) / ".security-audit" / "context.md").is_file(),
            "lockfiles": lockfiles,
            "container_signs": [name for name in ("Dockerfile", "docker-compose.yml",
                                                  "compose.yaml", ".devcontainer")
                                if (Path(target) / name).exists()],
            "runs": [p.name for p in runs],
            "latest_run": str(runs[-1]) if runs else None,
        }
        payload["next"] = ("security_audit_advise(repo=...) for the authoritative plan "
                           "(steps, agents, hours, questions)")
    else:
        payload["next"] = "Pass repo= to get the target's posture and the recommended workflow."

    return payload


@_safe
def _h_advise(repo: Optional[str] = None, request: str = "audit",
              scope: Optional[List[str]] = None, exclude: Optional[List[str]] = None,
              as_json: bool = True, symlinks: Optional[str] = None,
              timeout_s: int = DEFAULT_TIMEOUT) -> Dict[str, Any]:
    target = _repo(repo)
    args: List[str] = ["--repo", target]
    _flag(args, "--request", request or "audit")
    _flags(args, "--scope", scope)
    _flags(args, "--exclude", exclude)
    if as_json:
        args.append("--json")
    _symlink_flags(args, symlinks)

    result = _run_script(("advise.cjs",), args, timeout=timeout_s, cwd=target)
    payload: Dict[str, Any] = {"repo": target, "request": request or "audit"}
    if _symlink_decision_needed(result):
        payload.update({
            "ok": False,
            "error": "symlink_decision_required",
            "message": ("The repository has tracked symbolic links. The skill asks the "
                        "operator once per audit: follow them, or continue without reading them."),
            "hint": "Call again with symlinks='accept' or symlinks='skip'.",
            "links": (result.get("stderr") or result.get("stdout") or "").strip(),
        })
        payload["duration_ms"] = result.get("duration_ms")
        return payload

    advice = None
    if as_json and result.get("stdout", "").strip().startswith("{"):
        try:
            advice = json.loads(result["stdout"])
        except Exception:
            advice = None

    payload.update({
        "ok": bool(result.get("ok")),
        "advice": advice,
        "exit_code": result.get("exit_code"),
        "output": result.get("stdout", "").strip() if advice is None else "",
        "stderr": result.get("stderr", "").strip(),
        "duration_ms": result.get("duration_ms"),
        "timed_out": result.get("timed_out"),
    })
    if advice:
        steps = advice.get("steps") or []
        payload["plan"] = {
            "units_count": advice.get("units"),
            "files": advice.get("files"),
            "steps": [{"step": s.get("step"), "agents": s.get("agents"), "hours": s.get("hours")}
                      for s in steps if isinstance(s, dict)],
            "total_agents": int(sum(_leading_number(s.get("agents")) for s in steps if isinstance(s, dict))),
            "total_hours": round(sum(_leading_number(s.get("hours")) for s in steps if isinstance(s, dict)), 2),
            "questions": advice.get("questions"),
            "threat_model": advice.get("threat_model"),
            "symlinks": advice.get("symlinks"),
        }
        payload["hint"] = ("Show this plan to the operator before starting agents; the skill "
                           "requires approval for the agent count, the model and the time.")
    return payload


@_safe
def _h_plan_units(repo: Optional[str] = None, out: Optional[str] = None, run: Any = None,
                  scope: Optional[List[str]] = None, exclude: Optional[List[str]] = None,
                  threat_model: Optional[str] = None, no_threat_model: bool = False,
                  org_context: Optional[str] = None, baseline: Optional[str] = None,
                  stale_only: bool = False, max_files: Optional[int] = None,
                  max_bytes: Optional[int] = None, budget: Optional[int] = None,
                  symlinks: Optional[str] = None, timeout_s: int = DEFAULT_TIMEOUT) -> Dict[str, Any]:
    target = _repo(repo)
    run_dir = _resolve_run(target, run, create=True)
    out_dir = _out_dir(out, run_dir, "plan", target)

    args: List[str] = ["--repo", target, "--out", str(out_dir)]
    _flags(args, "--scope", scope)
    _flags(args, "--exclude", exclude)
    _flag(args, "--threat-model", _as_file(threat_model, "threat_model"))
    if no_threat_model:
        args.append("--no-threat-model")
    _flag(args, "--org-context", _as_file(org_context, "org_context"))
    _flag(args, "--baseline", _as_file(baseline, "baseline"))
    if stale_only:
        args.append("--stale-only")
    _flag(args, "--max-files", max_files)
    _flag(args, "--max-bytes", max_bytes)
    _flag(args, "--budget", budget)
    _symlink_flags(args, symlinks)

    result = _run_script(("unit-review", "plan-units.cjs"), args, timeout=timeout_s, cwd=target,
                lock_dir=run_dir)
    plan = _json_file(out_dir / "plan.json")

    payload: Dict[str, Any] = {
        "repo": target,
        "run": run_dir.name,
        "run_dir": str(run_dir),
        "out": str(out_dir),
        "plan": _summarise_plan(plan),
        "artifacts": _artifacts({
            "plan_json": out_dir / "plan.json",
            "packets": out_dir / "packets",
        }),
        "exit_code": result.get("exit_code"),
        "stdout": result.get("stdout", "").strip(),
        "stderr": result.get("stderr", "").strip(),
        "duration_ms": result.get("duration_ms"),
        "timed_out": result.get("timed_out"),
    }
    if _symlink_decision_needed(result):
        payload.update({
            "ok": False,
            "error": "symlink_decision_required",
            "hint": "Call again with symlinks='accept' or symlinks='skip'.",
        })
        return payload
    if result.get("exit_code") == EXIT_NOTHING_TO_REVIEW:
        payload.update({
            "ok": True,
            "nothing_to_review": True,
            "hint": "The scope produced no unit (empty tree, fully excluded, or all files "
                    "skipped). Widen scope or drop excludes.",
        })
        return payload

    payload["ok"] = bool(result.get("ok"))
    if result.get("ok"):
        # Create the results slot now so the packet hand-off names a path that
        # exists: an agent writing into a missing directory is a silent no-op.
        (run_dir / "results").mkdir(parents=True, exist_ok=True)
        if payload.get("plan", {}).get("units_count"):
            payload["next"] = (
                f"One read-only reviewer per packet in {out_dir / 'packets'}; write each reply "
                f"as <unit-id>.json into {run_dir / 'results'}, then call "
                "security_audit_merge_units."
            )
        _run_record(run_dir, target, plan_units={"out": str(out_dir),
                                                "units_count": payload["plan"].get("units_count")})
    return payload


@_safe
def _h_merge_units(plan: Optional[str] = None, results: Optional[List[str]] = None,
                   out: Optional[str] = None, repo: Optional[str] = None, run: Any = None,
                   baseline: Optional[str] = None, model: Optional[str] = None,
                   effort: Optional[str] = None, sarif: Optional[str] = None,
                   show_low: Optional[str] = None, check_packets: Optional[str] = None,
                   verdicts: Optional[str] = None, check_severity: Optional[str] = None,
                   timeout_s: int = DEFAULT_TIMEOUT) -> Dict[str, Any]:
    target = _repo(repo)
    run_dir = _resolve_run(target, run, create=True)

    plan_path = Path(plan).expanduser() if plan else (run_dir / "plan" / "plan.json")
    if not plan_path.is_file():
        raise SecurityAuditError(
            "no_plan", f"No plan.json at {plan_path}.",
            "Run security_audit_plan_units first, or pass plan=<path to plan.json>.",
        )
    results_dirs = results or [str(run_dir / "results")]
    resolved_results = [_as_dir(r, "results") for r in results_dirs]
    # `delegate` writes its replies to a directory the caller names, and the natural
    # name next to a run is replies/. Merge defaulted to results/, so a run driven by
    # the agent driver had its findings sitting one directory away from where merge
    # looked, and the merge failed with "empty results". Fall back to a populated
    # replies/ when the default results/ holds nothing.
    if not results:
        default_dir = run_dir / "results"
        populated = default_dir.is_dir() and any(default_dir.iterdir())
        replies_dir = run_dir / "replies"
        if not populated and replies_dir.is_dir() and any(replies_dir.iterdir()):
            resolved_results = [str(replies_dir)]
            results_dirs = [str(replies_dir)]
    for directory in resolved_results:
        if directory and not any(Path(directory).iterdir()):
            raise SecurityAuditError(
                "empty_results",
                f"The results directory is empty: {directory}",
                "Write one reviewer reply per unit there (<unit-id>.json/.md/.txt). An empty "
                "results directory still merges, but produces a report with no findings and "
                "marks every unit as not reviewed.",
            )

    out_dir = _out_dir(out, run_dir, "report", target)
    args: List[str] = ["--plan", str(plan_path), "--out", str(out_dir)]
    for directory in resolved_results:
        args.extend(["--results", str(directory)])
    _flag(args, "--repo", target)
    _flag(args, "--baseline", _as_file(baseline, "baseline"))
    _flag(args, "--model", model)
    _flag(args, "--effort", effort)
    _flag(args, "--sarif", sarif)
    _flag(args, "--show-low", show_low)
    _flag(args, "--check-packets", check_packets)
    _flag(args, "--verdicts", verdicts)
    _flag(args, "--check-severity", check_severity)

    result = _run_script(("unit-review", "merge-units.cjs"), args, timeout=timeout_s, cwd=target,
                lock_dir=run_dir)
    findings = _json_file(out_dir / "findings.json")
    baseline_doc = _json_file(out_dir / "baseline.json")

    payload: Dict[str, Any] = {
        "repo": target,
        "run": run_dir.name,
        "run_dir": str(run_dir),
        "out": str(out_dir),
        "results_dirs": resolved_results,
        "findings": _summarise_findings(findings),
        "baseline": {"path": str(out_dir / "baseline.json"),
                     "findings": len((baseline_doc or {}).get("findings") or [])
                     if isinstance(baseline_doc, dict) else None},
        "artifacts": _artifacts({
            "findings_json": out_dir / "findings.json",
            "baseline_json": out_dir / "baseline.json",
            "report_md": out_dir / "report.md",
            **({"sarif": Path(sarif).expanduser()} if sarif else {}),
        }),
        "exit_code": result.get("exit_code"),
        "stdout": result.get("stdout", "").strip(),
        "stderr": result.get("stderr", "").strip(),
        "duration_ms": result.get("duration_ms"),
        "timed_out": result.get("timed_out"),
    }
    payload["ok"] = bool(result.get("ok"))
    # The merge prints the next step when one is due; surfacing it is how the
    # workflow does not stop early.
    next_hint = next((line.strip() for line in (result.get("stdout") or "").splitlines()
                      if line.strip().lower().startswith("next:")), "")
    if next_hint:
        payload["next"] = next_hint
    if result.get("ok"):
        _run_record(run_dir, target, merge_units={
            "out": str(out_dir),
            "findings": payload["findings"].get("findings"),
        })
    return payload


@_safe
def _h_cross_unit(report: Optional[str] = None, plan: Optional[str] = None,
                  packets: Optional[str] = None, replies: Optional[str] = None,
                  out: Optional[str] = None, repo: Optional[str] = None, run: Any = None,
                  context: Optional[List[str]] = None, budget: Optional[int] = None,
                  max_items: Optional[int] = None, unresolved: Optional[str] = None,
                  advisories: Optional[str] = None, dep_sources: Optional[str] = None,
                  timeout_s: int = DEFAULT_TIMEOUT) -> Dict[str, Any]:
    target = _repo(repo)
    run_dir = _resolve_run(target, run, create=False)
    report_path = Path(report).expanduser() if report else (run_dir / "report" / "findings.json")
    if not report_path.is_file():
        raise SecurityAuditError(
            "no_findings", f"No findings.json at {report_path}.",
            "Run security_audit_merge_units first (it writes report/findings.json).",
        )
    out_dir = _out_dir(out, run_dir, "cross", target)

    step2 = bool(packets and replies)
    args: List[str] = ["--report", str(report_path), "--out", str(out_dir)]
    if step2:
        args.extend(["--packets", _as_dir(packets, "packets") or "",
                     "--replies", _as_dir(replies, "replies") or ""])
    else:
        plan_path = Path(plan).expanduser() if plan else (run_dir / "plan" / "plan.json")
        if not plan_path.is_file():
            raise SecurityAuditError(
                "no_plan", f"Step 1 needs the audit plan, and none is at {plan_path}.",
                "Pass plan=<plan.json>, or run security_audit_plan_units first.",
            )
        args.extend(["--plan", str(plan_path)])
    _flag(args, "--repo", target)
    _flags(args, "--context", [d for d in (_as_dir(c, "context") for c in (context or [])) if d])
    _flag(args, "--budget", budget)
    _flag(args, "--max-items", max_items)
    _flag(args, "--unresolved", _as_file(unresolved, "unresolved"))
    _flag(args, "--advisories", _as_file(advisories, "advisories"))
    _flag(args, "--dep-sources", _as_file(dep_sources, "dep_sources"))

    result = _run_script(("unit-review", "cross-unit.cjs"), args, timeout=timeout_s, cwd=target,
                lock_dir=run_dir)
    payload: Dict[str, Any] = {
        "repo": target,
        "run": run_dir.name,
        "run_dir": str(run_dir),
        "out": str(out_dir),
        "step": "merge" if step2 else "prompts",
        "artifacts": _artifacts({
            "items_json": out_dir / "items.json",
            "cross_unit_json": out_dir / "cross-unit.json",
            "cross_unit_md": out_dir / "cross-unit.md",
            "prompts": out_dir,
        }),
        "exit_code": result.get("exit_code"),
        "stdout": result.get("stdout", "").strip(),
        "stderr": result.get("stderr", "").strip(),
        "duration_ms": result.get("duration_ms"),
        "timed_out": result.get("timed_out"),
    }
    merged = _json_file(out_dir / "cross-unit.json")
    if isinstance(merged, dict):
        payload["cross_unit"] = {
            "keys": sorted(merged.keys()),
            "findings": len(merged.get("findings") or []) if isinstance(merged.get("findings"), list) else None,
            "unresolved": len(merged.get("unresolved") or []) if isinstance(merged.get("unresolved"), list) else None,
        }
    payload["ok"] = bool(result.get("ok"))
    if not step2 and result.get("ok"):
        payload["next"] = ("Give each x*.md prompt to one read-only agent, save the replies, then "
                           "call again with packets=<out> and replies=<dir>.")
    return payload


@_safe
def _h_final_report(out: Optional[str] = None, repo: Optional[str] = None, run: Any = None,
                    also: Optional[List[str]] = None,
                    timeout_s: int = DEFAULT_TIMEOUT) -> Dict[str, Any]:
    target = _repo(repo)
    run_dir = _resolve_run(target, run, create=False)
    audit_dir = Path(out).expanduser() if out else run_dir
    if not (audit_dir / "report" / "findings.json").is_file():
        raise SecurityAuditError(
            "no_findings", f"No report/findings.json under {audit_dir}.",
            "Run security_audit_merge_units first; final-report joins the outputs of the "
            "other steps and runs no agent.",
        )
    args: List[str] = ["--out", str(audit_dir), "--repo", target]
    _flags(args, "--also", [str(Path(a).expanduser()) for a in (also or [])])

    result = _run_script(("unit-review", "final-report.cjs"), args, timeout=timeout_s, cwd=target,
                lock_dir=run_dir)
    final = _json_file(audit_dir / "final.json")
    payload: Dict[str, Any] = {
        "repo": target,
        "run": run_dir.name,
        "run_dir": str(run_dir),
        "out": str(audit_dir),
        "artifacts": _artifacts({
            "final_report_md": audit_dir / "FINAL-REPORT.md",
            "final_json": audit_dir / "final.json",
        }),
        "exit_code": result.get("exit_code"),
        "stdout": result.get("stdout", "").strip(),
        "stderr": result.get("stderr", "").strip(),
        "duration_ms": result.get("duration_ms"),
    }
    if isinstance(final, dict):
        payload["final"] = {
            "keys": sorted(final.keys()),
            "findings": len(final.get("findings") or []) if isinstance(final.get("findings"), list) else None,
            "gaps": len(final.get("gaps") or []) if isinstance(final.get("gaps"), list) else None,
            "primitives": len(final.get("primitives") or []) if isinstance(final.get("primitives"), list) else None,
            "facts": len(final.get("facts") or []) if isinstance(final.get("facts"), list) else None,
        }
    # Exit 3 = the report is written and names gaps; that is a successful run of
    # the step, not a failure, and must not be reported as one.
    payload["ok"] = result.get("exit_code") in (0, 3)
    if result.get("exit_code") == 3:
        payload["gaps_named"] = True
        payload["hint"] = ("The report is complete and names its gaps (exit 3). Read the gaps "
                           "section before presenting it as full coverage.")
    return payload


@_safe
def _h_scan_deps(repo: Optional[str] = None, out: Optional[str] = None, run: Any = None,
                 advisories: bool = False, outdated: bool = False,
                 fetch_sources: Optional[str] = None, approve_network: bool = False,
                 timeout_s: int = DEFAULT_TIMEOUT) -> Dict[str, Any]:
    target = _repo(repo)
    run_dir = _resolve_run(target, run, create=True)
    wants_network = bool(advisories or outdated or fetch_sources)
    if wants_network and not approve_network:
        raise SecurityAuditError(
            "approval_required",
            "The dependency check sends public package names and versions to OSV and/or the "
            "ecosystem registries. The skill requires the operator's approval first.",
            "Ask the operator, then call again with approve_network=true. Without it, run with "
            "advisories/outdated/fetch_sources all false to read only the lockfiles.",
        )
    out_dir = _out_dir(out, run_dir, "deps", target)
    args: List[str] = ["--repo", target, "--out", str(out_dir)]
    if advisories:
        args.append("--advisories")
    if outdated:
        args.append("--outdated")
    if fetch_sources:
        args.extend(["--fetch-sources", _as_dir(fetch_sources, "fetch_sources") or ""])
    if wants_network:
        args.append("--yes")  # the CLI's own confirmation flag, now that we asked

    result = _run_script(("deps", "scan-deps.cjs"), args, timeout=timeout_s, cwd=target,
                lock_dir=run_dir)
    document = _json_file(out_dir / "deps.json")
    payload: Dict[str, Any] = {
        "repo": target,
        "run": run_dir.name,
        "run_dir": str(run_dir),
        "out": str(out_dir),
        "network_used": wants_network,
        "deps": _summarise_deps(document),
        "artifacts": _artifacts({"deps_json": out_dir / "deps.json",
                                 "deps_md": out_dir / "deps.md"}),
        "exit_code": result.get("exit_code"),
        "stdout": result.get("stdout", "").strip(),
        "stderr": result.get("stderr", "").strip(),
        "duration_ms": result.get("duration_ms"),
        "timed_out": result.get("timed_out"),
    }
    payload["ok"] = bool(result.get("ok"))
    return payload


@_safe
def _h_diff_packet(repo: Optional[str] = None, base: Optional[str] = None,
                   head: Optional[str] = None, out: Optional[str] = None, run: Any = None,
                   meta: Optional[str] = None, threat_model: Optional[str] = None,
                   baseline: Optional[str] = None, max_diff_bytes: Optional[int] = None,
                   context_lines: Optional[int] = None, budget: Optional[int] = None,
                   org_context: Optional[str] = None, no_line_numbers: bool = False,
                   symlinks: Optional[str] = None,
                   timeout_s: int = DEFAULT_TIMEOUT) -> Dict[str, Any]:
    target = _repo(repo)
    run_dir = _resolve_run(target, run, create=True)
    diff_dir = _out_dir(None, run_dir, "diff", target)
    packet_path = Path(out).expanduser() if out else diff_dir / "packet.md"
    meta_path = Path(meta).expanduser() if meta else diff_dir / "packet.meta.json"
    _guard_out_dir(packet_path.parent, target)
    _guard_out_dir(meta_path.parent, target)

    args: List[str] = ["--repo", target, "--out", str(packet_path), "--meta", str(meta_path)]
    _flag(args, "--base", base)
    _flag(args, "--head", head)
    _flag(args, "--threat-model", threat_model)
    _flag(args, "--baseline", _as_file(baseline, "baseline"))
    _flag(args, "--max-diff-bytes", max_diff_bytes)
    _flag(args, "--context", context_lines)
    _flag(args, "--budget", budget)
    _flag(args, "--org-context", _as_file(org_context, "org_context"))
    if no_line_numbers:
        args.append("--no-line-numbers")
    _symlink_flags(args, symlinks)

    result = _run_script(("diff-review", "build-packet.cjs"), args, timeout=timeout_s, cwd=target,
                lock_dir=run_dir)
    meta_doc = _json_file(meta_path)
    coverage = meta_doc.get("coverage") if isinstance(meta_doc, dict) else None
    # A complete coverage object is truthy, so `bool(coverage)` would report a gap
    # on every packet that held every line. A gap is specifically an incomplete one.
    coverage_gap = bool(
        isinstance(coverage, dict)
        and (coverage.get("complete") is False
             or (coverage.get("missing_files") or 0) > 0
             or (coverage.get("missing_lines") or 0) > 0)
    )

    payload: Dict[str, Any] = {
        "repo": target,
        "run": run_dir.name,
        "run_dir": str(run_dir),
        "packet": {"path": str(packet_path),
                   "bytes": packet_path.stat().st_size if packet_path.is_file() else None},
        "meta": {"path": str(meta_path), "coverage": coverage, "coverage_gap": coverage_gap},
        "reviewed_files": (meta_doc or {}).get("files") if isinstance(meta_doc, dict) else None,
        "artifacts": _artifacts({"packet": packet_path, "meta": meta_path}),
        "exit_code": result.get("exit_code"),
        "stdout": result.get("stdout", "").strip(),
        "stderr": result.get("stderr", "").strip(),
        "duration_ms": result.get("duration_ms"),
        "timed_out": result.get("timed_out"),
    }
    if _symlink_decision_needed(result):
        payload.update({"ok": False, "error": "symlink_decision_required",
                        "hint": "Call again with symlinks='accept' or symlinks='skip'."})
        return payload
    if result.get("exit_code") == EXIT_NOTHING_TO_REVIEW:
        # Same contract as plan_units: an empty change is an answer, not a failure. A
        # bare ok:false with no output left the caller guessing whether the tool broke.
        payload.update({
            "ok": True,
            "nothing_to_review": True,
            "hint": ("The change has no reviewable files (docs, tests and generated files are "
                     "listed but not sent to a reviewer). Widen the range, or pass head=\"WORKTREE\" "
                     "to review uncommitted work."),
        })
        return payload
    payload["ok"] = bool(result.get("ok"))
    if coverage_gap:
        payload["hint"] = ("The packet does not hold every changed line (coverage in the meta "
                           "file). gate.cjs will fail the review unless allow_partial is set, "
                           "or the diff budget raised.")
    if payload["ok"]:
        payload["next"] = (f"Give {packet_path} to one read-only reviewer, then call "
                           "security_audit_diff_gate with input=<their reply> and "
                           f"meta={meta_path}.")
    return payload


@_safe
def _h_diff_gate(input: Optional[str] = None, meta: Optional[str] = None,
                 repo: Optional[str] = None, run: Any = None, fail_on: Optional[str] = None,
                 min_confidence: Optional[str] = None, scope: Optional[str] = None,
                 show_low: Optional[str] = None, markdown: Optional[str] = None,
                 sarif: Optional[str] = None, codequality: Optional[str] = None,
                 json_out: Optional[str] = None, github_annotations: bool = False,
                 allow_partial: bool = False, check_packet: Optional[str] = None,
                 packet: Optional[str] = None, verdicts: Optional[str] = None,
                 timeout_s: int = DEFAULT_TIMEOUT) -> Dict[str, Any]:
    target = _repo(repo)
    run_dir = _resolve_run(target, run, create=True)
    diff_dir = run_dir / "diff"
    diff_dir.mkdir(parents=True, exist_ok=True)

    input_path = _as_file(input, "input")
    if not input_path:
        raise SecurityAuditError(
            "no_input", "diff_gate needs input=<the reviewer's JSON reply>.",
            "Review the packet with one read-only agent and pass its reply; the gate accepts "
            "the JSON object, text that contains it, or an agent CLI's JSON envelope.",
        )
    # The packet and the reviewer's reply are both files in the same directory, and
    # handing the packet over produced "reviewer output missing or malformed" — a true
    # statement that says nothing about the mistake. Name it instead.
    try:
        head = Path(input_path).read_text(encoding="utf-8", errors="ignore")[:4000]
    except OSError:
        head = ""
    if ("=== CHANGE DATA ===" in head
            or head.lstrip().startswith("# Security review of one change")):
        raise SecurityAuditError(
            "input_is_packet",
            f"{input_path} is the review packet, not a reviewer's reply.",
            "Send the packet to one read-only reviewer, save its JSON reply, and pass that. "
            f"The packet to review is here; the reply belongs in {diff_dir} (for example "
            "reviewer-1.json), then call security_audit_diff_gate with input=<that file>.",
        )
    markdown_path = Path(markdown).expanduser() if markdown else diff_dir / "review.md"
    sarif_path = Path(sarif).expanduser() if sarif else diff_dir / "review.sarif"
    cq_path = Path(codequality).expanduser() if codequality else diff_dir / "codequality.json"
    json_path = Path(json_out).expanduser() if json_out else diff_dir / "gate.json"
    for path in (markdown_path, sarif_path, cq_path, json_path):
        _guard_out_dir(path.parent, target)

    args: List[str] = ["--input", input_path,
                       "--markdown", str(markdown_path),
                       "--sarif", str(sarif_path),
                       "--json", str(json_path)]
    _flag(args, "--meta", _as_file(meta, "meta"))
    _flag(args, "--repo", target)
    _flag(args, "--fail-on", fail_on)
    _flag(args, "--min-confidence", min_confidence)
    _flag(args, "--scope", scope)
    _flag(args, "--show-low", show_low)
    _flag(args, "--codequality", str(cq_path))
    if github_annotations:
        args.append("--github-annotations")
    if allow_partial:
        args.append("--allow-partial")
    _flag(args, "--check-packet", check_packet)
    _flag(args, "--packet", packet)
    _flag(args, "--verdicts", _as_file(verdicts, "verdicts"))

    result = _run_script(("diff-review", "gate.cjs"), args, timeout=timeout_s, cwd=target,
                lock_dir=run_dir)
    normalised = _json_file(json_path)
    exit_code = result.get("exit_code")
    payload: Dict[str, Any] = {
        "repo": target,
        "run": run_dir.name,
        "run_dir": str(run_dir),
        "exit_code": exit_code,
        "exit_meaning": GATE_EXIT_MEANING.get(exit_code, "unexpected exit code"),
        "blocking": exit_code == 1,
        "partial": exit_code == 4,
        "gate": _summarise_findings(normalised) if isinstance(normalised, dict) else None,
        "artifacts": _artifacts({
            "markdown": markdown_path, "sarif": sarif_path,
            "codequality": cq_path, "json": json_path,
            "check_packet": Path(check_packet).expanduser() if check_packet else diff_dir / "check.md",
        }),
        "stdout": result.get("stdout", "").strip(),
        "stderr": result.get("stderr", "").strip(),
        "duration_ms": result.get("duration_ms"),
        "timed_out": result.get("timed_out"),
    }
    # 0 pass, 1 blocking, 4 partial are all "the gate ran"; 2 is a real failure.
    payload["ok"] = exit_code in (0, 1, 4) and not result.get("timed_out")
    if exit_code == 2:
        payload["hint"] = ("The reviewer's output is missing or malformed. Check the input "
                           "file holds the JSON object the packet asked for.")
    elif exit_code == 4:
        payload["hint"] = ("No finding blocked, but the packet did not hold every changed line. "
                           "Raise max_diff_bytes or pass allow_partial=true deliberately.")
    return payload


@_safe
def _h_validate_findings(path: Optional[str] = None, repo: Optional[str] = None,
                         timeout_s: int = 120) -> Dict[str, Any]:
    findings_path = _as_file(path, "path")
    if not findings_path:
        raise SecurityAuditError("no_path", "validate_findings needs path=<findings.json>.")
    # The six-phase findings.json is an ARRAY of records (verdict/fingerprint/trace…).
    # The unit review writes an OBJECT ({version, findings: [...]}), a different
    # contract that merge_units already checked. Without this guard the validator
    # answers "$: expected array, got object", which reads like a broken audit.
    document = _json_file(Path(findings_path))
    if isinstance(document, dict) and isinstance(document.get("findings"), list):
        raise SecurityAuditError(
            "not_six_phase_findings",
            f"{findings_path} is a unit-review report (an object with a findings array), not a "
            "six-phase findings.json (an array of records).",
            "A unit-review run needs no extra validator: merge_units checked every reviewer "
            "output and wrote report/findings.json + report/baseline.json; read "
            "FINAL-REPORT.md. This tool validates the six-phase record file described in "
            "VALIDATION-AND-REPORTING.md.",
        )
    args: List[str] = []
    _flag(args, "--repo", _as_dir(repo, "repo"))
    args.append(findings_path)
    result = _run_script(("validate-findings.cjs",), args, timeout=timeout_s)
    return {
        "ok": result.get("ok"),
        "valid": bool(result.get("ok")),
        "path": findings_path,
        "exit_code": result.get("exit_code"),
        "stdout": result.get("stdout", "").strip(),
        "stderr": result.get("stderr", "").strip(),
        "duration_ms": result.get("duration_ms"),
    }


@_safe
def _h_validate_coverage(path: Optional[str] = None, repo: Optional[str] = None,
                         findings: Optional[str] = None, parent: Optional[str] = None,
                         skill: Optional[str] = None,
                         timeout_s: int = 120) -> Dict[str, Any]:
    ledger_path = _as_file(path, "path")
    if not ledger_path:
        raise SecurityAuditError("no_path", "validate_coverage needs path=<coverage-ledger.json>.")
    args: List[str] = []
    _flag(args, "--repo", _as_dir(repo, "repo"))
    _flag(args, "--findings", _as_file(findings, "findings"))
    _flag(args, "--parent", parent)
    _flag(args, "--skill", _as_dir(skill, "skill"))
    args.append(ledger_path)
    result = _run_script(("validate-coverage-ledger.cjs",), args, timeout=timeout_s)
    return {
        "ok": result.get("ok"),
        "valid": bool(result.get("ok")),
        "path": ledger_path,
        "exit_code": result.get("exit_code"),
        "stdout": result.get("stdout", "").strip(),
        "stderr": result.get("stderr", "").strip(),
        "duration_ms": result.get("duration_ms"),
    }


_PACKET_MARKER_RE = re.compile(r"^(=== (?!END OF)[A-Z0-9 _-]*DATA ===)\s*$", re.M)


def _detect_packet_marker(packet_dir: str) -> Optional[str]:
    """The line a packet uses to separate the reviewer's brief from the change data.

    `run-agents.cjs` requires `--marker` and the line differs per review type
    (`=== REVIEW DATA ===` for a unit packet, `=== CHANGE DATA ===` for a diff
    packet). Asking the caller for it made every delegate call that did not know the
    convention fail with the driver's own usage error, so it is read from the packets —
    by majority, so a directory that happens to hold one stray packet of the other kind
    cannot hand the driver the wrong line.
    """
    seen: Dict[str, int] = {}
    for path in sorted(Path(packet_dir).glob("*.md"))[:8]:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        match = _PACKET_MARKER_RE.search(text)
        if match:
            seen[match.group(1)] = seen.get(match.group(1), 0) + 1
    if not seen:
        return None
    return max(seen.items(), key=lambda item: item[1])[0]


@_safe
def _h_delegate(harness: Optional[str] = None, packets: Optional[str] = None,
                replies: Optional[str] = None, repo: Optional[str] = None,
                marker: Optional[str] = None, model: Optional[str] = None,
                command: Optional[str] = None, launcher: Optional[str] = None,
                effort: Optional[str] = None, approve: bool = False,
                timeout_s: int = 900) -> Dict[str, Any]:
    if not approve:
        raise SecurityAuditError(
            "approval_required",
            "This starts external reviewer agent processes on this machine.",
            "In a Hermes session prefer delegate_task (native sub-agents): it needs no extra "
            "processes and returns results to this conversation. Use this tool only to drive a "
            "harness CLI (opencode/claude/codex/agy/command) as upstream intends; pass "
            "approve=true once the operator agreed to the agent count, model and time.",
        )
    target = _repo(repo)
    packets_dir = _as_dir(packets, "packets")  # input: must exist
    if not packets_dir:
        raise SecurityAuditError("missing_args", "delegate needs packets=<dir> and replies=<dir>.")
    if not replies:
        raise SecurityAuditError("missing_args", "delegate needs packets=<dir> and replies=<dir>.")
    # replies is an OUTPUT directory: the driver writes <prompt>.txt there, so make
    # it rather than refusing a path that does not exist yet. Still inside the
    # skill's write rule, so it can never be created inside the audited repo.
    replies_path = Path(replies).expanduser()
    _guard_out_dir(replies_path, target)
    replies_path.mkdir(parents=True, exist_ok=True)
    replies_dir = str(replies_path.resolve())
    if not harness:
        raise SecurityAuditError(
            "missing_args", "delegate needs harness=<opencode|claude|codex|agy|command>.",
            "There is no default on purpose: a session of another harness must not start "
            "opencode by mistake.",
        )
    args: List[str] = ["--harness", harness, "--packets", packets_dir,
                       "--replies", replies_dir, "--repo", target]
    # The driver requires a model for every real harness (only --harness command, which
    # names its own command line, does not). Leaving it optional meant a caller got the
    # driver's terse "--model is required" after paying for the setup.
    if harness != "command" and not model:
        raise SecurityAuditError(
            "model_required",
            f"harness={harness} needs model=<the reviewer model>.",
            "Reviewer quality and cost both come from this choice; name the model your "
            "harness uses (for claude: sonnet or opus; for codex: the model id it prints "
            "with --version; for a gateway: provider/model).",
        )
    # The driver requires the marker; the packet already declares it.
    if not marker:
        marker = _detect_packet_marker(packets_dir)
        if not marker:
            raise SecurityAuditError(
                "marker_unknown",
                f"No '=== … DATA ===' line found in the packets under {packets_dir}.",
                "The driver needs the line that separates the reviewer's brief from the data. "
                "Pass marker=\"=== REVIEW DATA ===\" (unit packets) or "
                "\"=== CHANGE DATA ===\" (diff packets).",
            )
    if marker:
        args.extend(["--marker", marker])
    _flag(args, "--model", model)
    _flag(args, "--command", command)
    _flag(args, "--launcher", launcher)
    _flag(args, "--effort", effort)
    # The driver asks for its own --yes (exit 4 = "ask the user to approve"); the
    # approve flag above is that approval, so it must be forwarded or every run
    # would stop at the prompt after the operator already said yes.
    args.append("--yes")

    result = _run_script(("delegate", "run-agents.cjs"), args, timeout=timeout_s, cwd=target,
                         lock_dir=WORKSPACE_ROOT / _repo_slug(target))
    # Replies are <name>.txt directly under replies/; raw/ holds the rejected text
    # and run-agents.json/.log are driver metadata, so counting directory entries
    # would overstate how many prompts came back.
    reply_files = sorted(p.name for p in Path(replies_dir).glob("*.txt")) if replies_dir else []
    payload = {
        # Exit 3 = "ran, and some prompts produced no reply object": the driver did
        # its job. Treating it as a tool failure would push the caller to rerun a
        # batch that already ran.
        "ok": result.get("exit_code") in (0, 3) and not result.get("timed_out"),
        "repo": target,
        "harness": harness,
        "marker": marker,
        "packets": len(list(Path(packets_dir).glob("*.md"))) if packets_dir else 0,
        "replies": len(reply_files),
        "reply_files": reply_files[:40],
        "exit_code": result.get("exit_code"),
        "stdout": result.get("stdout", "").strip(),
        "stderr": result.get("stderr", "").strip(),
        "duration_ms": result.get("duration_ms"),
        "timed_out": result.get("timed_out"),
    }
    if result.get("exit_code") == 3:
        payload["hint"] = ("Some prompts produced no JSON reply (raw text is kept under replies/raw). "
                           "Re-run to retry only those prompts: a prompt that has a reply is skipped.")
    return payload


# Two upstream suites resolve the repo-root `examples/sparse-checkout` fixture by
# relative path, so they can only pass where the skill sits in its upstream repo
# layout. The installed copy in ~/.hermes/skills has no such sibling.
_LAYOUT_DEPENDENT_TESTS = ("advise.test.cjs", "unit-review/plan-units.test.cjs")


def _selftest_root() -> tuple:
    """``(skill_dir, source)`` for the regression run — the repo tree when present.

    The sha256 manifest, the `examples/` fixture and the upstream git layout all
    live in the repo, so that is where the proof belongs. The installed copy is
    used only when the repo is absent (a machine that installed the skill but not
    the pack checkout), and then the two layout-dependent suites are skipped and
    reported rather than failed.
    """
    for root in _repo_root_candidates():
        skill = root / "skills" / "security-audit"
        if (skill / "SKILL.md").is_file() and (root / "examples" / "sparse-checkout"
                                               / "create-fixture.sh").is_file():
            return str(skill.resolve()), "repo"
    return _skill_dir(), "installed"


@_safe
def _h_selftest(files: Optional[List[str]] = None, timeout_s: int = 900) -> Dict[str, Any]:
    """Run the vendored suites — the regression proof after any upstream sync."""
    skill_path, source = _selftest_root()
    skill = Path(skill_path)
    available = sorted([p.name for p in skill.glob("*.test.cjs")] +
                       [str(p.relative_to(skill)) for p in skill.glob("*/*.test.cjs")])
    selected = [f for f in (files or available) if f]
    unknown = [f for f in selected if f not in available]
    if unknown:
        raise SecurityAuditError(
            "unknown_test", f"Not a vendored test file: {', '.join(unknown)}",
            f"Available: {', '.join(available)}",
        )
    if not selected:
        raise SecurityAuditError("no_tests", "No test files matched.",
                                 "The vendored tree has no *.test.cjs — re-sync it.")

    skipped_by_layout: List[str] = []
    if source == "installed" and files is None:
        skipped_by_layout = [f for f in selected if f in _LAYOUT_DEPENDENT_TESTS]
        selected = [f for f in selected if f not in _LAYOUT_DEPENDENT_TESTS]

    node, _v, _t = _node()
    results: List[Dict[str, Any]] = []
    total_pass = total_fail = 0
    started = time.time()

    def _one(rel: str, timeout: float) -> tuple:
        """``(passed, failed, returncode, tail)`` for one vendored suite file."""
        path = skill / rel
        try:
            proc = subprocess.run([node, "--test", str(path)], capture_output=True,
                                  text=True, timeout=timeout, cwd=str(skill))
        except subprocess.TimeoutExpired:
            return 0, 1, None, f"timeout after {timeout:g}s"
        except OSError as exc:
            return 0, 1, None, f"could not start node: {exc}"
        output = (proc.stdout or "") + (proc.stderr or "")
        match_pass = re.search(r"^(?:#|ℹ)\s*pass\s+(\d+)", output, re.M)
        match_fail = re.search(r"^(?:#|ℹ)\s*fail\s+(\d+)", output, re.M)
        passed = int(match_pass.group(1)) if match_pass else 0
        failed = int(match_fail.group(1)) if match_fail else (0 if proc.returncode == 0 else 1)
        return passed, failed, proc.returncode, "\n".join(output.strip().splitlines()[-4:])

    for rel in selected:
        passed, failed, code, tail = _one(rel, min(timeout_s, MAX_TIMEOUT))
        retried = False
        if failed:
            # Node's test runner forks one child per file; on a machine under load
            # that fork can fail with EAGAIN/ENOMEM and the run reports a failed
            # file whose "output" is a spawn error, not an assertion. Retry once
            # before calling the tree broken — otherwise the regression proof lies.
            retried = True
            passed, failed, code, tail = _one(rel, min(timeout_s, MAX_TIMEOUT))
        total_pass += passed
        total_fail += failed
        results.append({
            "file": rel,
            "pass": passed,
            "fail": failed,
            "exit_code": code,
            "retried": retried,
            "tail": tail if failed else "",
        })

    payload: Dict[str, Any] = {
        "ok": total_fail == 0,
        "skill_dir": str(skill),
        "source": source,
        "files": len(results),
        "pass": total_pass,
        "fail": total_fail,
        "duration_ms": int((time.time() - started) * 1000),
        "results": results,
        "vendor": _vendor_pin(),
    }
    if skipped_by_layout:
        payload["skipped_by_layout"] = skipped_by_layout
        payload["hint"] = ("Two suites resolve the repo-root examples/ fixture by relative "
                           "path and were skipped because the pack checkout is not present. "
                           "Run from the repo (or pass files=...) to include them.")
    if total_fail:
        # A structured failure must look like one: a payload with only `ok: false`
        # is read as success by harnesses that classify on an `error` key, which is
        # how a red suite passed the coverage sweep.
        payload["error"] = "vendored_tests_failed"
        payload["message"] = f"{total_fail} assertion(s) failed in the vendored tree"
        payload["hint"] = ("A failing vendored suite means the tree was edited or the Node "
                           "version is outside what upstream supports. Re-run "
                           "tools/verify-security-audit-vendor.sh and read "
                           "docs/vendor/security-audit-UPSTREAM.md.")
    return payload


@_safe
def _h_runs(repo: Optional[str] = None) -> Dict[str, Any]:
    target = _repo(repo)
    runs = _runs_under(target)
    inventory: List[Dict[str, Any]] = []
    for run_dir in runs:
        record = _json_file(run_dir / "hermes-run.json") or {}
        findings = _json_file(run_dir / "report" / "findings.json")
        final = _json_file(run_dir / "final.json")
        steps = ["plan", "report", "cross", "deps", "diff", "FINAL-REPORT.md"]
        inventory.append({
            "run": run_dir.name,
            "run_dir": str(run_dir),
            "path": str(run_dir),
            "created_at": record.get("created_at"),
            "steps": [name for name in steps if (run_dir / name).exists()],
            "units_count": (record.get("steps", {}).get("plan_units") or {}).get("units_count"),
            "findings": len((findings or {}).get("findings") or [])
            if isinstance(findings, dict) else None,
            "final": bool(final),
        })
    return {
        "ok": True,
        "repo": target,
        "workspace": str(WORKSPACE_ROOT / _repo_slug(target)),
        "runs": inventory,
        "count": len(inventory),
        "next": ("security_audit_plan_units to start a run" if not inventory else
                 "security_audit_final_report to join a run's steps"),
    }


# ── Registration ──────────────────────────────────────────────────────────
def _as_tool_result(result: Any) -> str:
    """Serialise a handler payload for the Hermes registry.

    ``tools/registry.py::_normalize_handler_result`` accepts a string (or the
    multimodal envelope) and turns anything else into
    ``tool_error("Tool handler returned unsupported result type: dict")``. Every
    handler here builds a structured payload, so the JSON encoding happens once, at
    the registration boundary: the handlers stay plain dicts (directly testable),
    and the runtime receives what it can slice, size and persist.
    """
    if isinstance(result, str):
        return result
    try:
        return json.dumps(result, ensure_ascii=False, default=str)
    except (TypeError, ValueError) as exc:  # pragma: no cover - defensive
        return json.dumps({
            "ok": False,
            "error": "unserializable_result",
            "message": f"{type(result).__name__}: {exc}",
        }, ensure_ascii=False)


def _call_handler(handler: Callable[..., Dict[str, Any]], args: Any,
                  context: Dict[str, Any]) -> Dict[str, Any]:
    """Call a keyword-signature handler the way Hermes calls it.

    The registry dispatches ``handler(args_dict, **context_kwargs)`` — a single
    POSITIONAL args dict, plus whatever context kwargs the dispatcher injects
    (task_id, session_id, …). The handlers here take named parameters, so the two
    shapes are reconciled once, here, and unknown context keys are dropped instead
    of raising TypeError.
    """
    payload: Dict[str, Any] = {}
    if isinstance(args, dict):
        payload.update(args)
    payload.update(context or {})
    try:
        signature = inspect.signature(handler)
    except (TypeError, ValueError):  # pragma: no cover - builtins
        return handler(**payload)
    params = signature.parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return handler(**payload)
    allowed = {name for name, p in params.items()
               if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)}
    return handler(**{k: v for k, v in payload.items() if k in allowed})


def register(ctx: Any) -> Dict[str, str]:
    """Register the security-audit tools and the /security-audit command."""

    def _schema(name: str, description: str, properties: Dict[str, Any],
                required: Optional[List[str]] = None) -> Dict[str, Any]:
        return {"name": name, "description": description,
                "parameters": {"type": "object", "properties": properties,
                               **({"required": required} if required else {})}}

    def _wrap(handler: Callable[..., Dict[str, Any]]) -> Callable[..., str]:
        """Adapt a handler to Hermes' tool contract: ``(args, **ctx) -> str``."""
        def wrapper(*call_args: Any, **call_kwargs: Any) -> str:
            args = call_args[0] if call_args else None
            return _as_tool_result(_call_handler(handler, args, call_kwargs))
        wrapper.__name__ = getattr(handler, "__name__", "handler")
        return wrapper

    ctx.register_tool(
        name="security_audit_status", toolset="security-audit",
        schema=_schema(
            "security_audit_status",
            "Readiness and posture check for the security-audit stack: Node path/version, the "
            "installed skill (files, pinned upstream commit), Hermes' skill-guard verdict, the "
            "workspace, and — when repo is given — whether that repo has a threat model, an org "
            "context file, lockfiles, container signs and prior audit runs. Start here before "
            "any audit. Read-only, no subprocess beyond `node --version`.",
            {"repo": {"type": "string", "description": "Repository to inspect (default: the project root)"}}),
        handler=_wrap(_h_status))

    ctx.register_tool(
        name="security_audit_advise", toolset="security-audit",
        schema=_schema(
            "security_audit_advise",
            "Ask the skill which workflow to run on a repository, and what it costs: steps, "
            "agents, hours, the warnings about what the audit cannot see, and the questions to "
            "put to the operator. Reads the repository only (runs no code, fetches nothing). "
            "Show this to the operator before starting agents — the skill requires approval for "
            "the agent count, model and time.",
            {"repo": {"type": "string", "description": "Repository to audit (default: project root)"},
             "request": {"type": "string", "enum": ["audit", "change", "deep"],
                         "description": "audit (full), change (one diff), deep (six-phase)"},
             "scope": {"type": "array", "items": {"type": "string"},
                       "description": "Audit only these paths (repeatable)"},
             "exclude": {"type": "array", "items": {"type": "string"},
                         "description": "Leave these paths out (repeatable)"},
             "as_json": {"type": "boolean", "description": "Parse the advice as JSON (default true)"},
             "symlinks": {"type": "string", "enum": ["accept", "skip"],
                          "description": "The operator's one answer about tracked symlinks"},
             "timeout_s": {"type": "integer", "description": "Timeout seconds (default 300)"}}),
        handler=_wrap(_h_advise))

    ctx.register_tool(
        name="security_audit_plan_units", toolset="security-audit",
        schema=_schema(
            "security_audit_plan_units",
            "Step 1 of a full audit. Splits the repository into units (~12 files each) and "
            "writes one self-contained review packet per unit plus plan.json, in the run's "
            "workspace. Supports scope/exclude, a threat model, an org-context file, and an "
            "incremental audit (baseline + stale_only: only the units whose files changed).",
            {"repo": {"type": "string"},
             "out": {"type": "string", "description": "Output dir (default: <run>/plan). Inside the target only if git-ignored."},
             "run": {"type": "string", "description": "\"new\" (allocate), \"latest\" or N"},
             "scope": {"type": "array", "items": {"type": "string"}},
             "exclude": {"type": "array", "items": {"type": "string"}},
             "threat_model": {"type": "string", "description": "Threat model file (default: the skill's standard locations)"},
             "no_threat_model": {"type": "boolean"},
             "org_context": {"type": "string", "description": "Organisation context file (default .security-audit/context.md)"},
             "baseline": {"type": "string", "description": "baseline.json of a previous audit"},
             "stale_only": {"type": "boolean", "description": "With baseline: only units that changed"},
             "max_files": {"type": "integer", "description": "Files per unit (default 12)"},
             "max_bytes": {"type": "integer", "description": "Bytes of content per unit (default 96000)"},
             "budget": {"type": "integer", "description": "Tool-call budget stated in the instructions (default 12)"},
             "symlinks": {"type": "string", "enum": ["accept", "skip"]},
             "timeout_s": {"type": "integer"}}),
        handler=_wrap(_h_plan_units))

    ctx.register_tool(
        name="security_audit_merge_units", toolset="security-audit",
        schema=_schema(
            "security_audit_merge_units",
            "Step 2 of a full audit. Checks each unit reviewer's reply, then writes findings.json, "
            "baseline.json and report.md (plus optional SARIF). Pass one results dir per unit "
            "pass: a second dir is a second unit pass, merged with one finding per defect. "
            "check_packets writes the second-check prompts; verdicts applies their replies.",
            {"plan": {"type": "string", "description": "plan.json (default: <run>/plan/plan.json)"},
             "results": {"type": "array", "items": {"type": "string"},
                         "description": "Dirs holding <unit-id>.json/.md/.txt (default: <run>/results)"},
             "out": {"type": "string", "description": "Output dir (default: <run>/report)"},
             "repo": {"type": "string"},
             "run": {"type": "string"},
             "baseline": {"type": "string", "description": "Carry forward the findings of unchanged units"},
             "model": {"type": "string", "description": "Reviewer model id, when not started by run-agents"},
             "effort": {"type": "string"},
             "sarif": {"type": "string", "description": "Write SARIF 2.1.0 here"},
             "show_low": {"type": "string", "enum": ["high", "medium", "low"]},
             "check_packets": {"type": "string", "description": "Dir for the second-check prompts"},
             "verdicts": {"type": "string", "description": "Dir of second-check replies (check-001.json…)"},
             "check_severity": {"type": "string", "enum": ["critical", "high", "medium", "low"]},
             "timeout_s": {"type": "integer"}}),
        handler=_wrap(_h_merge_units))

    ctx.register_tool(
        name="security_audit_cross_unit", toolset="security-audit",
        schema=_schema(
            "security_audit_cross_unit",
            "The cross-unit pass. Step 1 (report + plan): writes prompts that give an agent all "
            "unit results and a slice of the open items (leads, open conditions, inferred steps), "
            "plus the security properties the repo's docs state. Step 2 (packets + replies): "
            "merges the agents' answers into cross-unit.json/md. Round 2: unresolved + context.",
            {"report": {"type": "string", "description": "findings.json (default: <run>/report/findings.json)"},
             "plan": {"type": "string", "description": "Step 1: plan.json"},
             "packets": {"type": "string", "description": "Step 2: dir of prompts from step 1"},
             "replies": {"type": "string", "description": "Step 2: dir of the agents' replies"},
             "out": {"type": "string", "description": "Output dir (default: <run>/cross)"},
             "repo": {"type": "string"},
             "run": {"type": "string"},
             "context": {"type": "array", "items": {"type": "string"},
                         "description": "Other repositories the agents may read (round 2)"},
             "budget": {"type": "integer", "description": "Tool calls per agent (default 60)"},
             "max_items": {"type": "integer", "description": "Items per prompt (default 40)"},
             "unresolved": {"type": "string", "description": "Round 2: the previous cross-unit.json"},
             "advisories": {"type": "string", "description": "deps.json: reachability items instead of audit items"},
             "dep_sources": {"type": "string", "description": "deps.json of the sources unpacked for reachability"},
             "timeout_s": {"type": "integer"}}),
        handler=_wrap(_h_cross_unit))

    ctx.register_tool(
        name="security_audit_final_report", toolset="security-audit",
        schema=_schema(
            "security_audit_final_report",
            "Joins every step of a run into one ranked FINAL-REPORT.md + final.json: findings "
            "(with the second check's verdict), primitives, facts for the owners, refuted items, "
            "and the gaps. Repeated runs merge with also=[dir2, ...] — one finding per defect, "
            "naming which run found it. Runs no agent.",
            {"out": {"type": "string", "description": "Audit dir (default: the run dir)"},
             "repo": {"type": "string"},
             "run": {"type": "string"},
             "also": {"type": "array", "items": {"type": "string"},
                      "description": "Other audit dirs of the same repo (repeated runs)"},
             "timeout_s": {"type": "integer"}}),
        handler=_wrap(_h_final_report))

    ctx.register_tool(
        name="security_audit_scan_deps", toolset="security-audit",
        schema=_schema(
            "security_audit_scan_deps",
            "Dependency check: reads 16 lockfile/manifest formats and lists every locked package. "
            "advisories/outdated/fetch_sources send public package names to OSV/registries and "
            "require approve_network=true (the skill asks the operator first). Writes deps.json + "
            "deps.md for the reachability pass.",
            {"repo": {"type": "string"},
             "out": {"type": "string", "description": "Output dir (default: <run>/deps)"},
             "run": {"type": "string"},
             "advisories": {"type": "boolean", "description": "Ask OSV for advisories (network)"},
             "outdated": {"type": "boolean", "description": "Ask registries for newer releases (network)"},
             "fetch_sources": {"type": "string", "description": "Download+unpack advisory sources here (network)"},
             "approve_network": {"type": "boolean", "description": "The operator approved the network steps"},
             "timeout_s": {"type": "integer"}}),
        handler=_wrap(_h_scan_deps))

    ctx.register_tool(
        name="security_audit_diff_packet", toolset="security-audit",
        schema=_schema(
            "security_audit_diff_packet",
            "Diff review step 1. Builds ONE self-contained prompt for one change: the review "
            "rules, the attack classes the changed files select, the repo's threat model, the "
            "diff, and (with baseline) the findings the last audit already has in those files. "
            "Writes the packet and a meta file; coverage in the meta names any changed lines the "
            "packet could not hold.",
            {"repo": {"type": "string"},
             "base": {"type": "string", "description": "Target branch/commit (default: CI env, origin/HEAD, origin/main…)"},
             "head": {"type": "string", "description": "Reviewed commit, or WORKTREE (default HEAD)"},
             "out": {"type": "string", "description": "Packet path (default: <run>/diff/packet.md)"},
             "run": {"type": "string"},
             "meta": {"type": "string", "description": "Meta file for gate (default: <run>/diff/packet.meta.json)"},
             "threat_model": {"type": "string", "description": "Repo-relative threat model path"},
             "baseline": {"type": "string", "description": "baseline.json of the last audit"},
             "max_diff_bytes": {"type": "integer", "description": "Diff budget in the packet (default 160000)"},
             "context_lines": {"type": "integer", "description": "Context lines per hunk (default 8)"},
             "budget": {"type": "integer", "description": "Tool-call budget (default computed 8..40)"},
             "org_context": {"type": "string"},
             "no_line_numbers": {"type": "boolean"},
             "symlinks": {"type": "string", "enum": ["accept", "skip"]},
             "timeout_s": {"type": "integer"}}),
        handler=_wrap(_h_diff_packet))

    ctx.register_tool(
        name="security_audit_diff_gate", toolset="security-audit",
        schema=_schema(
            "security_audit_diff_gate",
            "Diff review step 2 (the CI gate). Checks the reviewer's JSON, writes a merge-request "
            "comment, SARIF and GitLab Code Quality reports, and returns the gate status: 0 pass, "
            "1 blocking finding, 4 partial (packet missed changed lines), 2 malformed output. "
            "This is the same exit contract the CI examples use, so a pipeline can read it "
            "verbatim.",
            {"input": {"type": "string", "description": "The reviewer's reply (JSON, text containing it, or a CLI envelope)"},
             "meta": {"type": "string", "description": "packet.meta.json from diff_packet"},
             "repo": {"type": "string"},
             "run": {"type": "string"},
             "fail_on": {"type": "string", "enum": ["critical", "high", "medium", "low", "never"]},
             "min_confidence": {"type": "string", "enum": ["high", "medium", "low"]},
             "scope": {"type": "string", "enum": ["any", "file", "hunk"]},
             "show_low": {"type": "string", "enum": ["high", "medium", "low"]},
             "markdown": {"type": "string", "description": "Comment path (default <run>/diff/review.md)"},
             "sarif": {"type": "string"},
             "codequality": {"type": "string"},
             "json_out": {"type": "string"},
             "github_annotations": {"type": "boolean", "description": "Print workflow annotations"},
             "allow_partial": {"type": "boolean", "description": "Pass even when the packet missed changed lines"},
             "check_packet": {"type": "string", "description": "Write the second-check prompt here"},
             "packet": {"type": "string", "description": "The packet (gives the checker its threat model)"},
             "verdicts": {"type": "string", "description": "The checker's reply for the second check"},
             "timeout_s": {"type": "integer"}},
            required=["input"]),
        handler=_wrap(_h_diff_gate))

    ctx.register_tool(
        name="security_audit_validate_findings", toolset="security-audit",
        schema=_schema(
            "security_audit_validate_findings",
            "Validate the SIX-PHASE audit's findings.json against report-schema.json: an array of "
            "records (verdict/fingerprint/trace/evidence), as VALIDATION-AND-REPORTING.md defines "
            "it. With repo, every trace/evidence location is also checked against the source. A "
            "unit-review report/findings.json is a different shape and needs no validator — "
            "merge_units already checked it (this tool says so instead of failing obscurely).",
            {"path": {"type": "string", "description": "Path to findings.json"},
             "repo": {"type": "string", "description": "Check trace/evidence locations against this checkout"},
             "timeout_s": {"type": "integer"}},
            required=["path"]),
        handler=_wrap(_h_validate_findings))

    ctx.register_tool(
        name="security_audit_validate_coverage", toolset="security-audit",
        schema=_schema(
            "security_audit_validate_coverage",
            "Validate a coverage-ledger.json (six-phase audit): every starting/reviewed path "
            "exists, the candidate fingerprints match the findings file, and no live unit is "
            "owned by the parent agent.",
            {"path": {"type": "string", "description": "Path to coverage-ledger.json"},
             "repo": {"type": "string"},
             "findings": {"type": "string", "description": "findings.json whose fingerprints must match"},
             "parent": {"type": "string", "description": "Parent agent id (must own no live unit)"},
             "skill": {"type": "string", "description": "Skill dir whose block names are checked"},
             "timeout_s": {"type": "integer"}},
            required=["path"]),
        handler=_wrap(_h_validate_coverage))

    ctx.register_tool(
        name="security_audit_delegate", toolset="security-audit",
        schema=_schema(
            "security_audit_delegate",
            "Starts one read-only reviewer agent process per prompt file (upstream's driver for "
            "harnesses without sub-agents). In a Hermes session prefer delegate_task and only use "
            "this to drive a harness CLI. Requires approve=true — it spawns processes and spends "
            "model tokens.",
            {"harness": {"type": "string", "enum": ["opencode", "claude", "codex", "agy", "command"]},
             "packets": {"type": "string", "description": "Dir of prompt files (*.md = one agent each)"},
             "replies": {"type": "string", "description": "Dir for one reply per prompt"},
             "repo": {"type": "string"},
             "marker": {"type": "string", "description": "The line after which the prompt's data starts"},
             "model": {"type": "string", "description": "Model id as the harness names it"},
             "command": {"type": "string", "description": "For harness=command: the command line with {prompt_file}/{prompt}/{model}/{workdir}"},
             "launcher": {"type": "string", "description": "For agy/claude/codex: the launcher command"},
             "effort": {"type": "string", "description": "Reasoning effort for every agent (default high)"},
             "approve": {"type": "boolean", "description": "The operator approved spawning agents"},
             "timeout_s": {"type": "integer"}},
            required=["harness", "packets", "replies", "approve"]),
        handler=_wrap(_h_delegate))

    ctx.register_tool(
        name="security_audit_selftest", toolset="security-audit",
        schema=_schema(
            "security_audit_selftest",
            "Run the vendored skill's own test suites (18 files, ~525 assertions) and report "
            "pass/fail per file. This is the regression proof that a vendored upgrade did not "
            "break the tree — run it after any sync, and before trusting a new upstream commit.",
            {"files": {"type": "array", "items": {"type": "string"},
                       "description": "Only these test files (default: all)"},
             "timeout_s": {"type": "integer", "description": "Per-file timeout (default 900)"}}),
        handler=_wrap(_h_selftest))

    ctx.register_tool(
        name="security_audit_runs", toolset="security-audit",
        schema=_schema(
            "security_audit_runs",
            "Inventory the audit runs in the workspace for a repository: which steps produced "
            "artifacts (plan/report/cross/deps/diff/final), unit count, finding count. Use it "
            "before continuing a run so a later step writes into the run it belongs to.",
            {"repo": {"type": "string"}}),
        handler=_wrap(_h_runs))

    def _cmd_security_audit(args: str = "") -> str:
        """`/security-audit [repo]` — readiness line, and the next command to run."""
        target = args.strip() or None
        try:
            status = _h_status(target)
        except Exception as exc:  # pragma: no cover - command surface
            return f"security-audit: {exc}"
        if not status.get("ok"):
            return f"security-audit: {status.get('message', 'unavailable')} {status.get('hint', '')}".strip()
        node = status["node"]
        skill = status["skill"]
        lines = [
            f"security-audit ready — node {node['version']} ({node['path']})",
            f"  skill: {skill['dir']} ({skill['files']} files"
            + (f", upstream {skill['vendor']['commit'][:12]}" if skill.get("vendor") else "") + ")",
            f"  workspace: {status['workspace']['root']}",
        ]
        guard = status.get("guard") or {}
        if guard.get("available"):
            lines.append(f"  guard: verdict {guard['verdict']} with {guard['findings']} findings "
                         f"(expected for a security skill; does not block loading)")
        if status.get("target"):
            t = status["target"]
            lines.append(f"  target: {t['repo']} · threat model: "
                         f"{', '.join(t['threat_model']) or 'none'} · lockfiles: "
                         f"{', '.join(t['lockfiles']) or 'none'} · runs: {', '.join(t['runs']) or 'none'}")
        lines.append("  next: security_audit_advise(repo=...) → show the plan → "
                     "security_audit_plan_units")
        return "\n".join(lines)

    ctx.register_command(name="security-audit",
                         description="Security audit stack readiness and next step "
                                     "(Cloudflare skill + deterministic tools)",
                         handler=_cmd_security_audit)

    return {"name": "hermes-cloudflare-audit"}
