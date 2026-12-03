#!/usr/bin/env python3
"""
Bakcell eSIM number scraper.

Output: Number/<Category>.json, each file is a list of {"number": "055 335 24 50", "price": 50}.
Every run fully replaces the files of the selected categories, so numbers that are
no longer on the site disappear. If the 6 hour GitHub limit is near, progress is saved
and the workflow restarts itself and continues (RESUME=true).
"""

import base64
import concurrent.futures as cf
import gzip
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from playwright.sync_api import sync_playwright

MIN_PRICE = float(os.getenv("MIN_PRICE", "3"))
MAX_PAGES = int(os.getenv("MAX_PAGES_PER_TEMPLATE", "1000"))
OUT_DIR = os.getenv("OUT_DIR", "Number")
STATE_FILE = os.getenv("STATE_FILE", "state/scrape_state.json")
MODE = os.getenv("MODE", "premium").strip().lower()
RESUME = os.getenv("RESUME", "false").strip().lower() == "true"
WORKERS = max(1, int(os.getenv("WORKERS", "5")))
MAX_RUNTIME = int(os.getenv("MAX_RUNTIME_MIN", "330")) * 60
BASE_URL = "https://bakcell.com/number-sale"
API_URL = "https://esim.bakcell.com/api/number-discovery/stock/msisdn/level/organization"
PAGE_SIZE = 50
DUP_FILE = "Dublikat.json"
START = time.time()

# Order = priority when the same number shows up in two categories at an equal price.
CATEGORY_LEVELS = {
    "Platin": "1,7",
    "Qızıl": "2,8",
    "Titan": "14",
    "Gümüş": "3,9",
    "Bürünc": "15,10",
    "Xrom": "16",
    "Dəmir": "17",
    "Sadə": "4,11",
}
SADE_CATEGORIES = ["Sadə"]
PREMIUM_CATEGORIES = [c for c in CATEGORY_LEVELS if c not in SADE_CATEGORIES]


def get_target_categories(mode: str) -> list[str]:
    if mode == "sade":
        return SADE_CATEGORIES
    if mode == "all":
        return list(CATEGORY_LEVELS)
    return PREMIUM_CATEGORIES


def format_number(prefix: str, msisdn: str) -> str:
    digits = re.sub(r"\D", "", f"{prefix}{msisdn}").lstrip("0")
    if len(digits) == 9:
        return f"0{digits[0:2]} {digits[2:5]} {digits[5:7]} {digits[7:9]}"
    return f"0{digits[:2]} {digits[2:]}"


def clean_price(price: float):
    return int(price) if price == int(price) else price


def extract_list_and_pagination(data) -> tuple[list, dict]:
    if not isinstance(data, dict):
        return [], {}
    items = data.get("data")
    if isinstance(items, dict):
        items = items.get("content") or items.get("items") or items.get("data") or []
    if not isinstance(items, list):
        items = data.get("content") or data.get("items") or []
    if not isinstance(items, list):
        items = []
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    pagination = meta.get("pagination") if isinstance(meta.get("pagination"), dict) else meta
    return items, pagination


def parse_items(data, found: dict) -> None:
    items, _ = extract_list_and_pagination(data)
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            price = float(item.get("price"))
        except (TypeError, ValueError):
            continue
        if price < MIN_PRICE:
            continue
        prefix = str(item.get("prefix", "")).strip()
        msisdn = str(item.get("msisdn", "")).strip()
        if not prefix or not msisdn:
            continue
        if not prefix.startswith("0"):
            prefix = "0" + prefix
        if not (prefix.startswith("055") or prefix.startswith("099")):
            continue
        number = format_number(prefix, msisdn)
        if number not in found or price > found[number]:
            found[number] = price


def click_category(page, name: str) -> bool:
    try:
        btn = page.locator(f"button:has-text('{name}'), [role='tab']:has-text('{name}')").first
        if btn.count() == 0:
            btn = page.get_by_role("button", name=name).first
        if btn.count() == 0:
            return False
        btn.scroll_into_view_if_needed(timeout=4000)
        btn.click(timeout=5000)
        page.wait_for_timeout(1400)
        return True
    except Exception:
        return False


def build_templates(captured: list, levels_wanted: dict) -> dict:
    """levels_wanted: {levels_str: category}. Returns {category: (parsed, qs, page_param, headers)}."""
    templates = {}
    for req in captured:
        if "/stock/msisdn" not in req["url"]:
            continue
        parsed = urllib.parse.urlparse(req["url"])
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        page_param = next((c for c in ("page", "pageNumber", "pageNo", "p", "pageIndex") if c in qs), None)
        if not page_param:
            continue
        levels = ",".join(v.strip() for v in qs.get("levels", []) if v.strip())
        cat = levels_wanted.get(levels)
        if not cat or cat in templates:
            continue
        qs_no_page = {k: v for k, v in qs.items() if k != page_param}
        qs_no_page["size"] = [str(PAGE_SIZE)]
        templates[cat] = (parsed, qs_no_page, page_param, req["headers"])

    for levels, cat in levels_wanted.items():
        if cat not in templates:
            qs = {"size": [str(PAGE_SIZE)], "number": ["*******"], "levels": [levels],
                  "organization": ["1"], "msisdnType": ["E_SIM"]}
            templates[cat] = (urllib.parse.urlparse(API_URL), qs, "page", {})
            print(f"  + Şablon yaradıldı: {cat} (levels={levels})", flush=True)
    return templates


def page_url(tpl, n: int) -> str:
    parsed, qs, page_param, _ = tpl
    q = {k: list(v) for k, v in qs.items()}
    q[page_param] = [str(n)]
    return urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(q, doseq=True)))


def fetch_pw(page, tpl, n: int):
    """Sequential fetch through the browser session (3 tries)."""
    last = None
    for attempt in range(3):
        try:
            resp = page.context.request.get(page_url(tpl, n), headers=tpl[3] or None, timeout=35000)
            if resp.ok:
                return resp.json()
            last = f"HTTP {resp.status}"
        except Exception as e:
            last = str(e)
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"page={n}: {last}")


def fetch_http(tpl, n: int):
    """Thread-safe fetch for parallel mode. Returns None on any failure (caller falls back)."""
    headers = {k: v for k, v in (tpl[3] or {}).items() if not k.startswith(":")}
    headers.pop("accept-encoding", None)
    headers["Accept-Encoding"] = "gzip"
    for attempt in range(2):
        try:
            req = urllib.request.Request(page_url(tpl, n), headers=headers)
            with urllib.request.urlopen(req, timeout=35) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except Exception:
            time.sleep(1 + attempt)
    return None


def scrape_category(page, cat: str, tpl) -> dict:
    found: dict = {}
    data0 = fetch_pw(page, tpl, 0)
    items, pag = extract_list_and_pagination(data0)
    parse_items(data0, found)
    total_page = pag.get("total_page")
    print(f"   {cat}: total≈{pag.get('total', '?')} | total_page={total_page or '?'}", flush=True)

    if isinstance(total_page, int) and total_page > 1:
        if total_page > MAX_PAGES:
            raise RuntimeError(f"{cat}: total_page={total_page} > MAX_PAGES_PER_TEMPLATE={MAX_PAGES}")
        numbers = list(range(1, total_page))
        results = {}
        if WORKERS > 1:
            with cf.ThreadPoolExecutor(max_workers=WORKERS) as pool:
                for n, data in zip(numbers, pool.map(lambda x: fetch_http(tpl, x), numbers)):
                    results[n] = data
        failed = [n for n in numbers if results.get(n) is None]
        if failed and WORKERS > 1:
            print(f"   {len(failed)} səhifə paralel alınmadı, ardıcıl təkrar...", flush=True)
        for n in failed:
            results[n] = fetch_pw(page, tpl, n)
        for n in numbers:
            parse_items(results[n], found)
    elif items and pag.get("has_next") is not False:
        n, seen = 1, set()
        while n <= MAX_PAGES:
            data = fetch_pw(page, tpl, n)
            its, pg = extract_list_and_pagination(data)
            ids = {f"{x.get('prefix','')}-{x.get('msisdn','')}" for x in its if isinstance(x, dict)}
            if not its or ids <= seen:
                break
            seen |= ids
            parse_items(data, found)
            if pg.get("has_next") is False:
                break
            n += 1
    return found


def write_json_local(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def github_request(method: str, url: str, token: str, payload: Optional[dict] = None) -> Optional[dict]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "bakcell-number-scraper",
    }
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            text = resp.read().decode("utf-8")
            return json.loads(text) if text else {}
    except urllib.error.HTTPError as e:
        if e.code == 404 and method == "GET":
            return None
        raise RuntimeError(f"GitHub API xətası ({e.code}): {e.read().decode('utf-8', errors='replace')}") from e


class Repo:
    """Tiny GitHub contents-API helper. Does nothing when repo/token are not set."""

    def __init__(self):
        self.repo = os.getenv("GITHUB_REPO", "")
        self.token = os.getenv("GITHUB_TOKEN", "")
        self.branch = os.getenv("GITHUB_BRANCH", "main")
        self.enabled = bool(self.repo and self.token)

    def _url(self, path: str) -> str:
        return f"https://api.github.com/repos/{self.repo}/contents/{urllib.parse.quote(path)}"

    def _sha(self, path: str) -> Optional[str]:
        meta = github_request("GET", f"{self._url(path)}?ref={urllib.parse.quote(self.branch)}", self.token)
        return meta.get("sha") if isinstance(meta, dict) else None

    def put(self, path: str, obj, message: str) -> None:
        if not self.enabled:
            return
        content = base64.b64encode(json.dumps(obj, ensure_ascii=False, indent=1).encode("utf-8")).decode("ascii")
        body = {"message": message, "content": content, "branch": self.branch}
        sha = self._sha(path)
        if sha:
            body["sha"] = sha
        github_request("PUT", self._url(path), self.token, body)

    def delete(self, path: str, message: str) -> None:
        if not self.enabled:
            return
        sha = self._sha(path)
        if sha:
            github_request("DELETE", self._url(path), self.token,
                           {"message": message, "sha": sha, "branch": self.branch})

    def list_names(self, folder: str) -> list[str]:
        if not self.enabled:
            return []
        entries = github_request("GET", f"{self._url(folder)}?ref={urllib.parse.quote(self.branch)}", self.token)
        return [e["name"] for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def load_state() -> dict:
    if RESUME and os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                st = json.load(f)
            if st.get("mode") == MODE and st.get("min_price") == MIN_PRICE:
                print(f"Davam edilir: hazır kateqoriyalar = {list(st.get('done', {}))}", flush=True)
                return st
            print("State fərqli rejim/qiymət üçündür — sıfırdan başlanır.", flush=True)
        except (OSError, ValueError):
            pass
    return {"mode": MODE, "min_price": MIN_PRICE, "done": {}}


def set_output(key: str, value: str) -> None:
    path = os.getenv("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")


def finalize(done: dict, categories: list[str], repo: Repo) -> None:
    """Cross-category dedupe (keep cheapest), write Number/<Category>.json + Dublikat.json, drop stale files."""
    best: dict = {}
    seen: dict = {}
    for cat in categories:  # priority order
        for number, price in done[cat].items():
            seen.setdefault(number, []).append((cat, price))
            if number not in best or price < best[number][0]:
                best[number] = (price, cat)

    dups = []
    for number, where in sorted(seen.items()):
        if len(where) > 1:
            price, kept = best[number]
            prices = [p for _, p in where]
            dups.append({
                "number": number,
                "kept": kept,
                "price": clean_price(price),
                "also": [{"category": c, "price": clean_price(p)} for c, p in where if c != kept],
                "diff": clean_price(max(prices) - min(prices)),
            })
    write_json_local(os.path.join(OUT_DIR, DUP_FILE), dups)
    repo.put(f"{OUT_DIR}/{DUP_FILE}", dups, f"Sync {OUT_DIR}/{DUP_FILE} ({len(dups)} duplicates)")
    print(f"  ✓ {DUP_FILE} → {len(dups)} təkrar nömrə", flush=True)

    print(f"\n{'='*50}\nCəmi unikal nömrə (≥ {MIN_PRICE:g}): {len(best)}\n{'='*50}", flush=True)
    for cat in categories:
        rows = sorted(
            ({"number": n, "price": clean_price(p)} for n, (p, c) in best.items() if c == cat),
            key=lambda r: (-r["price"], r["number"]),
        )
        write_json_local(os.path.join(OUT_DIR, f"{cat}.json"), rows)
        repo.put(f"{OUT_DIR}/{cat}.json", rows, f"Sync {OUT_DIR}/{cat}.json ({len(rows)} numbers)")
        print(f"  ✓ {cat}.json → {len(rows)} nömrə", flush=True)

    known = {f"{c}.json" for c in CATEGORY_LEVELS} | {DUP_FILE}
    if os.path.isdir(OUT_DIR):
        for name in os.listdir(OUT_DIR):
            if name.endswith(".json") and name not in known:
                os.remove(os.path.join(OUT_DIR, name))
    for name in repo.list_names(OUT_DIR):
        if name.endswith(".json") and name not in known:
            repo.delete(f"{OUT_DIR}/{name}", f"Remove stale {OUT_DIR}/{name}")
            print(f"  ✗ köhnə fayl silindi: {name}", flush=True)

    if os.path.exists(STATE_FILE):
        os.remove(STATE_FILE)
    repo.delete(STATE_FILE, "Remove finished scrape state")


def main():
    categories = get_target_categories(MODE)
    levels_wanted = {CATEGORY_LEVELS[c]: c for c in categories}
    repo = Repo()
    state = load_state()
    done: dict = state["done"]
    todo = [c for c in categories if c not in done]

    print(f"Rejim: {MODE} | Kateqoriyalar: {', '.join(categories)} | paralel: {WORKERS}", flush=True)

    if todo:
        captured = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                locale="az-AZ",
                user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
            )
            page = context.new_page()

            def on_response(response):
                try:
                    if "application/json" in response.headers.get("content-type", "") \
                            and "msisdn" in response.url.lower():
                        captured.append({"url": response.url, "headers": dict(response.request.headers)})
                except Exception:
                    pass

            page.on("response", on_response)
            print("\nSəhifə açılır...", flush=True)
            page.goto(f"{BASE_URL}?tab=esim", wait_until="networkidle", timeout=60000)
            page.wait_for_timeout(2000)
            for cat in todo:
                print(f"  {'✓' if click_category(page, cat) else '✗'} {cat}", flush=True)

            templates = build_templates(captured, {lv: c for lv, c in levels_wanted.items() if c in todo})

            for i, cat in enumerate(todo):
                t0 = time.time()
                print(f"\n→ {cat}", flush=True)
                done[cat] = scrape_category(page, cat, templates[cat])
                print(f"   {cat}: {len(done[cat])} nömrə ({time.time() - t0:.0f} san)", flush=True)
                write_json_local(STATE_FILE, state)
                repo.put(STATE_FILE, state, f"Save scrape progress ({cat})")
                if i < len(todo) - 1 and time.time() - START > MAX_RUNTIME:
                    print("\n6 saatlıq limit yaxınlaşır — irəliləyiş saxlanıldı, workflow davam edəcək.", flush=True)
                    set_output("incomplete", "true")
                    browser.close()
                    return
            browser.close()

    if not any(done[c] for c in categories):
        raise SystemExit("XƏTA: heç bir nömrə tapılmadı. Saytdan/API-dən xəta ola bilər — heç nə silinmədi.")
    finalize(done, categories, repo)
    set_output("incomplete", "false")


if __name__ == "__main__":
    main()
