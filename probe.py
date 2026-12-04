#!/usr/bin/env python3
"""Speed test: latency per request, parallel failure rate (1/6/12/30 workers)."""
import concurrent.futures as cf
import os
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
        random.seed(int(os.getenv("SHARD", "0")) + 100)
        pats = [f"{random.randrange(10000):04d}***" for _ in range(900)]
        t0 = time.time()
        with cf.ThreadPoolExecutor(max_workers=30) as pool:
            res = list(pool.map(lambda x: b.fetch_http(b.with_number(tpl, x), 0), pats))
        dt = time.time() - t0
        fails = sum(1 for r in res if r is None)
        print(f"\n== shard {os.getenv('SHARD')}: threads=30, {len(pats)} requests in {dt:.1f}s = "
              f"{len(pats) / dt:.1f} req/s, failed = {fails} ==", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
