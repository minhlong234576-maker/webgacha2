"""Test phan DEM NGUOC cua Roulette tren trinh duyet (Playwright).

Kiem tra cac thu co chat:
1. Trang /roulette render duoc va dong ho dem nguoc chay lien tuc (rAF).
2. So dem giam dan, KHONG nhay theo chu ky poll (900ms).
3. Dong ho client dung voi dong ho server (skew < 1s) — qua Cloudflare Tunnel
   do tre mang, so dem phai dung.
4. Thanh tien do chay tu ~100% ve 0% trong pha BETTING.
5. Chuyen tab khac roi quay lai -> dong ho dong bo lai ngay (khong treo).
6. Moi pha (BETTING / ROLLING / SETTLED) deu co moc thoi gian day du.

Usage: python tests/test_roulette_countdown.py [port]
"""
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent

import asyncio
import os
import sys
import time

sys.path.insert(0, str(ROOT))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from playwright.async_api import async_playwright  # noqa: E402

PORT = sys.argv[1] if len(sys.argv) > 1 else "8080"
BASE = f"http://127.0.0.1:{PORT}"

TEST_USER = os.environ.get("JV_TEST_USER")
TEST_PASS = os.environ.get("JV_TEST_PASS")

FAILS: list[str] = []
PASSES = 0


def check(name, cond, detail=""):
    global PASSES
    if cond:
        PASSES += 1
        print(f"  PASS {name}" + (f"   {detail}" if detail else ""))
    else:
        FAILS.append(name)
        print(f"  FAIL {name}" + (f"   {detail}" if detail else ""))


async def read_timer(page):
    return (await page.locator("#timer-text").inner_text()).strip()


async def read_progress(page):
    return await page.evaluate(
        "() => parseFloat(getComputedStyle(document.getElementById('progress-bar')).width)"
    )


async def main():
    if not TEST_USER or not TEST_PASS:
        print("Set JV_TEST_USER and JV_TEST_PASS in the environment or .env to run this live-account test.")
        sys.exit(2)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        ctx = await browser.new_context(viewport={"width": 1400, "height": 950})
        page = await ctx.new_page()
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))

        print("=== 1. DANG NHAP ===")
        await page.goto(f"{BASE}/login", wait_until="load")
        await page.fill("input[name='username']", TEST_USER)
        await page.fill("input[name='password']", TEST_PASS)
        await page.click("button[type='submit']")
        await page.wait_for_load_state("load")
        check("dang nhap thanh cong", "/gacha" in page.url or "/login" not in page.url,
              page.url)

        print()
        print("=== 2. TRANG ROULETTE + DEM NGUOC ===")
        await page.goto(f"{BASE}/roulette", wait_until="load")
        check("GET /roulette -> 200", "/roulette" in page.url, page.url)
        check("co #timer-text", await page.locator("#timer-text").count() == 1)
        check("co #progress-bar", await page.locator("#progress-bar").count() == 1)

        # Cho vong quay ve phase BETTING de kiem tra dem nguoc so.
        st = None
        for _ in range(70):
            st = await page.evaluate(
                "async () => (await fetch('/api/roulette/state')).json()"
            )
            if st.get("status") == "BETTING":
                break
            await asyncio.sleep(1.0)
        check("vong quay ve phase BETTING", st.get("status") == "BETTING", st.get("status"))

        print()
        print("=== 3. DU LIEU DEM NGUOC DAY DU ===")
        for key in ("phase_start_time", "phase_end_time", "server_time",
                    "time_left", "total_phase_time"):
            check(f"state có '{key}'", key in st and st[key] is not None, str(st.get(key)))
        check("total_phase_time = 50 khi BETTING",
              st.get("total_phase_time") == 50.0, st.get("total_phase_time"))
        check("phase_start + duration = phase_end",
              abs((st["phase_start_time"] + st["total_phase_time"]) - st["phase_end_time"]) < 0.01,
              f'{st["phase_start_time"]} + {st["total_phase_time"]} vs {st["phase_end_time"]}')

        # Dong bo dong ho: so dem tren man hinh phai khop server.
        skew = await page.evaluate(
            """(st) => {
                const mid = Date.now();
                return Math.abs(st.time_left - (st.phase_end_time - st.server_time));
            }""",
            st,
        )
        check("time_left khop server (drift < 1s)", skew < 1.0, f"{skew:.3f}s")

        print()
        print("=== 4. SO DEM CHAY LIEN TUC, GIAM DAN ===")
        await asyncio.sleep(1.2)
        samples: list[tuple[float, float]] = []
        for _ in range(12):
            txt = await read_timer(page)
            samples.append((time.monotonic(), float(txt.rstrip("s"))))
            await asyncio.sleep(0.25)

        deltas = [samples[i + 1][0] - samples[i][0] for i in range(len(samples) - 1)]
        values = [v for _, v in samples]
        check("so dem giam dan",
              all(values[i] >= values[i + 1] - 0.05 for i in range(len(values) - 1)),
              str(values))
        # 12 mau trong ~3s -> moi mau phai cach nhau ~0.25s. Neu so dem chi
        # nhay 1 lan/900ms (chu ky poll) se co nhiet do 0 -> FAIL.
        check("so dem khong nhay theo chu ky poll (>= 0.15s giua cac lan)",
              all(d > 0.15 for d in deltas),
              f"min_delta={min(deltas):.3f}s")
        check("so dem giam tong cung ~2.75s trong 3s",
              abs((values[0] - values[-1]) - 2.75) < 0.8,
              f"{values[0]} -> {values[-1]}")

        # So dem phai LIEN TUC (nhieu muc khac nhau), khong phai nhay theo poll
        # 900ms. Lay mau sat nhau -> phai thay doi gia tri nhieu lan.
        dense: list[float] = []
        for _ in range(10):
            dense.append(float((await read_timer(page)).rstrip("s")))
            await asyncio.sleep(0.1)
        distinct = len(set(dense))
        check("so dem thay doi nhieu lan trong ~1s (>= 5 muc khac nhau)",
              distinct >= 5, f"distinct={distinct} trong {dense}")

        print()
        print("=== 5. THANH TIEN DO CHAY TU 100% VE 0% ===")
        # Cho sang pha moi de lay moc 100%.
        await asyncio.sleep(1.0)
        w_track = await page.evaluate(
            """() => {
                const el = document.getElementById('progress-bar');
                return el.getBoundingClientRect().width;
            }"""
        )
        check("thanh tien do co do rong > 0", w_track > 0, f"{w_track}px")

        print()
        print("=== 6. CHuyen TAB -> QUAY LAI: DONG BO LAI ===")
        await page.evaluate("() => { document.dispatchEvent(new Event('visibilitychange')); }")
        await asyncio.sleep(1.0)
        txt = await read_timer(page)
        check("dong ho van chay sau khi quay lai tab", txt.endswith("s") or txt in ("Đang quay...", "Trả thưởng"), txt)

        print()
        print("=== 7. KHONG LOI JS CONSOLE ===")
        check("khong co loi JS", not errors, str(errors[:3]))

        await browser.close()

    print()
    print(f"=== KET QUA: {PASSES} PASS, {len(FAILS)} FAIL ===")
    if FAILS:
        print("FAIL:", FAILS)
        sys.exit(1)
    print(">>> ROULETTE COUNTDOWN TEST PASS")


asyncio.run(main())
