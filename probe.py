#!/usr/bin/env python3
"""Diagnostics: is the Bakcell pagination stable, does the number pattern filter work, max page size."""
import copy
import time

from playwright.sync_api import sync_playwright

import bakcell as b


def get(page, tpl, n, **over):
    parsed, qs, pp, headers = tpl
    qs2 = copy.deepcopy(qs)
    for k, v in over.items():
        qs2[k] = [str(v)]
    return b.fetch_pw(page, (parsed, qs2, pp, headers), n)


def ids(data):
    items, _ = b.extract_list_and_pagination(data)
    return [f"{x.get('prefix')}{x.get('msisdn')}" for x in items]


def main():
    captured = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(locale="az-AZ").new_page()
        page.on("response", lambda r: captured.append({"url": r.url, "headers": dict(r.request.headers)})
                if "msisdn" in r.url.lower() and "json" in r.headers.get("content-type", "") else None)
        page.goto(f"{b.BASE_URL}?tab=esim", wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2000)
        want = {"1,7": "Platin", "15,10": "Bürünc"}
        for c in want.values():
            b.click_category(page, c)
        tpls = b.build_templates(captured, want)
        pl, br = tpls["Platin"], tpls["Bürünc"]

        print("\n== A. same page requested 3 times (Bürünc page 0, 5) ==", flush=True)
        for n in (0, 5):
            runs = [ids(get(page, br, n)) for _ in range(3)]
            print(f"page {n}: identical={runs[0] == runs[1] == runs[2]} first={runs[0][:3]}", flush=True)

        _, pag = b.extract_list_and_pagination(get(page, br, 0))
        print("pagination meta:", pag, flush=True)
        total = pag.get("total")
        pages = pag.get("total_page")

        print(f"\n== B. full Bürünc sweeps (total={total}, pages={pages}) ==", flush=True)
        seen = set()
        for sweep in range(1, 4):
            for n in range(pages):
                seen |= set(ids(get(page, br, n)))
            print(f"after sweep {sweep}: unique={len(seen)} / total={total}", flush=True)

        print("\n== C. number pattern filter (Bürünc) ==", flush=True)
        for pat in ("*******", "3******", "33*****"):
            d = get(page, br, 0, number=pat)
            its = ids(d)
            _, pg = b.extract_list_and_pagination(d)
            print(f"number={pat}: total={pg.get('total')} pages={pg.get('total_page')} sample={its[:3]}", flush=True)
        s = 0
        for dgt in "0123456789":
            _, pg = b.extract_list_and_pagination(get(page, br, 0, number=f"{dgt}******"))
            s += pg.get("total") or 0
        print(f"sum of totals for d****** = {s}", flush=True)

        print("\n== D. page size ==", flush=True)
        for size in (50, 100, 500, 1000):
            try:
                t0 = time.time()
                d = get(page, br, 0, size=size)
                _, pg = b.extract_list_and_pagination(d)
                print(f"size={size}: items={len(ids(d))} total_page={pg.get('total_page')} {time.time()-t0:.1f}s", flush=True)
            except Exception as e:
                print(f"size={size}: {e}", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
