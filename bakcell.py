#!/usr/bin/env python3
"""
Bakcell eSIM number scraper.

Output (folder Number/), files hold only numbers, the price is in the file name:
  Platinum_1800.json, Gold_400.json, Silver_125.json, Silver_300.json, ...  -> premium
  Simple/1.json, Simple/2.json, ...  -> "Sadə" numbers (3 AZN), <=300 000 numbers per file
  Dublikat.json  -> numbers found in two categories (cheapest one is kept)
Every run fully replaces the files of the selected categories, so numbers that are no
longer on the site disappear. Progress is stored in state/ so a run that nears the 6 hour
GitHub limit can stop and the workflow restarts itself (RESUME=true).
"""

import base64
import hashlib
from array import array
import concurrent.futures as cf
import gzip
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from playwright.sync_api import sync_playwright

MIN_PRICE = float(os.getenv("MIN_PRICE", "3"))
MAX_PAGES = int(os.getenv("MAX_PAGES_PER_TEMPLATE", "1000"))
OUT_DIR = os.getenv("OUT_DIR", "Number")
STATE_DIR = os.getenv("STATE_DIR", "state")
SIMPLE_CHUNK = int(os.getenv("SIMPLE_CHUNK", "300000"))
SIMPLE_PRICE = 3
MODE = os.getenv("MODE", "premium").strip().lower()
RESUME = os.getenv("RESUME", "false").strip().lower() == "true"
WORKERS = max(1, int(os.getenv("WORKERS", "12")))
MAX_RUNTIME = int(os.getenv("MAX_RUNTIME_MIN", "330")) * 60
CHECKPOINT_PAGES = 2000
PUBLISH_INTERVAL = int(os.getenv("PUBLISH_MIN", "60")) * 60
PAUSE_SEC = int(os.getenv("PAUSE_SEC", "60"))
BASE_URL = "https://bakcell.com/number-sale"
API_URL = "https://esim.bakcell.com/api/number-discovery/stock/msisdn/level/organization"
PAGE_SIZE = 50
DUP_FILE = "Dublikat.json"
START = time.time()
STATS = {"pages": 0, "fallback": 0}

ENGLISH = {"Platin": "Platinum", "Qızıl": "Gold", "Titan": "Titanium", "Gümüş": "Silver",
           "Bürünc": "Bronze", "Xrom": "Chrome", "Dəmir": "Iron", "Sadə": "Simple"}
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


def github_request(method: str, url: str, token: str, payload: Optional[dict] = None):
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
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                text = resp.read().decode("utf-8")
                return json.loads(text) if text else {}
        except urllib.error.HTTPError as e:
            if e.code == 404 and method == "GET":
                return None
            if e.code in (500, 502, 503, 504) and attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            raise RuntimeError(f"GitHub API xətası ({e.code}): {e.read().decode('utf-8', errors='replace')}") from e
        except (urllib.error.URLError, TimeoutError):
            if attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))


def git_blob_sha(text: str) -> str:
    data = text.encode("utf-8")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class Output:
    """Writes a folder locally and (when repo/token are set) to GitHub. Unchanged files are skipped."""

    def __init__(self):
        self.repo = os.getenv("GITHUB_REPO", "")
        self.token = os.getenv("GITHUB_TOKEN", "")
        self.branch = os.getenv("GITHUB_BRANCH", "main")
        self.remote = bool(self.repo and self.token)

    def _url(self, path: str) -> str:
        return f"https://api.github.com/repos/{self.repo}/contents/{urllib.parse.quote(path)}"

    def _listing(self, folder: str) -> dict:
        entries = github_request("GET", f"{self._url(folder)}?ref={urllib.parse.quote(self.branch)}", self.token)
        if not isinstance(entries, list):
            return {}
        return {e["name"]: e["sha"] for e in entries if e.get("type") == "file"}

    def has_files(self, folder: str) -> bool:
        if self.remote:
            return bool(self._listing(folder))
        return os.path.isdir(folder) and any(n.endswith(".json") for n in os.listdir(folder))

    def sync_folder(self, folder: str, files: dict, purge) -> None:
        """files: {name: text}. purge(name) -> True if an existing file not in `files` must be deleted."""
        os.makedirs(folder, exist_ok=True)
        for name, text in files.items():
            with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                f.write(text)
        for name in os.listdir(folder):
            if name.endswith(".json") and name not in files and purge(name):
                os.remove(os.path.join(folder, name))
        if not self.remote:
            return
        existing = self._listing(folder)
        for name, text in files.items():
            if existing.get(name) == git_blob_sha(text):
                continue
            body = {
                "message": f"Sync {folder}/{name}",
                "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
                "branch": self.branch,
            }
            if name in existing:
                body["sha"] = existing[name]
            github_request("PUT", self._url(f"{folder}/{name}"), self.token, body)
        for name, sha in existing.items():
            if name.endswith(".json") and name not in files and purge(name):
                github_request("DELETE", self._url(f"{folder}/{name}"), self.token,
                               {"message": f"Remove stale {folder}/{name}", "sha": sha, "branch": self.branch})
                print(f"  ✗ köhnə fayl silindi: {folder}/{name}", flush=True)


PREMIUM_NAME = re.compile(r"^(%s)_[0-9.]+\.json$" % "|".join(v for k, v in ENGLISH.items() if k != "Sadə"))


def num_to_int(number: str) -> int:
    return int(number.replace(" ", ""))


def int_to_num(i: int) -> str:
    d = f"{i:09d}"
    return f"0{d[0:2]} {d[2:5]} {d[5:7]} {d[7:9]}"


# ---------------------------------------------------------------- state ---------
def state_path(name: str) -> str:
    return os.path.join(STATE_DIR, name)


def save_state(st: dict, simple: dict) -> None:
    os.makedirs(STATE_DIR, exist_ok=True)
    for key, fname in (("nums", "simple_nums.bin"), ("prices", "simple_prices.bin")):
        with open(state_path(fname), "wb") as f:
            simple[key].tofile(f)
    tmp = state_path("progress.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, state_path("progress.json"))


def load_state() -> tuple[dict, dict]:
    st = {"mode": MODE, "min_price": MIN_PRICE, "done": {}, "simple_next": 0}
    simple = {"nums": array("I"), "prices": array("I")}
    path = state_path("progress.json")
    if RESUME and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                old = json.load(f)
            if old.get("mode") == MODE and old.get("min_price") == MIN_PRICE:
                st = old
                for key, fname in (("nums", "simple_nums.bin"), ("prices", "simple_prices.bin")):
                    p = state_path(fname)
                    if os.path.exists(p):
                        with open(p, "rb") as f:
                            simple[key].frombytes(f.read())
                if len(simple["nums"]) != len(simple["prices"]):
                    raise ValueError("state arrays mismatch")
                print(f"Davam edilir: hazır = {list(st['done'])}, Sadə səhifə = {st['simple_next']}, "
                      f"Sadə nömrə = {len(simple['nums'])}", flush=True)
                return st, simple
            print("State fərqli rejim/qiymət üçündür — sıfırdan başlanır.", flush=True)
        except (OSError, ValueError) as e:
            print(f"State oxunmadı ({e}) — sıfırdan başlanır.", flush=True)
    return {"mode": MODE, "min_price": MIN_PRICE, "done": {}, "simple_next": 0}, \
        {"nums": array("I"), "prices": array("I")}


def set_output(key: str, value: str) -> None:
    path = os.getenv("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")


# ------------------------------------------------------------- "Sadə" scrape ----
def fetch_window(page, tpl, pages: list) -> dict:
    """Fetch many pages: parallel first, failures retried through the browser (with pauses)."""
    results = {}
    if WORKERS > 1:
        with cf.ThreadPoolExecutor(max_workers=WORKERS) as pool:
            for n, data in zip(pages, pool.map(lambda x: fetch_http(tpl, x), pages)):
                results[n] = data
    STATS["pages"] += len(pages)
    for n in pages:
        if results.get(n) is None:
            STATS["fallback"] += 1
            for attempt in range(5):
                try:
                    results[n] = fetch_pw(page, tpl, n)
                    break
                except RuntimeError:
                    if attempt == 4:
                        raise
                    print(f"   page={n} alınmadı, 30 san gözlənilir...", flush=True)
                    time.sleep(30)
    return results


def publish_partial(simple: dict, out: Output) -> None:
    """First full build only: write what has been collected so far (page order, append-only chunks)."""
    default = SIMPLE_PRICE * 100
    nums = [n for n, p in zip(simple["nums"], simple["prices"]) if p == default]
    files = {}
    for k in range(0, len(nums), SIMPLE_CHUNK):
        chunk = [int_to_num(i) for i in nums[k:k + SIMPLE_CHUNK]]
        files[f"{k // SIMPLE_CHUNK + 1}.json"] = json.dumps(chunk, ensure_ascii=False, separators=(",", ":"))
    out.sync_folder(os.path.join(OUT_DIR, "Simple"), files, purge=lambda n: False)
    print(f"   Sadə yarımçıq siyahı yazıldı: {len(nums)} nömrə, {len(files)} fayl", flush=True)


def scrape_simple(page, tpl, st: dict, simple: dict, out: Output) -> bool:
    """Returns True when finished, False when stopped because of the time limit."""
    data0 = fetch_pw(page, tpl, 0)
    _, pag = extract_list_and_pagination(data0)
    total = pag.get("total_page")
    if not isinstance(total, int):
        raise RuntimeError("Sadə: total_page tapılmadı")
    print(f"   Sadə: total≈{pag.get('total', '?')} | total_page={total}", flush=True)

    def add(data):
        tmp: dict = {}
        parse_items(data, tmp)
        for number, price in tmp.items():
            simple["nums"].append(num_to_int(number))
            simple["prices"].append(int(round(price * 100)))

    if "partial_ok" not in st:  # decided once per build (also for state saved by older versions)
        st["partial_ok"] = not out.has_files(os.path.join(OUT_DIR, "Simple"))
        print(f"   Saatlıq yarımçıq yazma: {'bəli (ilk tam yığım)' if st['partial_ok'] else 'xeyr (tam siyahı artıq var)'}", flush=True)
    if st["simple_next"] == 0:
        add(data0)
        st["simple_next"] = 1
    last_publish = time.time()
    window = WORKERS * 25
    last_ckpt = st["simple_next"]
    while st["simple_next"] < total:
        n = st["simple_next"]
        if time.time() - START > MAX_RUNTIME:
            if st.get("partial_ok"):
                publish_partial(simple, out)
            save_state(st, simple)
            return False
        if st.get("partial_ok") and time.time() - last_publish >= PUBLISH_INTERVAL:
            t0 = time.time()
            publish_partial(simple, out)
            save_state(st, simple)
            time.sleep(max(0, PAUSE_SEC - (time.time() - t0)))
            last_publish = time.time()
        pages = list(range(n, min(n + window, total)))
        results = fetch_window(page, tpl, pages)
        for p in pages:
            add(results[p])
        st["simple_next"] = pages[-1] + 1
        if st["simple_next"] - last_ckpt >= CHECKPOINT_PAGES:
            save_state(st, simple)
            last_ckpt = st["simple_next"]
            elapsed = (time.time() - START) / 60
            print(f"   Sadə: page={st['simple_next']}/{total} | nömrə={len(simple['nums'])} | {elapsed:.0f} dəq | "
                  f"paralel alınmayan: {STATS['fallback']}/{STATS['pages']}", flush=True)
    return True


def simple_by_price(simple: dict) -> dict:
    """{price: set(int)}; a number found at two prices stays at the cheaper one."""
    groups: dict = {}
    for n, p in zip(simple["nums"], simple["prices"]):
        groups.setdefault(p / 100, set()).add(n)
    seen: set = set()
    for price in sorted(groups):
        groups[price] -= seen
        seen |= groups[price]
    return groups


# ----------------------------------------------------------------- output -------
def finalize(done: dict, prem_cats: list, groups: Optional[dict], out: Output) -> None:
    """Writes Number/ files. groups=None -> only premium (early publish); the Simple folder is untouched."""
    files: dict = {}
    dups = []
    if prem_cats:
        best: dict = {}
        seen: dict = {}
        for cat in prem_cats:  # priority order
            for number, price in done.get(cat, {}).items():
                seen.setdefault(number, []).append((ENGLISH[cat], price))
                if number not in best or price < best[number][0]:
                    best[number] = (price, ENGLISH[cat])
        for price, nums in (groups or {}).items():
            for number in list(best):
                if num_to_int(number) in nums:
                    seen[number].append(("Simple", price))
                    if price < best[number][0]:
                        best[number] = (price, "Simple")
        for number, where in sorted(seen.items()):
            if len(where) > 1:
                price, kept = best[number]
                prices = [p for _, p in where]
                dups.append({
                    "number": number, "kept": kept, "price": clean_price(price),
                    "also": [{"category": c, "price": clean_price(p)} for c, p in where if c != kept],
                    "diff": clean_price(max(prices) - min(prices)),
                })
        by_file: dict = {}
        for number, (price, cat) in best.items():
            if cat != "Simple":
                by_file.setdefault(f"{cat}_{clean_price(price)}.json", []).append(number)
        for name, nums in by_file.items():
            files[name] = json.dumps(sorted(nums), ensure_ascii=False, indent=1)
        files[DUP_FILE] = json.dumps(dups, ensure_ascii=False, indent=1)
        print(f"\n  Premium fayllar: {len(by_file)} | təkrar nömrə: {len(dups)}", flush=True)
        for name in sorted(by_file):
            print(f"    {name} → {len(by_file[name])}", flush=True)
        out.sync_folder(
            OUT_DIR, files,
            purge=lambda n: bool(PREMIUM_NAME.match(n)) or n != DUP_FILE,  # also drops legacy files
        )

    if groups is not None:
        sfiles: dict = {}
        for price, nums in sorted(groups.items()):
            ordered = sorted(nums)
            prefix = "" if price == SIMPLE_PRICE else f"{clean_price(price)}_"
            for k in range(0, len(ordered), SIMPLE_CHUNK):
                chunk = [int_to_num(i) for i in ordered[k:k + SIMPLE_CHUNK]]
                sfiles[f"{prefix}{k // SIMPLE_CHUNK + 1}.json"] = json.dumps(chunk, ensure_ascii=False, separators=(",", ":"))
        total = sum(len(g) for g in groups.values())
        print(f"\n  Sadə: {total} nömrə → {len(sfiles)} fayl", flush=True)
        out.sync_folder(os.path.join(OUT_DIR, "Simple"), sfiles, purge=lambda n: True)


def main():
    categories = get_target_categories(MODE)
    prem_cats = [c for c in categories if c != "Sadə"]
    do_simple = "Sadə" in categories
    out = Output()
    st, simple = load_state()
    done: dict = st["done"]
    todo = [c for c in prem_cats if c not in done]
    simple_todo = do_simple and (st["simple_next"] == 0 or st.get("simple_total") is None
                                 or st["simple_next"] < st["simple_total"])
    print(f"Rejim: {MODE} | Kateqoriyalar: {', '.join(categories)} | paralel: {WORKERS}", flush=True)

    finished_simple = not do_simple
    if todo or simple_todo:
        want = {CATEGORY_LEVELS[c]: c for c in (todo + (["Sadə"] if simple_todo else []))}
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
            for cat in want.values():
                print(f"  {'✓' if click_category(page, cat) else '✗'} {cat}", flush=True)
            templates = build_templates(captured, want)

            for cat in todo:
                t0 = time.time()
                print(f"\n→ {cat}", flush=True)
                done[cat] = scrape_category(page, cat, templates[cat])
                print(f"   {cat}: {len(done[cat])} nömrə ({time.time() - t0:.0f} san)", flush=True)
                save_state(st, simple)

            if todo and do_simple:
                finalize(done, prem_cats, None, out)  # publish premium early

            if simple_todo:
                print("\n→ Sadə", flush=True)
                finished_simple = scrape_simple(page, templates["Sadə"], st, simple, out)
                if finished_simple:
                    st["simple_total"] = st["simple_next"]
                    save_state(st, simple)
            browser.close()

    if not finished_simple:
        print("\n6 saatlıq limit yaxınlaşır — irəliləyiş saxlanıldı, workflow davam edəcək.", flush=True)
        set_output("incomplete", "true")
        return

    groups = simple_by_price(simple) if do_simple else None
    count = sum(len(v) for v in done.values()) + (sum(len(g) for g in groups.values()) if groups else 0)
    if count == 0 or (do_simple and not groups):
        raise SystemExit("XƏTA: nömrə tapılmadı. Saytdan/API-dən xəta ola bilər — heç nə silinmədi.")
    finalize(done, prem_cats, groups, out)
    shutil.rmtree(STATE_DIR, ignore_errors=True)
    set_output("incomplete", "false")


if __name__ == "__main__":
    main()
