"""Kiem tra cac fix PikaMC: khong retry lenh console, timeout per-request,
cooldown 429 khong chan request doc."""

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ["GACHA_DRY_RUN"] = "true"

import httpx

from app import pika

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("   " + str(detail) if detail else ""))
    if not ok:
        FAILS.append(name)


async def main():
    print("=== 1. lenh console KHONG bao gio retry ===")
    calls = []

    class FakeResp:
        status_code = 200

        def json(self):
            return {}

    async def fake_request(method, url, **kw):
        calls.append((method, url))
        raise httpx.ConnectTimeout("boom")

    orig = pika.get_client

    class BoomClient:
        async def request(self, method, url, **kw):
            calls.append((method, url))
            raise httpx.ConnectTimeout("boom")

    pika.get_client = lambda: BoomClient()
    try:
        try:
            await pika.send_command("eco give Trez 100")
        except Exception as exc:
            err = exc
        else:
            err = None
        check("send_command that bai -> nem loi", err is not None, type(err).__name__ if err else None)
        check("send_command chi gui 1 LAN (khong retry)", len(calls) == 1, f"{len(calls)} lan")
    finally:
        pika.get_client = orig

    print()
    print("=== 2. request doc (GET) VAN retry duoc ===")
    calls2 = []

    class FlakyClient:
        n = 0

        async def request(self, method, url, **kw):
            calls2.append(method)
            FlakyClient.n += 1
            if FlakyClient.n < 2:
                raise httpx.ConnectTimeout("boom")
            return FakeResp()

    pika.get_client = lambda: FlakyClient()
    pika.RETRY_BACKOFF = 0.01
    try:
        r = await pika._request("GET", "https://x/api/client/servers", timeout=5.0)
        check("GET retry duoc -> tra ve response", r.status_code == 200)
        check("GET thu lai it nhat 2 lan", len(calls2) >= 2, f"{len(calls2)} lan")
    except Exception as exc:
        check("GET retry duoc -> tra ve response", False, exc)
    finally:
        pika.get_client = orig

    print()
    print("=== 3. timeout truyen PER-REQUEST ===")
    seen = {}

    class TimeoutClient:
        async def request(self, method, url, **kw):
            seen.update(kw)
            return FakeResp()

    pika.get_client = lambda: TimeoutClient()
    try:
        await pika._request("GET", "https://x/api/client/servers", timeout=7.5)
        check("timeout truyen dung vao request()", seen.get("timeout") == 7.5, seen.get("timeout"))
    finally:
        pika.get_client = orig

    print()
    print("=== 4. 429 tren request GHI khong chan request DOC ===")
    import time as _t

    class RateLimited:
        async def request(self, method, url, **kw):
            r = FakeResp()
            r.status_code = 429
            return r

    pika.get_client = lambda: RateLimited()
    t0 = _t.monotonic()
    try:
        await pika._request("POST", "https://x/command", timeout=5.0, retry=False)
        elapsed = _t.monotonic() - t0
        check("POST khong retry khi 429", elapsed < 1.0, f"{elapsed:.2f}s")
    except Exception as exc:
        check("POST khong retry khi 429", False, exc)

    print()
    print("=== 4b. KHONG con cooldown toan cuc chan request doc ===")
    check("khong con bien _cooldown_until", not hasattr(pika, "_cooldown_until"))
    check("khong con ham _wait_cooldown", not hasattr(pika, "_wait_cooldown"))

    # Request doc bi 429 -> chi backoff rieng, khong khoan ca he thong.
    pika.get_client = lambda: RateLimited()
    pika.RETRY_BACKOFF = 0.05
    t0 = _t.monotonic()
    try:
        await pika._request("GET", "https://x/api/client/servers", timeout=5.0)
        elapsed = _t.monotonic() - t0
        check("GET bi 429 -> backoff rieng, khong treo ca he thong",
              elapsed < 3.0, f"{elapsed:.2f}s")
    except Exception as exc:
        check("GET bi 429 -> backoff rieng, khong treo ca he thong", False, exc)

    print()
    print("=== 5. _is_idempotent ===")
    check("GET la idempotent", pika._is_idempotent("GET"))
    check("POST khong idempotent", not pika._is_idempotent("POST"))

    print()
    if FAILS:
        print(f"FAIL: {FAILS}")
        sys.exit(1)
    print(">>> PIKA FIX TEST PASS")


asyncio.run(main())
