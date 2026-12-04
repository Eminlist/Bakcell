#!/usr/bin/env python3
"""Speed test: latency per request, parallel failure rate (1/6/12/30 workers)."""
import concurrent.futures as cf
import random
import time

from playwright.sync_api import sync_playwright

import bakcell as b


def main():
    captured = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(locale="az-AZ").new_page()
        page.on("response", lambda r: captured.append({"url": r.url, "headers": dict(r.request.headers)})
                if "msisdn" in r.url.lower() and "json" in r.headers.get("content-type", "") else None)
        page.goto(f"{b.BASE_URL}?tab=esim", wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2000)
        b.click_category(page, "Bürünc")
        tpl = b.build_templates(captured, {"15,10": "Bürünc"})["Bürünc"]
        random.seed(7)
        pats = [f"{random.randrange(1000):03d}****" for _ in range(300)]

        print("\n== sequential via browser (40 requests) ==", flush=True)
        t0 = time.time()
        for pat in pats[:40]:
            b.fetch_pw(page, b.with_number(tpl, pat), 0)
        dt = time.time() - t0
        print(f"{40 / dt:.1f} req/s ({dt / 40 * 1000:.0f} ms each)", flush=True)

        for workers in (1, 6, 12, 30):
            t0 = time.time()
            with cf.ThreadPoolExecutor(max_workers=workers) as pool:
                res = list(pool.map(lambda x: b.fetch_http(b.with_number(tpl, x), 0), pats))
            dt = time.time() - t0
            fails = sum(1 for r in res if r is None)
            print(f"\n== threads={workers}: {len(pats)} requests in {dt:.1f}s = {len(pats) / dt:.1f} req/s, "
                  f"failed (None) = {fails} ==", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
