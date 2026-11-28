#!/usr/bin/env python3
"""Prove the raw-ops webhook contract carried by HERMES-CORE-FIX(raw-ops-outcome).

The contract the RAW-bot depends on, and which upstream does not ship:

  1. At the true end of a run the adapter POSTs the terminal outcome to the route's
     ``outcome_webhook``, signed with the V2 scheme (hex HMAC-SHA256 of "<ts>.<body>").
  2. The body carries ``response_len`` — the discriminator the bot uses for
     "finished but produced a truncated fallback".
  3. A steer POST (``X-Hermes-Steer-Delivery``) is REFUSED with 409 when that
     delivery is no longer running, and accepted (200 / "steered") when it is.
  4. A failed POST is retried, and a route with no ``outcome_webhook`` sends nothing.

Run with the Hermes PM venv (it has aiohttp + ruamel):
    <pm-venv>/bin/python claude-code/test_raw_ops_contract.py
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERMES = Path("/home/lot399/.hermes/hermes-agent")
sys.path.insert(0, str(HERMES))

from gateway.platforms import webhook as W  # noqa: E402

SECRET = "test-secret-raw-ops"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))


class Receiver:
    """Local HTTP receiver that records requests; can be told to fail N times first."""

    def __init__(self, fail_first: int = 0) -> None:
        self.requests: list[dict] = []
        self.fail_first = fail_first
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode()
                outer.requests.append({"headers": dict(self.headers), "body": body,
                                       "at": time.time()})
                if len(outer.requests) <= outer.fail_first:
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(b"nope")
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *a):  # silence
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/rawops-outcome"

    def stop(self) -> None:
        self.httpd.shutdown()


class FakeSource:
    def __init__(self, chat_id: str = "webhook:raw-ops:delivery-1") -> None:
        self.chat_id = chat_id
        self.user_id = "webhook:raw-ops"
        self.chat_type = "webhook"
        self.platform = None
        self.profile = None


class FakeEvent:
    def __init__(self, chat_id: str, message_id: str = "delivery-1") -> None:
        self.source = FakeSource(chat_id)
        self.message_id = message_id
        self.text = "task"
        self.message_type = "text"


class FakeOutcome:
    value = "success"


def make_adapter(session_chat_id: str, url: str, secret: str | None = SECRET) -> W.WebhookAdapter:
    """A minimally-initialised adapter: only the state the contract touches."""
    adapter = object.__new__(W.WebhookAdapter)
    adapter._delivery_info = {
        session_chat_id: {
            "deliver": "log", "route": "raw-ops", "mirror": False,
            "outcome_webhook": url, "secret": secret if secret is not None else "",
            "event_type": "founder-command", "delivery_id": "delivery-1",
        }
    }
    adapter._run_tasks = {}
    adapter._background_tasks = set()
    return adapter


async def test_success_post() -> None:
    rec = Receiver()
    adapter = make_adapter("c1", rec.url)
    adapter._delivery_info["c1"]["last_response"] = "x" * 512
    await adapter._post_outcome_webhook(FakeEvent("c1"), FakeOutcome())
    rec.stop()
    check("outcome webhook POSTed once", len(rec.requests) == 1, f"n={len(rec.requests)}")
    if not rec.requests:
        return
    req = rec.requests[0]
    body = json.loads(req["body"])
    check("body carries response_len", body.get("response_len") == 512, str(body.get("response_len")))
    check("body carries delivery_id", body.get("delivery_id") == "delivery-1")
    check("body carries outcome", body.get("outcome") == "success")
    ts = req["headers"].get("X-Webhook-Timestamp", "")
    sig = req["headers"].get("X-Webhook-Signature-V2", "")
    expect = hmac.new(SECRET.encode(), f"{ts}.".encode() + req["body"].encode(), hashlib.sha256).hexdigest()
    check("V2 signature verifies", bool(sig) and hmac.compare_digest(sig, expect))
    check("original-delivery header", req["headers"].get("X-Webhook-Original-Delivery") == "delivery-1")


async def test_no_url_is_silent() -> None:
    rec = Receiver()
    adapter = make_adapter("c2", "")
    adapter._delivery_info["c2"]["last_response"] = "abc"
    await adapter._post_outcome_webhook(FakeEvent("c2"), FakeOutcome())
    rec.stop()
    check("no outcome_webhook -> no POST", len(rec.requests) == 0)


async def test_retry() -> None:
    rec = Receiver(fail_first=2)
    adapter = make_adapter("c3", rec.url)
    t0 = time.time()
    await adapter._post_outcome_webhook(FakeEvent("c3"), FakeOutcome())
    elapsed = time.time() - t0
    rec.stop()
    check("retries until accepted", len(rec.requests) == 3, f"attempts={len(rec.requests)}")
    check("backs off between attempts", elapsed >= 7.5, f"{elapsed:.1f}s")


async def test_steer_refused_when_not_running() -> None:
    class FakeReq:
        method = "POST"
        headers: dict = {"X-Hermes-Steer-Delivery": "delivery-1"}

    adapter = object.__new__(W.WebhookAdapter)
    adapter._delivery_info = {}
    adapter._run_tasks = {}
    adapter._background_tasks = set()
    resp = await adapter._dispatch_agent_run(FakeReq(), {}, "raw-ops", None, {}, "follow up",
                                             "founder-command", "delivery-2", time.time())
    check("steer refused 409 when session gone", resp.status == 409, f"status={resp.status}")
    check("409 body names no_running_session",
          b"no_running_session" in resp.body)


async def test_steer_accepted_when_running() -> None:
    class FakeReq:
        method = "POST"
        headers: dict = {"X-Hermes-Steer-Delivery": "delivery-1"}

    adapter = object.__new__(W.WebhookAdapter)
    adapter._delivery_info = {}
    adapter._background_tasks = set()
    from gateway.config import Platform
    adapter.platform = Platform.WEBHOOK  # object.__new__ skips __init__; build_source reads it
    steered: list[str] = []

    async def fake_handle_message(event):
        steered.append(event.text)

    adapter.handle_message = fake_handle_message  # type: ignore[assignment]
    loop_task = asyncio.ensure_future(asyncio.sleep(5))
    # Never hardcode the session chat id: it is a hashed identity now
    # ("webhook:v2:<b64>") and has changed format before. Derive it exactly as
    # the adapter does, which is also what makes the 409 guard format-proof.
    key = W._WebhookDeliveryIdentity.from_parts(None, "raw-ops", "delivery-1").session_chat_id
    adapter._run_tasks = {key: loop_task}
    resp = await adapter._dispatch_agent_run(FakeReq(), {}, "raw-ops", None, {}, "keep going",
                                             "founder-command", "delivery-3", time.time())
    await asyncio.sleep(0.05)
    loop_task.cancel()
    check("steer accepted 200 when session running", resp.status == 200, f"status={resp.status}")
    check("steer routed into the SAME session", bool(steered) and "keep going" in steered[0])
    check("steer is marked as a steer", bool(steered) and "steer, do not restart" in steered[0])


async def test_outcome_survives_delivery_ttl_prune() -> None:
    """A run longer than the idempotency TTL must STILL post its outcome.

    ``_delivery_info`` is pruned at ``_idempotency_ttl`` (1 h) because it exists to dedupe retries.
    Ops workers have been measured at 32 s .. 67 min, so a 1 h prune used to delete exactly the
    longest runs' outcome_webhook/secret/delivery_id — the ledger then stayed 'dispatched' forever
    with no founder DM and a concurrency slot never freed. The contract fields therefore live in the
    long-lived ``_outcome_info`` store as well.
    """
    rec = Receiver()
    adapter = make_adapter("c4", rec.url)
    adapter._outcome_info = {"c4": dict(adapter._delivery_info["c4"])}
    adapter._outcome_info["c4"]["last_response"] = "y" * 300
    adapter._delivery_info.clear()          # simulate the TTL prune firing mid-run
    await adapter._post_outcome_webhook(FakeEvent("c4"), FakeOutcome())
    rec.stop()
    check("outcome survives a delivery-TTL prune", len(rec.requests) == 1, f"n={len(rec.requests)}")
    if rec.requests:
        body = json.loads(rec.requests[0]["body"])
        check("response_len preserved after prune", body.get("response_len") == 300,
              str(body.get("response_len")))


async def test_outcome_store_is_bounded() -> None:
    """The long-lived store must not grow without bound (512 cap, oldest evicted)."""
    adapter = make_adapter("c5", "")
    adapter._outcome_info, adapter._outcome_info_created = {}, {}
    adapter._outcome_ttl, adapter._outcome_info_max = 86400, 512
    for i in range(600):
        adapter._outcome_info[f"k{i}"] = {"delivery_id": f"d{i}"}
        adapter._outcome_info_created[f"k{i}"] = float(i)
    adapter._prune_outcome_info(599.0)
    check("outcome store capped at 512", len(adapter._outcome_info) == 512, str(len(adapter._outcome_info)))
    check("newest entries kept", "k599" in adapter._outcome_info and "k0" not in adapter._outcome_info)


async def test_outcome_store_ttl() -> None:
    """Entries older than the 24 h outcome TTL are dropped."""
    adapter = make_adapter("c6", "")
    adapter._outcome_info = {"old": {}, "fresh": {}}
    adapter._outcome_info_created = {"old": 0.0, "fresh": 90_000.0}
    adapter._outcome_ttl, adapter._outcome_info_max = 86400, 512
    adapter._prune_outcome_info(90_000.0)
    check("expired outcome entry dropped", "old" not in adapter._outcome_info)
    check("fresh outcome entry kept", "fresh" in adapter._outcome_info)


async def main() -> int:
    for fn in (test_success_post, test_no_url_is_silent, test_retry,
               test_outcome_survives_delivery_ttl_prune, test_outcome_store_is_bounded,
               test_outcome_store_ttl,
               test_steer_refused_when_not_running, test_steer_accepted_when_running):
        try:
            await fn()
        except Exception as exc:  # a crash is a failure, never a skip
            check(fn.__name__, False, f"{type(exc).__name__}: {exc}")
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
