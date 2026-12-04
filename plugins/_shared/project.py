"""
_shared/project.py — one project-root resolver for the code-intelligence plugins.

WHY
---
semble, codegraph and graphify each answer questions about "the codebase", and
each has its own way of deciding *which* codebase:

  semble_search   repo=      (else cwd)
  codegraph_*     project=   (else os.getcwd())
  graphify_*      repo=      (else HERMES_GRAPHIFY_GRAPH or cwd)

Three names for one concept, all defaulting to the process working directory. In
a gateway-hosted session that directory is the Hermes home, not the repository
being worked on, so a plainly-worded call either refuses ("160000 files"), fails
("not initialized") or worse, starts a background build of the user's home. The
model then falls back to grep and the plugin looks idle.

This module makes the choice the same everywhere and deterministic:

    explicit project_dir (or the tool's legacy alias)
      -> plugin/global environment variable
      -> git root of the working directory
      -> the working directory itself

and refuses a bare home rather than indexing it.

USAGE
-----
    from _shared.project import resolve_project, ProjectResolutionError

    path = resolve_project(named=args.get("project_dir") or args.get("repo"))
    path = resolve_project(named=None, env_keys=("HERMES_SEMBLE_REPO",))
"""

from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path
from typing import Iterable, Optional

__all__ = ["resolve_project", "ProjectResolutionError", "describe_resolution"]


class ProjectResolutionError(ValueError):
    """The project a tool should work on cannot be determined safely."""


_GIT_ROOT_CACHE: dict = {}
_CACHE_LOCK = threading.Lock()

#: Directories that are a person's home (or the agent's home) rather than a
#: project. Indexing one is never what the caller meant.
_HOME_DENY = ("{home}", "{home}/.hermes")


def _expand(value: str) -> Optional[Path]:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return Path(os.path.expanduser(text)).resolve()
    except (OSError, RuntimeError):
        return None


def _is_home(path: Path) -> bool:
    home = Path(os.path.expanduser("~")).resolve()
    if path == home:
        return True
    # the agent's own home is the common wrong default in gateway sessions
    hermes_home = Path(os.environ.get("HERMES_HOME", str(home / ".hermes"))).resolve()
    return path == hermes_home


def _git_root(start: Path) -> Optional[Path]:
    key = str(start)
    with _CACHE_LOCK:
        if key in _GIT_ROOT_CACHE:
            return _GIT_ROOT_CACHE[key]
    root: Optional[Path] = None
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(start),
            capture_output=True,
            text=True,
            timeout=5,
            stdin=subprocess.DEVNULL,
        )
        if done.returncode == 0 and done.stdout.strip():
            root = Path(done.stdout.strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        root = None
    with _CACHE_LOCK:
        _GIT_ROOT_CACHE[key] = root
    return root


def resolve_project(
    named: Optional[str] = None,
    *,
    env_keys: Iterable[str] = (),
    cwd: Optional[str] = None,
    allow_home: bool = False,
) -> str:
    """Return the absolute project directory to work on, or raise.

    `named` is whatever the caller passed (``project_dir`` and each plugin's
    legacy alias). A named value that does not exist is an error, not a silent
    fallback: a typo must not turn into "indexed my home directory instead".
    """
    explicit = _expand(named or "")
    if explicit is not None:
        if not explicit.is_dir():
            raise ProjectResolutionError(
                f"project_dir {explicit} is not a directory; pass the folder that holds the code"
            )
        if not allow_home and _is_home(explicit):
            raise ProjectResolutionError(
                f"project_dir {explicit} is a home directory, not a project. Pass the repository "
                "you are working on (for example /home/you/src/myrepo) — code-intelligence tools "
                "refuse to index a home tree."
            )
        return str(explicit)

    for key in env_keys:
        value = os.environ.get(key, "").strip()
        candidate = _expand(value)
        if candidate is not None and candidate.is_dir():
            return str(candidate)

    base = Path(cwd or os.getcwd())
    try:
        base = base.resolve()
    except (OSError, RuntimeError):
        base = Path(os.getcwd())

    if base.is_file():
        base = base.parent

    git_root = _git_root(base)
    if git_root is not None:
        return str(git_root)

    if not allow_home and _is_home(base):
        raise ProjectResolutionError(
            f"no project_dir was given and the working directory ({base}) is a home directory. "
            "Pass project_dir (alias: repo / project) with the repository path: a gateway session "
            "runs in the Hermes home, not in the repository you are working on."
        )
    return str(base)


def describe_resolution(named: Optional[str] = None, *, env_keys: Iterable[str] = (), cwd: Optional[str] = None) -> dict:
    """Same resolution, but reports how it was decided (for status tools/tests)."""
    try:
        path = resolve_project(named, env_keys=env_keys, cwd=cwd)
        source = "argument" if (named or "").strip() else ("env" if any(os.environ.get(k) for k in env_keys) else "cwd/git")
        return {"ok": True, "path": path, "source": source}
    except ProjectResolutionError as exc:
        return {"ok": False, "error": str(exc)}
