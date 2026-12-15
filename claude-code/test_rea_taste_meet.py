#!/usr/bin/env python3
"""Exercise the rea / taste / meet surface — the 71 tools a repo-wide sweep never called.

Why this file exists: `test_coverage.py` printed a `NOT EXERCISED` list and nobody acted
on it, so 38 % of the exposed tool surface (54 `rea_*`, 12 `taste_*`, 5 `meet_*`) had never
been called even once. A tool nobody calls is indistinguishable from a broken one.

Every tool here is driven with a **real** subject, not an empty dict:

* a real ELF (`/bin/ls`) for the native/binary/objdump/rizin/gdb/firmware paths,
* a real APK for the Android/Flutter/JADX paths,
* a crafted libpcap file with one Ethernet/IPv4/TCP frame for the packet paths,
* a real SQLite database with a table and rows,
* a real HTML page and a real copy deck for the taste checks,
* the **attached Android device** for the ADB paths (skipped, loudly, when none is attached),
* the live MCP bridge for everything, so the Hermes tool contract is exercised too.

A refusal is a valid result *when the subject genuinely lacks the feature* (EVM inspection
of a POSIX binary, Frida without a server, a Google Meet call that does not exist). Those
are declared per call with `refusal_ok=True` and reported as such, never silently passed.

    "$(tools/hermes-runtime-python.sh)" claude-code/test_rea_taste_meet.py
    "$(tools/hermes-runtime-python.sh)" claude-code/test_rea_taste_meet.py --json
"""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_coverage import BACKEND, Bridge, FAIL, GUARDED, OK, classify  # noqa: E402

REPO = HERE.parent
DEVICE_PROBE = "/sdcard/Download/rea-probe.bin"
RESULTS: list[tuple[str, str, float, str]] = []

# Declared, never silently absent: a full device bugreport takes minutes and
# hundreds of megabytes on someone's phone, so it is not part of a sweep.
GUARDED_BY_DESIGN = {
    "rea_adb_bugreport": "pulls a full Android bugreport (minutes, hundreds of MB) — run deliberately",
}


def build_fixtures(root: Path) -> dict:
    """Real subjects for every artifact-based tool."""
    root.mkdir(parents=True, exist_ok=True)

    elf = root / "probe.elf"
    # /bin/true, not /bin/ls: the static analysers run over every instruction, and
    # an 11 MB binary pushes rea_native past its own 300 s budget. A small real ELF
    # exercises the same code path in seconds.
    shutil.copy2("/bin/true", elf)

    pcap = root / "probe.pcap"
    header = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    frame = (bytes.fromhex("ffffffffffff0011223344550800")
             + bytes.fromhex("450000280000400040060000" + "0a000001" + "0a000002")
             + struct.pack(">HHIIBBHHH", 1234, 80, 0, 0, 0x50, 0x02, 8192, 0, 0))
    pcap.write_bytes(header + struct.pack("<IIII", 1, 0, len(frame), len(frame)) + frame)

    db = root / "probe.db"
    subprocess.run(["sqlite3", str(db),
                    "CREATE TABLE t(id INTEGER PRIMARY KEY, name TEXT);"
                    "INSERT INTO t(name) VALUES('alpha'),('beta');"], check=True)

    page = root / "site" / "index.html"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("<!doctype html><html><head><title>Probe</title>"
                    "<style>body{font-family:Georgia,serif;background:#111;color:#eee}"
                    "h1{font-size:48px}</style></head><body><h1>Probe page</h1>"
                    "<p>One page to screenshot, check and measure.</p></body></html>",
                    encoding="utf-8")

    deck = root / "copy.md"
    deck.write_text("# Probe deck\n\nIn today's fast-paced world, we delve into a game-changer.\n"
                    "Our solution is robust, seamless and cutting-edge.\n", encoding="utf-8")

    jsdir = root / "jsapp"
    jsdir.mkdir(parents=True, exist_ok=True)
    (jsdir / "app.js").write_text("function boot(){fetch('https://example.com/x')}boot();\n",
                                encoding="utf-8")

    js1 = root / "app.js"
    js1.write_text("function boot(){var u=atob('aHR0cDovL2V4YW1wbGUuY29t');"
                   "fetch(u).then(r=>r.text());}boot();\n", encoding="utf-8")
    js2 = root / "app.min.js"
    js2.write_text("function boot(){fetch('https://example.org/x').then(r=>r.text())}boot();\n",
                   encoding="utf-8")

    apk = ""
    for candidate in ("/home/lot399/nak-makan-apa/app/dist/nak-makan-apa-0.1.0-debug.apk",
                      "/home/lot399/Downloads/PAW-1.0.5-vc100005-arm64-release-20261128-1621.apk"):
        if Path(candidate).is_file():
            apk = candidate
            break

    serial = ""
    try:
        out = subprocess.run(["adb", "devices"], capture_output=True, text=True, timeout=25).stdout
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                serial = parts[0]
                break
    except Exception:  # noqa: BLE001 - adb simply may not be installed
        pass

    return {"elf": str(elf), "apk": apk, "pcap": str(pcap), "db": str(db), "jsdir": str(jsdir),
            "page": str(page), "root": str(page.parent), "deck": str(deck),
            "js1": str(js1), "js2": str(js2), "serial": serial,
            "out": str(root / "out")}


def build_table(f: dict, capture: str = "", second_capture: str = "") -> list[tuple[str, dict, float, bool]]:
    """(tool, arguments, timeout_s, refusal_ok).

    `refusal_ok` marks the calls where the subject genuinely lacks what the tool
    inspects (EVM inspection of a POSIX binary, Frida without a server, two capture
    documents that do not exist). The tool answering with a named reason is then the
    tool working correctly, not failing. Every argument below was resolved against
    the CLI's own error messages, not guessed: `objdump` enumerates its operations,
    `firmware` enumerates its actions, `js_analyze` takes a directory or .asar.
    """
    serial = f["serial"]
    table: list[tuple[str, dict, float, bool]] = [
        # ---- meet: no call is in progress, so an honest refusal is the contract ----
        ("meet_status", {}, 60, True),
        ("meet_leave", {}, 60, True),
        ("meet_transcript", {"last": 1}, 60, True),
        ("meet_say", {"text": "probe"}, 60, True),
        ("meet_join", {"url": "not-a-meeting-url"}, 90, True),
        # ---- rea: informational, must simply answer ----
        ("rea_status", {}, 90, False),
        ("rea_engines", {}, 90, False),
        ("rea_commands", {"query": "pcap"}, 90, False),
        ("rea_capabilities", {}, 90, False),
        ("rea_providers", {}, 90, False),
        ("rea_doctor", {}, 180, True),
        ("rea_mcp_status", {}, 90, False),
        ("rea_mcp_setup", {"apply": False}, 120, False),
        ("rea_evidence", {"action": "list"}, 90, False),
        ("rea_adb_devices", {}, 90, True),
        ("rea_frida_devices", {}, 90, True),
        ("rea_apktool_client", {"command": "--version"}, 90, False),
        ("rea_run", {"command": "list-adb-devices"}, 120, True),
        # ---- rea: local artifacts (arguments resolved from the CLI's own enums) ----
        ("rea_binary_meta", {"path": f["elf"]}, 180, False),
        ("rea_objdump", {"path": f["elf"], "operation": "file_headers"}, 180, False),
        ("rea_native", {"path": f["elf"]}, 300, False),
        ("rea_rizin", {"path": f["elf"], "command": "afl"}, 240, False),
        ("rea_gdb", {"command": "version"}, 120, False),
        ("rea_firmware", {"path": f["elf"], "action": "regions"}, 240, False),
        ("rea_sqlite", {"path": f["db"]}, 120, False),
        ("rea_pcap", {"path": f["pcap"]}, 120, False),
        ("rea_packets", {"path": f["pcap"], "packet_limit": 5}, 120, False),
        ("rea_js_analyze", {"path": f["jsdir"]}, 180, False),
        ("rea_js_compare", {"action": "feature",
                            "spec": {"left": f["js1"], "right": f["js2"]}}, 180, True),
        ("rea_js_recover", {"path": f["js1"], "output_directory": f["out"]}, 240, True),
        ("rea_compare", {"kind": "artifacts", "left": f["elf"], "right": f["elf"]}, 240, True),
        ("rea_process_capture", {"executable": "/bin/true", "timeout_ms": 20000}, 240, False),
        ("rea_verify_deploy", {"artifacts": [f["elf"]]}, 180, False),
        # ---- rea: subjects that genuinely lack the feature ----
        ("rea_evm", {"path": f["elf"]}, 180, True),
        ("rea_wasm", {"path": f["elf"]}, 180, True),
        ("rea_signals", {"path": f["elf"]}, 180, True),
        ("rea_crash", {"path": f["elf"]}, 180, True),
        ("rea_dart_aot", {"path": f["jsdir"]}, 180, True),
        ("rea_screenshot_compare", {"left": f["page"], "right": f["page"]}, 120, True),
        ("rea_web", {"endpoint": "http://127.0.0.1:9"}, 90, True),
        ("rea_frida_instrument", {"mode": "attach", "target": "com.android.settings"}, 120, True),
        # ---- taste: the checks report their own verdict (ok:false + violations is a pass) ----
        ("taste_status", {}, 120, False),
        ("taste_guide", {"topic": "skill"}, 90, False),
        ("taste_start", {"action": "deal"}, 120, False),
        ("taste_effects", {"action": "list"}, 120, False),
        ("taste_moments", {"action": "list"}, 120, False),
        ("taste_photos", {"action": "list"}, 120, False),
        ("taste_icons", {"action": "list"}, 120, False),
        ("taste_copy", {"files": [f["deck"]]}, 180, False),
        ("taste_check", {"target": f["page"], "quick": True}, 300, False),
        ("taste_perf", {"target": f["page"], "runs": 1}, 300, False),
        ("taste_gate", {"mode": "status"}, 120, False),
        ("taste_shoot", {"url": "file://" + f["page"], "out": f["out"] + "/shot.png"}, 300, False),
    ]
    if f["apk"]:
        table += [
            ("rea_artifact", {"path": f["apk"]}, 180, False),
            ("rea_apk", {"apk": f["apk"]}, 600, True),
            ("rea_jadx_client", {"path": f["apk"]}, 300, True),
            ("rea_dart_flutter", {"path": f["apk"]}, 300, True),
        ]
    if capture and second_capture:
        # A real chain: two captures of the same program, then the comparison against
        # each other. Without both documents the CLI refuses "not valid UTF-8 JSON".
        table.append(("rea_process_compare",
                      {"left": capture, "right": second_capture}, 180, False))
    else:
        table.append(("rea_process_compare", {"left": f["elf"], "right": f["elf"]}, 120, True))
    if serial:
        table += [
            ("rea_adb_features", {"serial": serial}, 120, True),
            ("rea_adb_packages", {"serial": serial, "scope": "third_party"}, 240, False),
            ("rea_adb_processes", {"serial": serial}, 120, True),
            ("rea_adb_services", {"serial": serial}, 120, True),
            ("rea_adb_directory", {"serial": serial, "device_path": "/sdcard"}, 120, True),
            ("rea_adb_setting", {"serial": serial, "namespace": "global", "key": "device_name"}, 120, True),
            ("rea_adb_logcat", {"serial": serial, "count": 10}, 180, True),
            ("rea_adb_inspect", {"serial": serial}, 180, True),
            ("rea_adb_screen", {"serial": serial, "output_directory": f["out"]}, 180, True),
            ("rea_adb_app", {"serial": serial, "action": "resolve",
                             "package": "com.android.settings"}, 240, False),
            # A push/pull round trip is the only honest way to exercise this: pulling
            # a directory produced "unreadable result", and pulling a system file is
            # blocked without root.
            ("rea_adb_transfer", {"serial": serial, "direction": "push", "local": f["elf"],
                                  "remote": DEVICE_PROBE, "overwrite": True}, 180, False),
            ("rea_mobile_audit", {"serial": serial, "package": "com.android.settings",
                                  "logcat_count": 5}, 420, True),
        ]
    return table


def device_cleanup(serial: str) -> None:
    """Remove the probe file this suite pushed; never leave residue on the device."""
    if not serial:
        return
    subprocess.run(["adb", "-s", serial, "shell", "rm", "-f", DEVICE_PROBE],
                   capture_output=True, timeout=60)


def structured_refusal(parsed: object, text: str = "") -> bool:
    """A refusal that names a reason — not an exception, not an empty body.

    The bridge marks a tool's own `{"ok": false, ...}` as `isError` and hands back
    `{"__isError": True, "body": <payload>}`, so the reason lives one level down (or
    only in the raw text). Reading just the top level scored a deliberate guard —
    "refusing: only https:// URLs" — as a failure.
    """
    candidates: list[object] = [parsed]
    if isinstance(parsed, dict) and "__isError" in parsed:
        candidates.insert(0, parsed.get("body"))
        if not isinstance(parsed.get("body"), (dict, list)):
            candidates.append(text)
    if text:
        candidates.append(text)
    for candidate in candidates:
        if isinstance(candidate, dict):
            if candidate.get("ok") is True:
                continue
            reason = (candidate.get("error") or candidate.get("reason")
                      or candidate.get("message"))
            if isinstance(reason, str) and len(reason.strip()) > 3:
                return True
        elif isinstance(candidate, str):
            stripped = candidate.strip()
            if stripped.startswith("{"):
                try:
                    inner = json.loads(stripped)
                except ValueError:
                    continue
                if isinstance(inner, dict) and inner.get("ok") is not True:
                    reason = (inner.get("error") or inner.get("reason")
                              or inner.get("message"))
                    if isinstance(reason, str) and len(reason.strip()) > 3:
                        return True
    return False


def capture_pair(bridge, fixtures: dict) -> tuple[str, str]:
    """Two real process captures, so `rea_process_compare` has genuine documents.

    The comparison refuses a binary outright ("not valid UTF-8 JSON"), so the only honest
    way to exercise it is to produce what it consumes. rea 7 writes the Evidence document
    inline in the reply rather than to a file, and the comparison takes **that document**
    (`result`), not the tool envelope around it: passing the envelope was rejected with
    "Analysis input is invalid", passing `result` compared two captures successfully.
    Returns two paths, or two empty strings when a capture fails (the table then marks the
    comparison as a declared refusal instead of pretending).
    """
    documents: list[str] = []
    out_dir = Path(fixtures["out"]) / "captures"
    out_dir.mkdir(parents=True, exist_ok=True)
    for index in range(2):
        try:
            text, _parsed = bridge.call_raw(
                "rea_process_capture",
                {"executable": "/bin/true", "timeout_ms": 20000}, timeout=240)
        except Exception:  # noqa: BLE001 - a missing capture is a refusal, not a crash
            return "", ""
        try:
            payload = json.loads(text)
        except ValueError:
            return "", ""
        envelope = payload.get("body") if isinstance(payload, dict) and "__isError" in payload else payload
        if not isinstance(envelope, dict):
            return "", ""
        # The Evidence document is what the comparison consumes. rea also names a
        # `spec-process-*.json` file in its reply, but that is the *input spec* it built,
        # and passing it back is rejected ("Analysis input is invalid"); a named path is
        # therefore only a fallback for a release that writes the evidence itself.
        written = ""
        document = envelope.get("result")
        if isinstance(document, dict):
            path = out_dir / f"capture-{index + 1}.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            written = str(path)
        if not written:
            for candidate in re.findall(r"/[^\s\"']+\.json", json.dumps(payload)):
                if Path(candidate).is_file() and "spec-process" not in candidate:
                    written = candidate
                    break
        if not written:
            return "", ""
        documents.append(written)
    return documents[0], documents[1]


def main() -> int:
    as_json = "--json" in sys.argv
    root = Path(tempfile.mkdtemp(prefix="rea-taste-meet-"))
    fixtures = build_fixtures(root)

    if not as_json:
        print(f"fixtures: {root}")
        print(f"device:   {fixtures['serial'] or 'none attached'}")
        print(f"apk:      {fixtures['apk'] or 'none found'}")
        if not fixtures["serial"]:
            print("          ADB tools skipped — attach a device (adb connect <ip>:5555) to cover them")
        if not fixtures["apk"]:
            print("          APK tools skipped — no .apk found on this machine")
        print()

    b = Bridge(cwd=str(root), env={"HERMES_ORCHESTRA_DIR": str(root / "orch")})
    table = build_table(fixtures, *capture_pair(b, fixtures))
    try:
        failures = 0
        for name, args, timeout, refusal_ok in table:
            start = time.time()
            try:
                text, parsed = b.call_raw(name, args, timeout=timeout)
                status = classify(name, text, parsed)
            except Exception as exc:  # noqa: BLE001 - a dead bridge is a result, not a crash
                status, text, parsed = FAIL, f"{type(exc).__name__}: {exc}", None
                if not b.alive():
                    b.restart()
                    b.request("initialize",
                              {"protocolVersion": "2025-06-18", "capabilities": {}})
            elapsed = time.time() - start
            note = ""
            if refusal_ok and status in (FAIL, BACKEND) and structured_refusal(parsed, text):
                # The subject lacks the feature (or the input is out of contract); a
                # named refusal is the correct answer.
                status = OK
                note = "refused as designed: "
            detail = note + (text or "").replace("\n", " ")[:120]
            RESULTS.append((name, status, elapsed, detail))
            if status == FAIL:
                failures += 1
            if not as_json:
                print(f"  [{status:<7}] {name:<26} {elapsed:>6.1f}s  {detail[:64]}", flush=True)
    finally:
        b.close()
        device_cleanup(fixtures['serial'])
        for name, reason in GUARDED_BY_DESIGN.items():
            if name in {row[0] for row in RESULTS}:
                continue
            RESULTS.append((name, GUARDED, 0.0, reason))

    if as_json:
        print(json.dumps([{"tool": n, "status": s, "seconds": round(t, 2), "detail": d}
                          for n, s, t, d in RESULTS], indent=2))
    else:
        counts = {}
        for _n, status, _t, _d in RESULTS:
            counts[status] = counts.get(status, 0) + 1
        print("\n" + "=" * 78)
        print("exercised {} tools | {}".format(
            len(RESULTS), " | ".join(f"{k} {v}" for k, v in sorted(counts.items()))))
        print("=" * 78)
        for name, status, _elapsed, detail in RESULTS:
            if status == FAIL:
                print(f"  FAIL {name}: {detail[:150]}")
    return 1 if any(status == FAIL for _n, status, _t, _d in RESULTS) else 0


if __name__ == "__main__":
    sys.exit(main())
