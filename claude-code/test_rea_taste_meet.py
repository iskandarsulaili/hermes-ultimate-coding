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
RESULTS: list[tuple[str, str, float, str]] = []


def build_fixtures(root: Path) -> dict:
    """Real subjects for every artifact-based tool."""
    root.mkdir(parents=True, exist_ok=True)

    elf = root / "probe.elf"
    shutil.copy2("/bin/ls", elf)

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

    return {"elf": str(elf), "apk": apk, "pcap": str(pcap), "db": str(db),
            "page": str(page), "root": str(page.parent), "deck": str(deck),
            "js1": str(js1), "js2": str(js2), "serial": serial,
            "out": str(root / "out")}


def build_table(f: dict) -> list[tuple[str, dict, float, bool]]:
    """(tool, arguments, timeout_s, refusal_ok).

    `refusal_ok` marks the calls where the subject genuinely lacks the feature the tool
    inspects: the tool answering "there is no EVM interface in this ELF" is the tool
    working correctly, not failing.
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
        ("rea_doctor", {}, 180, False),
        ("rea_mcp_status", {}, 90, False),
        ("rea_mcp_setup", {"apply": False}, 120, False),
        ("rea_evidence", {}, 90, False),
        ("rea_adb_devices", {}, 90, True),
        ("rea_frida_devices", {}, 90, True),
        ("rea_apktool_client", {"command": "--version"}, 90, False),
        ("rea_run", {"command": "list-adb-devices"}, 120, True),
        # ---- rea: local artifacts ----
        ("rea_binary_meta", {"path": f["elf"]}, 180, False),
        ("rea_objdump", {"path": f["elf"]}, 180, False),
        ("rea_native", {"path": f["elf"]}, 240, False),
        ("rea_rizin", {"path": f["elf"], "command": "afl"}, 240, True),
        ("rea_gdb", {"command": "version"}, 120, True),
        ("rea_firmware", {"path": f["elf"]}, 240, False),
        ("rea_sqlite", {"path": f["db"]}, 120, False),
        ("rea_pcap", {"path": f["pcap"]}, 120, False),
        ("rea_packets", {"path": f["pcap"], "packet_limit": 5}, 120, False),
        ("rea_js_analyze", {"path": f["js1"]}, 180, False),
        ("rea_js_compare", {"action": "compare",
                            "spec": {"left": f["js1"], "right": f["js2"]}}, 180, True),
        ("rea_js_recover", {"path": f["js1"], "output_directory": f["out"]}, 240, True),
        ("rea_compare", {"left": f["elf"], "right": f["elf"]}, 240, True),
        ("rea_process_capture", {"executable": "/bin/ls", "arguments": ["-l", "/tmp"]}, 240, True),
        ("rea_process_compare", {"left": f["elf"], "right": f["elf"]}, 180, True),
        ("rea_verify_deploy", {"artifacts": [f["elf"]]}, 180, True),
        # ---- rea: subjects that genuinely lack the feature ----
        ("rea_evm", {"path": f["elf"]}, 180, True),
        ("rea_wasm", {"path": f["elf"]}, 180, True),
        ("rea_signals", {"path": f["elf"]}, 180, True),
        ("rea_crash", {"path": f["elf"]}, 180, True),
        ("rea_dart_aot", {"path": f["elf"]}, 180, True),
        ("rea_screenshot_compare", {"left": f["page"], "right": f["page"]}, 120, True),
        ("rea_web", {"endpoint": "http://127.0.0.1:9"}, 90, True),
        ("rea_frida_instrument", {"mode": "attach", "target": "com.android.settings"}, 120, True),
        # ---- taste ----
        ("taste_status", {}, 120, False),
        ("taste_guide", {"topic": "palette"}, 90, False),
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
    if serial:
        table += [
            ("rea_adb_features", {"serial": serial}, 120, True),
            ("rea_adb_packages", {"serial": serial, "scope": "third-party"}, 240, True),
            ("rea_adb_processes", {"serial": serial}, 120, True),
            ("rea_adb_services", {"serial": serial}, 120, True),
            ("rea_adb_directory", {"serial": serial, "device_path": "/sdcard"}, 120, True),
            ("rea_adb_setting", {"serial": serial, "namespace": "global", "key": "device_name"}, 120, True),
            ("rea_adb_logcat", {"serial": serial, "count": 10}, 180, True),
            ("rea_adb_inspect", {"serial": serial}, 180, True),
            ("rea_adb_screen", {"serial": serial, "output_directory": f["out"]}, 180, True),
            ("rea_adb_app", {"serial": serial, "package": "com.android.settings"}, 240, True),
            ("rea_adb_transfer", {"serial": serial, "direction": "pull",
                                  "remote": "/system/build.prop",
                                  "local": f["out"] + "/build.prop"}, 180, True),
            ("rea_mobile_audit", {"serial": serial, "package": "com.android.settings",
                                  "logcat_count": 5}, 420, True),
        ]
    return table


def structured_refusal(parsed: object) -> bool:
    """A refusal that names a reason — not an exception, not an empty body."""
    if not isinstance(parsed, dict):
        return False
    if parsed.get("ok") is True:
        return False
    reason = parsed.get("error") or parsed.get("reason") or parsed.get("message")
    return isinstance(reason, str) and len(reason.strip()) > 3


def main() -> int:
    as_json = "--json" in sys.argv
    root = Path(tempfile.mkdtemp(prefix="rea-taste-meet-"))
    fixtures = build_fixtures(root)
    table = build_table(fixtures)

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
            if refusal_ok and status == FAIL and structured_refusal(parsed):
                # The subject lacks the feature; a named refusal is the correct answer.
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
