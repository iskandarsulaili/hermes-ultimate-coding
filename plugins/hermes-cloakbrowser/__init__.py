"""
hermes-cloakbrowser — Stealth browser automation for Hermes via CloakBrowser.

Provides a browser instance with:
- Fingerprint rotation (user agent, platform, timezone, locale, WebRTC)
- Proxy support (SOCKS5, HTTP)
- Humanized interaction (Bezier mouse, realistic typing)
- CDP-based automation (navigate, screenshot, HTML, click, type)

ARCHITECTURE:
  Manages a patched Chromium process as a managed subprocess (same pattern as
  the LSP plugin manages language servers). The CloakBrowser npm package handles
  binary download, fingerprint injection via Chromium flags, and stealth patches.

  The plugin spawns Node.js to run a small CDP server script, then connects
  via Python's websockets library to the Chrome DevTools Protocol endpoint.

THREAD SAFETY:
  All browser state (process handle, CDP connection) is protected by a lock.
  The WebSocket reader runs in a daemon thread.

ENVIRONMENT VARIABLES:
  HERMES_CLOAKBROWSER_PORT=9222     CDP port (default: auto-allocate)
  HERMES_CLOAKBROWSER_FINGERPRINT=   Random seed (omit for random)
  HERMES_CLOAKBROWSER_PROXY=         Proxy URL (socks5://user:pass@host:port)
  HERMES_CLOAKBROWSER_VIEWPORT=      1920x1080
  HERMES_CLOAKBROWSER_HEADLESS=true  Run headless
  HERMES_CLOAKBROWSER_TIMEOUT=30     Default navigation timeout (seconds)
"""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import signal
import tempfile
import urllib.error
import urllib.request
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# ── Configuration ───────────────────────────────────────────────────────────
def _env_int(key: str, default: int) -> int:
    """Coerce an env var to int, falling back to default on garbage. Never raises."""
    try:
        return int(os.environ.get(key, str(default)))
    except (ValueError, TypeError):
        return default


_DEFAULT_PORT = _env_int("HERMES_CLOAKBROWSER_PORT", 0)  # 0 = auto
_DEFAULT_TIMEOUT = _env_int("HERMES_CLOAKBROWSER_TIMEOUT", 30)
_START_TIMEOUT_S = _env_int("HERMES_CLOAKBROWSER_START_TIMEOUT", 30)
_CDP_RECV_TIMEOUT = _env_int("HERMES_CLOAKBROWSER_CDP_TIMEOUT", 30)


def _to_int(raw: Any, default: int) -> int:
    """Coerce an arg to int, falling back to default on garbage. Never raises."""
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default
_DEFAULT_VIEWPORT = os.environ.get("HERMES_CLOAKBROWSER_VIEWPORT", "1920x1080")
_DEFAULT_HEADLESS = os.environ.get("HERMES_CLOAKBROWSER_HEADLESS", "true").lower() == "true"


def _syslib_dirs() -> List[str]:
    """Directories holding Chromium's shared-library dependencies, if not installed system-wide.

    Chromium needs libatk/libcairo/libpango/libgbm/... . On a host without them the
    browser dies at exec with ``error while loading shared libraries: libatk-1.0.so.0``
    and the plugin surfaced only "(launcher wrote nothing to stderr)", because the
    dynamic loader fails BEFORE any JavaScript runs — so nothing reaches Chromium's
    own stderr either. An existing system install is always preferred; the private
    fallbacks exist for hosts where these cannot be installed.
    """
    explicit = os.environ.get("HERMES_CLOAKBROWSER_SYSLIBS", "").strip()
    candidates = [explicit] if explicit else [
        str(Path.home() / ".cloakbrowser" / "syslibs" / "usr" / "lib" / "x86_64-linux-gnu"),
        str(Path.home() / ".cloakbrowser" / "syslibs" / "lib" / "x86_64-linux-gnu"),
    ]
    return [d for d in candidates if d and os.path.isdir(d)]


def _browser_env() -> Dict[str, str]:
    """Environment for the Node/browser launcher, with LD_LIBRARY_PATH extended.

    Prepended, never replaced: whatever the operator already set keeps working, and a
    system directory present in the existing value still wins for the libraries it has.
    """
    env = dict(os.environ)
    libs = _syslib_dirs()
    if libs:
        existing = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = os.pathsep.join(libs + ([existing] if existing else []))
    return env


def _find_free_port() -> int:
    """Find a free TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ── Licence-free CDP fallback ────────────────────────────────────────────────
# CloakBrowser's npm package is licence-gated: without a key its launcher throws
# CloakBrowserLicenseError before any browser starts, which used to leave all six
# tools dead. Every tool in this plugin speaks plain CDP, so when no key is present
# we can still drive a real Chromium — same protocol, same tools, only the stealth
# fingerprinting layer is absent. Honest by construction: the engine is reported in
# status/health, and a licence (CLOAKBROWSER_LICENSE_KEY or `cloakbrowser login`)
# always takes precedence.
_FALLBACK_ENABLED = os.environ.get("HERMES_CLOAKBROWSER_ALLOW_FALLBACK", "1").strip().lower() not in {
    "0", "false", "no", "off",
}


def _licence_blocked(detail: str) -> bool:
    """True when the failure is CloakBrowser's licence gate (not a real launch bug)."""
    low = (detail or "").lower()
    return "license" in low or "licence" in low


def _find_fallback_chromium() -> Optional[str]:
    """Locate a Chromium to drive over CDP when CloakBrowser cannot start.

    Prefers the Playwright-pinned build (already installed for other tooling in this
    environment), then any system Chrome/Chromium on PATH.
    """
    explicit = os.environ.get("HERMES_CLOAKBROWSER_FALLBACK_BINARY", "").strip()
    if explicit and Path(explicit).is_file():
        return explicit
    roots = [
        Path.home() / ".cache" / "ms-playwright",
        Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")) if os.environ.get("PLAYWRIGHT_BROWSERS_PATH") else None,
    ]
    for root in [r for r in roots if r]:
        # Playwright has shipped both chrome-linux/ and chrome-linux64/ layouts.
        for pattern in ("chromium-*/chrome-linux64/chrome", "chromium-*/chrome-linux/chrome"):
            for candidate in sorted(root.glob(pattern), reverse=True):
                if candidate.is_file():
                    return str(candidate)
        for candidate in sorted(root.glob("chromium_headless_shell-*/chrome-linux*/headless_shell"), reverse=True):
            if candidate.is_file():
                return str(candidate)
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _fallback_profile_dir() -> str:
    """Private user-data dir for the fallback browser (never the user's real profile)."""
    base = Path(os.environ.get("HERMES_CLOAKBROWSER_STATE_DIR", str(Path.home() / ".cloakbrowser")))
    base.mkdir(parents=True, exist_ok=True)
    return tempfile.mkdtemp(prefix="cdp-fallback-", dir=str(base))


# ── Process management (like LSP plugin manages language servers) ───────────
class _CloakBrowserManager:
    """Manages the CloakBrowser subprocess lifecycle and CDP connection.

    Singleton pattern — one browser per Hermes session.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._process: Optional[subprocess.Popen] = None
        self._port: int = 0
        self._ws_url: Optional[str] = None
        # Which engine is actually serving CDP: "cloakbrowser" (stealth, licensed) or
        # "chromium-cdp-fallback" (licence-free plain Chromium). Reported in health so a
        # caller never has to GUESS whether a session is stealth-capable.
        self._engine: str = "cloakbrowser"
        self._profile_dir: Optional[str] = None
        self._ws_conn: Any = None  # Persistent WebSocket connection
        self._msg_id: int = 0
        self._stopped = False
        self._node_path: Optional[str] = None
        self._npm_checked = False

    # ── Node.js / npm JIT check ──────────────────────────────────────────
    def _ensure_node(self) -> Optional[str]:
        """Verify Node.js and cloakbrowser package are available. Returns error or None."""
        if self._node_path:
            return None

        try:
            result = subprocess.run(
                ["node", "--version"],
                capture_output=True, text=True, timeout=10,
            )
            if result.returncode != 0:
                return "Node.js not found — install Node.js 20+"
            node_path = "node"
            logger.info("Node.js available: %s", result.stdout.strip())
        except FileNotFoundError:
            return "Node.js not found — install Node.js 20+"
        except subprocess.TimeoutExpired:
            return "Node.js check timed out"

        # Check if cloakbrowser npm package is installed
        try:
            result = subprocess.run(
                [node_path, "-e", "import('cloakbrowser').then(() => process.exit(0)).catch(e => { console.error(e.message); process.exit(1); })"],
                capture_output=True, text=True, timeout=10,
            )
            if result.returncode != 0:
                # Try installing it
                logger.info("cloakbrowser npm package not found — installing...")
                install = subprocess.run(
                    ["npm", "install", "cloakbrowser@latest", "playwright-core", "websocket"],
                    capture_output=True, text=True, timeout=120,
                    cwd=str(Path(__file__).resolve().parent),
                )
                if install.returncode != 0:
                    return f"npm install failed: {install.stderr[:500]}"
                logger.info("cloakbrowser installed successfully")
                # Ensure Playwright browsers are installed
                try:
                    pw_install = subprocess.run(
                        ["npx", "playwright", "install", "chromium"],
                        capture_output=True, text=True, timeout=120,
                        cwd=str(Path(__file__).resolve().parent),
                    )
                    if pw_install.returncode == 0:
                        logger.info("Playwright Chromium installed")
                    else:
                        logger.warning("Playwright install: %s", pw_install.stderr[:200])
                except Exception as e:
                    logger.warning("Playwright install skipped: %s", e)
        except subprocess.TimeoutExpired:
            return "npm install timed out"

        # All checks passed — cache the node path
        self._node_path = node_path

        return None

    # ── Browser lifecycle ─────────────────────────────────────────────────
    def start(self, fingerprint: Optional[str] = None, proxy: Optional[str] = None) -> str:
        """Start a CloakBrowser instance. Returns the CDP WebSocket URL on success.

        Raises RuntimeError on failure.
        """
        if self._process and self._process.poll() is None:
            return f"Browser already running on port {self._port}"

        with self._lock:
            err = self._ensure_node()
            if err:
                raise RuntimeError(err)

            port = _DEFAULT_PORT if _DEFAULT_PORT else _find_free_port()

            # Build the Node.js script that launches CloakBrowser
            # Uses the EXACT API from cloakbrowser npm package:
            #   launch() returns Playwright Browser directly (browser.wsEndpoint(), not browser.browser.wsEndpoint())
            #   Proxy is passed as a string URL or Playwright proxy config object
            proxy_str = f"'{proxy}'" if proxy else "undefined"
            script = f"""\
(async () => {{
const {{ launch }} = await import('cloakbrowser');

const browser = await launch({{
    headless: {str(_DEFAULT_HEADLESS).lower()},
    args: ['--remote-debugging-port={port}'],
    {'fingerprint: ' + repr(fingerprint) + ',' if fingerprint else ''}
    proxy: {proxy_str},
    viewport: {{ width: {_DEFAULT_VIEWPORT.split('x')[0]}, height: {_DEFAULT_VIEWPORT.split('x')[1]} }},
}});
// Playwright Browser2 no longer exposes wsEndpoint() publicly
// Use the port we passed in launch args instead
console.log('CDP_ENDPOINT=ws://127.0.0.1:{port}');
console.log('BROWSER_READY=true');

// Keep alive until stdin closes or SIGTERM
process.stdin.on('data', () => {{}});
process.on('SIGTERM', () => browser.close().then(() => process.exit(0)));
}})();
"""
            try:
                self._process = subprocess.Popen(
                    [self._node_path, "-e", script],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    cwd=str(Path(__file__).resolve().parent),
                    # Chromium's shared-library deps must be resolvable or it dies at
                    # exec before any JS runs (see _browser_env).
                    env=_browser_env(),
                    # Own process group: the launcher spawns a browser, and
                    # signalling only the direct child leaves those grandchildren
                    # alive holding the stdout/stderr pipes open — which both
                    # leaks processes and stops communicate() from ever seeing
                    # EOF. Killing the group fixes both.
                    start_new_session=(os.name == "posix"),
                )

                # Wait for the CDP endpoint URL.
                #
                # The launch banner is read on a pump thread rather than by
                # calling readline() directly: readline() on a pipe blocks with
                # no timeout, and the loop condition is only evaluated between
                # iterations, so a node process that starts but prints nothing
                # would hang here forever despite the timeout below. Draining
                # through a queue makes the deadline real.
                start_time = time.time()
                timeout = _START_TIMEOUT_S
                cdp_url = None
                ready = False

                lines: "queue.Queue[Optional[str]]" = queue.Queue()

                def _pump(stream, sink: "queue.Queue[Optional[str]]") -> None:
                    try:
                        for raw in stream:
                            sink.put(raw)
                    except Exception:  # stream closed under us on kill
                        pass
                    finally:
                        sink.put(None)  # sentinel: EOF

                threading.Thread(
                    target=_pump,
                    args=(self._process.stdout, lines),
                    name="cloakbrowser-stdout",
                    daemon=True,
                ).start()

                while True:
                    remaining = timeout - (time.time() - start_time)
                    if remaining <= 0:
                        break
                    try:
                        line = lines.get(timeout=remaining)
                    except queue.Empty:
                        break
                    if line is None:  # process closed stdout
                        break
                    line = line.strip()
                    if line.startswith("CDP_ENDPOINT="):
                        cdp_url = line.split("=", 1)[1]
                    elif line.startswith("BROWSER_READY"):
                        ready = True
                    if cdp_url and ready:
                        break

                if not cdp_url:
                    raise RuntimeError(
                        f"Browser failed to start: {self._drain_stderr()[:500]}"
                    )

                self._port = port
                # cdp_url is the bare ws://host:port the launcher printed; the
                # connectable endpoint has to be resolved from DevTools.
                resolved = self._resolve_cdp_ws(port, start_time + timeout)
                self._ws_url = resolved or cdp_url
                if resolved:
                    logger.info("Resolved CDP endpoint: %s", resolved)
                logger.info("Browser started: PID=%s, CDP=%s", self._process.pid if self._process else "?", cdp_url)
                return cdp_url

            except Exception as e:
                # Licence gate (not a launch bug): fall back to a plain Chromium over CDP so the
                # six tools stay usable. A licence, when present, always wins — this only runs
                # after CloakBrowser itself refused to start.
                if _licence_blocked(str(e)) and _FALLBACK_ENABLED:
                    logger.warning(
                        "CloakBrowser licence unavailable — starting the licence-free CDP fallback "
                        "(plain Chromium: tools work, stealth fingerprinting does not).")
                    self._cleanup()
                    try:
                        return self._launch_cdp_fallback(
                            _DEFAULT_PORT if _DEFAULT_PORT else _find_free_port())
                    except Exception as fallback_error:
                        raise RuntimeError(
                            f"Failed to start browser: {e} "
                            f"(licence-free CDP fallback also failed: {fallback_error})") from fallback_error
                self._cleanup()
                raise RuntimeError(f"Failed to start browser: {e}")

    def _launch_cdp_fallback(self, port: int, _retry: bool = True) -> str:
        """Start a plain Chromium with a CDP endpoint (no CloakBrowser licence needed).

        Same protocol as the managed browser, so navigate/screenshot/html/close keep working
        unchanged. Reports ``engine="chromium-cdp-fallback"`` in health so callers can tell a
        stealth session from this one instead of assuming.
        """
        binary = _find_fallback_chromium()
        if not binary:
            raise RuntimeError(
                "no CloakBrowser licence and no local Chromium found — set "
                "CLOAKBROWSER_LICENSE_KEY (free key: `cloakbrowser login`) or install Chromium / "
                "HERMES_CLOAKBROWSER_FALLBACK_BINARY")
        profile = _fallback_profile_dir()
        self._profile_dir = profile
        width, _, height = _DEFAULT_VIEWPORT.partition("x")
        base_args = [
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-dev-shm-usage",
            "--window-size=" + f"{width or 1920},{height or 1080}",
        ]
        if _DEFAULT_HEADLESS:
            base_args.append("--headless=new")

        # Try WITH the sandbox first: it is the security boundary that matters when this
        # browser renders untrusted pages. Only if Chromium refuses to start because
        # unprivileged user namespaces are unavailable (Ubuntu 23.10+/AppArmor — a known
        # distro-level restriction, and the same case Playwright's own containers handle)
        # retry once with --no-sandbox, which is safe-ish here: throwaway profile, no
        # user data, no logged-in session.
        last_error = ""
        for extra in ([], ["--no-sandbox"]):
            self._process = subprocess.Popen(
                [binary, *base_args, *extra],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=_browser_env(),
                start_new_session=(os.name == "posix"),
            )
            self._port = port
            self._engine = "chromium-cdp-fallback"
            deadline = time.time() + _START_TIMEOUT_S
            resolved = None
            while time.time() < deadline and self._process.poll() is None:
                resolved = self._resolve_cdp_ws(port, deadline)
                if resolved:
                    break
                time.sleep(0.2)
            if resolved:
                self._ws_url = resolved
                logger.info("Fallback Chromium started%s: PID=%s, CDP=%s",
                            " (--no-sandbox)" if extra else "", self._process.pid, resolved)
                return resolved
            last_error = self._drain_stderr()[:400]
            self._cleanup()
            if "No usable sandbox" not in last_error and "sandbox" not in last_error.lower():
                break  # a different failure — retrying with --no-sandbox will not help
        # TOCTOU: _find_free_port() binds-then-releases, so another process can take the port before
        # Chromium does. One retry on a fresh port turns that race into a slow start instead of an error.
        if _retry and ("bind" in last_error.lower() or "address already in use" in last_error.lower()):
            logger.warning("fallback Chromium could not bind :%s — retrying on a fresh port", port)
            return self._launch_cdp_fallback(_find_free_port(), _retry=False)
        raise RuntimeError(f"fallback Chromium did not expose CDP on :{port} — {last_error}")

    def stop(self) -> None:
        """Stop the browser process and close CDP connection."""
        with self._lock:
            self._close_ws()
            self._cleanup()

    def _close_ws(self) -> None:
        """Close the persistent WebSocket connection."""
        if self._ws_conn:
            try:
                self._ws_conn.close()
            except Exception:
                pass
            self._ws_conn = None

    def _ensure_ws(self) -> Any:
        """Get or create a persistent WebSocket connection to the CDP endpoint."""
        import websockets.sync.client

        if self._ws_conn:
            try:
                # Quick health check — try a ping (not a full CDP command)
                self._ws_conn.ping()
                return self._ws_conn
            except Exception:
                # Connection died, reconnect
                self._close_ws()

        if not self._ws_url:
            raise RuntimeError("Browser not running — call cloakbrowser_launch first")

        self._ws_conn = websockets.sync.client.connect(self._ws_url)
        return self._ws_conn

    def _send_cdp(self, method: str, params: Optional[Dict] = None,
                   session_id: Optional[str] = None) -> Dict:
        """Send a CDP command over the persistent connection and return the result."""
        self._msg_id += 1
        cmd = {
            "id": self._msg_id,
            "method": method,
            "params": params or {},
        }
        if session_id:
            cmd["sessionId"] = session_id

        import json as _json
        ws = self._ensure_ws()
        ws.send(_json.dumps(cmd))

        # CDP multiplexes asynchronous EVENTS onto the same socket as command
        # replies, so the next frame is very often not the answer to this
        # command. Reading one frame blindly meant Target.attachToTarget
        # returned the Target.attachedToTarget *event* instead of its result —
        # sessionId came back "", every later Page.* call went out without a
        # session, and the browser answered "'Page.enable' wasn't found".
        # Match on the request id and skip everything else.
        deadline = time.time() + _CDP_RECV_TIMEOUT
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise RuntimeError(
                    f"timed out after {_CDP_RECV_TIMEOUT}s waiting for a CDP reply to {method}"
                )
            try:
                raw = ws.recv(timeout=remaining)
            except TypeError:  # older websockets: recv() takes no timeout
                raw = ws.recv()
            try:
                message = _json.loads(raw)
            except (ValueError, TypeError):
                continue
            if message.get("id") != cmd["id"]:
                continue  # an event, or a reply to a different command
            if "error" in message:
                raise RuntimeError(f"CDP error: {message['error']}")
            return message.get("result", {})

    @staticmethod
    def _resolve_cdp_ws(port: int, deadline: float) -> Optional[str]:
        """Resolve the real CDP browser WebSocket endpoint for *port*.

        The launcher prints ``ws://127.0.0.1:<port>`` because Playwright's
        Browser2 API no longer exposes wsEndpoint(). That bare URL is not a CDP
        endpoint: the browser-level socket lives at
        ``/devtools/browser/<uuid>``, and connecting to the root path is
        rejected with HTTP 404 — which is why navigate/html/screenshot all
        failed even though the browser had started correctly.

        DevTools publishes the real URL over HTTP, so ask it. Polls until
        *deadline* because the HTTP endpoint comes up a moment after the port
        is bound.
        """
        url = f"http://127.0.0.1:{port}/json/version"
        last: Optional[str] = None
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(url, timeout=2) as resp:
                    data = json.loads(resp.read().decode("utf-8", "replace"))
                ws = data.get("webSocketDebuggerUrl")
                if ws:
                    return ws
                last = "no webSocketDebuggerUrl in /json/version"
            except (urllib.error.URLError, OSError, ValueError) as exc:
                last = f"{type(exc).__name__}: {exc}"
            time.sleep(0.25)
        logger.warning("could not resolve CDP endpoint on port %s: %s", port, last)
        return None

    @staticmethod
    def _kill_process_group(proc: "subprocess.Popen") -> None:
        """SIGKILL the launcher and everything it spawned. Never raises.

        Falls back to killing just the direct child when the process was not
        given its own group (non-POSIX, or it already exited).
        """
        if os.name == "posix":
            try:
                child_pgid = os.getpgid(proc.pid)
                own_pgid = os.getpgid(0)
                # Never signal our own group. If the launcher already exited and
                # its pid was recycled, or start_new_session did not take, this
                # pgid can be the HOST's — and SIGKILL to that takes down the
                # agent hosting the plugin, instantly and without a traceback.
                # _shared/procs.kill_tree and _shared/deps.py both guard this;
                # this helper did not.
                if child_pgid != own_pgid:
                    os.killpg(child_pgid, signal.SIGKILL)
                    return
            except (ProcessLookupError, PermissionError, OSError):
                pass
        try:
            proc.kill()
        except Exception:
            pass

    def _drain_stderr(self) -> str:
        """Read whatever the launcher wrote to stderr, without ever blocking.

        A plain ``stderr.read()`` waits for EOF, which never arrives while the
        node process is still alive — the exact situation in which this is
        called. Terminating first guarantees EOF, and communicate() is bounded
        so a wedged child cannot strand the caller (which holds ``_lock``).
        """
        proc = self._process
        if proc is None or proc.stderr is None:
            return "(no stderr captured)"
        try:
            if proc.poll() is None:
                self._kill_process_group(proc)
            _out, err = proc.communicate(timeout=5)
            text = (err or "").strip()
            if text:
                return text
            # A silent child is genuinely uninformative: the dynamic loader and Chromium's
            # own stderr both live one level down, so a missing shared library or a dead
            # browser leaves the launcher's pipe empty. Say so explicitly, and name the
            # one cause that is common on a headless host and otherwise invisible.
            if not _syslib_dirs():
                return (
                    "(launcher wrote nothing to stderr) — no browser libraries found in "
                    "$HERMES_CLOAKBROWSER_SYSLIBS or ~/.cloakbrowser/syslibs; Chromium exits "
                    "at exec without these (libatk/libcairo/libpango/libgbm/...). Install them "
                    "system-wide or extract the .deb packages into that directory."
                )
            return "(launcher wrote nothing to stderr)"
        except subprocess.TimeoutExpired:
            return "(timed out reading stderr)"
        except Exception as exc:  # never mask the original failure
            return f"(could not read stderr: {exc})"

    def _cleanup(self) -> None:
        if self._process:
            try:
                self._process.terminate()
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                # terminate() only signals the launcher; the browser it spawned
                # is in the same group and would otherwise survive.
                self._kill_process_group(self._process)
                try:
                    self._process.wait(timeout=2)
                except Exception:
                    pass
            except Exception:
                pass
            else:
                # Reap any grandchildren the launcher left behind on a clean exit.
                self._kill_process_group(self._process)
            self._process = None
        # Remove the fallback's throwaway profile so repeated launches never accumulate
        # browser profiles on disk (owner rule: no unbounded growth).
        if getattr(self, "_profile_dir", None):
            shutil.rmtree(self._profile_dir, ignore_errors=True)
            self._profile_dir = None
        self._port = 0
        self._ws_url = None

    def is_running(self) -> bool:
        """Check if the browser is still running."""
        if self._process and self._process.poll() is None:
            return True
        return False

    def health(self) -> Dict[str, Any]:
        """Return browser health status."""
        return {
            "running": self.is_running(),
            "port": self._port,
            "ws_url": self._ws_url,
            "process": self._process.pid if self._process else None,
            "engine": self._engine,
            "stealth": self._engine == "cloakbrowser",
        }


_manager = _CloakBrowserManager()


# ── CDP client helper ──────────────────────────────────────────────────────
def _cdp_send(method: str, params: Optional[Dict] = None,
               session_id: Optional[str] = None) -> Dict:
    """Send a CDP command via the manager's persistent connection."""
    return _manager._send_cdp(method, params, session_id)


def _get_first_target() -> Optional[str]:
    """Get the first page target ID from the browser."""
    targets = _cdp_send("Target.getTargets")
    targets_list = targets.get("targetInfos", [])
    page_targets = [t for t in targets_list if t.get("type") == "page"]
    if page_targets:
        return page_targets[0]["targetId"]
    return None


def _attach_to_target(target_id: str) -> str:
    """Attach to a target and return the session ID."""
    result = _cdp_send("Target.attachToTarget", {
        "targetId": target_id,
        "flatten": True,
    })
    return result.get("sessionId", "")


# ── Tool handlers ───────────────────────────────────────────────────────────
def _handle_cloakbrowser_launch(args: dict, **kwargs: Any) -> str:
    """Launch a CloakBrowser instance."""
    if _manager.is_running():
        return json.dumps({"status": "already_running", "ws_url": _manager._ws_url})

    try:
        cdp_url = _manager.start(
            fingerprint=args.get("fingerprint"),
            proxy=args.get("proxy"),
        )
        return json.dumps({"status": "started", "ws_url": cdp_url}, default=str)
    except RuntimeError as e:
        return json.dumps({"status": "error", "error": str(e)}, default=str)


def _handle_cloakbrowser_navigate(args: dict, **kwargs: Any) -> str:
    """Navigate to a URL and return the page content."""
    if not _manager.is_running():
        return json.dumps({"error": "Browser not running — call cloakbrowser_launch first"})

    url = args.get("url", "")
    if not url:
        return json.dumps({"error": "url is required"})

    try:
        # Create a new page via CDP
        target_id = args.get("target_id")
        if not target_id:
            target_id = _get_first_target()
        if not target_id:
            # Create a new page
            result = _cdp_send("Target.createTarget", {"url": "about:blank"})
            target_id = result.get("targetId")

        session_id = _attach_to_target(target_id)

        # Navigate
        _cdp_send("Page.enable", session_id=session_id)
        nav_result = _cdp_send("Page.navigate", {
            "url": url,
        }, session_id=session_id)

        # Check for navigation errors
        nav_error = nav_result.get("errorText")
        if nav_error:
            return json.dumps({
                "url": url,
                "error": f"Navigation failed: {nav_error}",
                "target_id": target_id,
            }, default=str)

        # Wait for page load by polling document.readyState
        # (Page.loadEventFired is a CDP event, not a command — can't call it via send)
        timeout = max(5, min(_to_int(args.get("timeout", _DEFAULT_TIMEOUT), _DEFAULT_TIMEOUT), 300))
        deadline = time.time() + timeout
        while time.time() < deadline:
            state = _cdp_send("Runtime.evaluate", {
                "expression": "document.readyState",
                "returnByValue": True,
            }, session_id=session_id)
            ready = state.get("result", {}).get("value", "")
            if ready == "complete":
                break
            time.sleep(0.5)

        # Get page title
        title_result = _cdp_send("Runtime.evaluate", {
            "expression": "document.title",
            "returnByValue": True,
        }, session_id=session_id)

        # Get page text
        text_result = _cdp_send("Runtime.evaluate", {
            "expression": "document.body.innerText",
            "returnByValue": True,
        }, session_id=session_id)

        title = title_result.get("result", {}).get("value", "")
        text = text_result.get("result", {}).get("value", "")

        return json.dumps({
            "url": url,
            "title": title,
            "target_id": target_id,
            "frame_id": nav_result.get("frameId", ""),
            "text_preview": text[:5000] if text else "",
            "text_length": len(text) if text else 0,
        }, default=str)

    except RuntimeError as e:
        return json.dumps({"error": str(e)}, default=str)


def _handle_cloakbrowser_screenshot(args: dict, **kwargs: Any) -> str:
    """Take a screenshot of the current page."""
    if not _manager.is_running():
        return json.dumps({"error": "Browser not running — call cloakbrowser_launch first"})

    try:
        target_id = args.get("target_id") or _get_first_target()
        if not target_id:
            return json.dumps({"error": "No page target found"})

        session_id = _attach_to_target(target_id)

        result = _cdp_send("Page.captureScreenshot", {
            "format": "png",
            "fromSurface": True,
        }, session_id=session_id)

        screenshot_data = result.get("data", "")
        if not screenshot_data:
            return json.dumps({"error": "Screenshot returned empty data"})

        # Save to temp file
        import tempfile
        import base64
        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        tmp.write(base64.b64decode(screenshot_data))
        screenshot_path = tmp.name
        tmp.close()

        return json.dumps({
            "screenshot_path": screenshot_path,
            "format": "png",
            "data_length": len(screenshot_data),
        }, default=str)

    except RuntimeError as e:
        return json.dumps({"error": str(e)}, default=str)


def _handle_cloakbrowser_html(args: dict, **kwargs: Any) -> str:
    """Get the full HTML of the current page."""
    if not _manager.is_running():
        return json.dumps({"error": "Browser not running — call cloakbrowser_launch first"})

    try:
        target_id = args.get("target_id") or _get_first_target()
        if not target_id:
            return json.dumps({"error": "No page target found"})

        session_id = _attach_to_target(target_id)

        result = _cdp_send("Runtime.evaluate", {
            "expression": "document.documentElement.outerHTML",
            "returnByValue": True,
        }, session_id=session_id)

        html = result.get("result", {}).get("value", "")
        max_chars = max(1000, min(_to_int(args.get("max_chars", 50000), 50000), 500000))

        return json.dumps({
            "html": html[:max_chars],
            "truncated": len(html) > max_chars,
            "total_length": len(html),
        }, default=str)

    except RuntimeError as e:
        return json.dumps({"error": str(e)}, default=str)


def _handle_cloakbrowser_close(args: dict, **kwargs: Any) -> str:
    """Close the browser instance."""
    try:
        if not _manager.is_running():
            return json.dumps({"status": "not_running"})

        _manager.stop()
        return json.dumps({"status": "stopped"}, default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


def _handle_cloakbrowser_status(args: dict, **kwargs: Any) -> str:
    """Check browser status."""
    try:
        return json.dumps(_manager.health(), default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


# ── Slash command handler ──────────────────────────────────────────────────
def _cmd_cloakbrowser(raw_args: str) -> str:
    """Handle /cloakbrowser slash command."""
    parts = raw_args.strip().split(maxsplit=1)
    subcmd = parts[0].lower() if parts else ""

    if not subcmd or subcmd == "status":
        return json.dumps(_manager.health(), default=str, indent=2)
    elif subcmd == "launch":
        try:
            cdp_url = _manager.start()
            return json.dumps({"status": "started", "ws_url": cdp_url}, default=str, indent=2)
        except RuntimeError as e:
            return json.dumps({"status": "error", "error": str(e)}, default=str, indent=2)
    elif subcmd == "close":
        _manager.stop()
        return json.dumps({"status": "stopped"}, default=str, indent=2)
    else:
        return (
            "Usage: /cloakbrowser [launch|close|status]\n"
            "  launch  — Start a new CloakBrowser instance\n"
            "  close   — Close the browser\n"
            "  status  — Check browser status"
        )


# ── Plugin entry point ─────────────────────────────────────────────────────
def register(ctx: Any) -> Dict[str, Any]:
    """Register the hermes-cloakbrowser plugin."""
    logger.info("Registering hermes-cloakbrowser plugin")

    # Register tools
    ctx.register_tool(
        name="cloakbrowser_launch",
        toolset="cloakbrowser",
        schema={
            "name": "cloakbrowser_launch",
            "description": "Launch a CloakBrowser stealth browser instance. Starts a patched Chromium with fingerprint rotation and optional proxy. Returns the CDP WebSocket URL. Call this first before any other cloakbrowser tools.",
            "parameters": {
                "type": "object",
                "properties": {
                    "fingerprint": {
                        "type": "string",
                        "description": "Fingerprint seed (omit for random). Controls user agent, platform, timezone, locale.",
                    },
                    "proxy": {
                        "type": "string",
                        "description": "Proxy URL. Format: socks5://user:pass@host:port or http://host:port",
                    },
                },
            },
        },
        handler=_handle_cloakbrowser_launch,
    )

    ctx.register_tool(
        name="cloakbrowser_navigate",
        toolset="cloakbrowser",
        schema={
            "name": "cloakbrowser_navigate",
            "description": "Navigate the browser to a URL. Creates a new page if none exists, waits for full page load, and returns the page title and text content preview. Best for: browsing to a URL and extracting its readable content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "URL to navigate to",
                    },
                    "target_id": {
                        "type": "string",
                        "description": "Existing page target ID (omit to auto-select or create)",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Navigation timeout in seconds (default: 30)",
                        "default": 30,
                    },
                },
                "required": ["url"],
            },
        },
        handler=_handle_cloakbrowser_navigate,
    )

    ctx.register_tool(
        name="cloakbrowser_screenshot",
        toolset="cloakbrowser",
        schema={
            "name": "cloakbrowser_screenshot",
            "description": "Capture a PNG screenshot of the current page. Returns the screenshot file path and data length. The agent can share the screenshot path with the user using MEDIA:path syntax.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target_id": {
                        "type": "string",
                        "description": "Page target ID (omit to auto-select)",
                    },
                },
            },
        },
        handler=_handle_cloakbrowser_screenshot,
    )

    ctx.register_tool(
        name="cloakbrowser_html",
        toolset="cloakbrowser",
        schema={
            "name": "cloakbrowser_html",
            "description": "Get the full HTML of the current page. Useful for DOM analysis, form discovery, and structured content extraction.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target_id": {
                        "type": "string",
                        "description": "Page target ID (omit to auto-select)",
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": "Maximum characters to return (default: 50000)",
                        "default": 50000,
                    },
                },
            },
        },
        handler=_handle_cloakbrowser_html,
    )

    ctx.register_tool(
        name="cloakbrowser_close",
        toolset="cloakbrowser",
        schema={
            "name": "cloakbrowser_close",
            "description": "Close the browser instance and release all resources. Safe to call even if not running.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
        handler=_handle_cloakbrowser_close,
    )

    ctx.register_tool(
        name="cloakbrowser_status",
        toolset="cloakbrowser",
        schema={
            "name": "cloakbrowser_status",
            "description": "Check the browser status: running/stopped, port, PID, CDP WebSocket URL.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
        handler=_handle_cloakbrowser_status,
    )

    # Register slash command
    ctx.register_command(
        name="cloakbrowser",
        description=(
            "CloakBrowser stealth browser commands. "
            "Subcommands: launch, close, status"
        ),
        handler=_cmd_cloakbrowser,
    )

    logger.info("hermes-cloakbrowser: registered 6 tools + 1 command")
    return {"name": "hermes-cloakbrowser", "version": "1.0.0"}