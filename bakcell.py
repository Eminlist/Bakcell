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
STATE_VERSION = 3
INDEX_FILE = os.getenv("INDEX_FILE", "data/sade_index.json.gz")
FULL = os.getenv("FULL", "false").strip().lower() == "true"
FULL_REFRESH_DAYS = 28
ROOT = "*" * 7
ALWAYS_DEPTH = int(os.getenv("ALWAYS_DEPTH", "4"))  # nodes this shallow are always re-read (sale + new number can cancel out)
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


NUMBER_LEN = 7  # digits of the msisdn that the "number" pattern filter covers


def with_number(tpl, pattern: str):
    parsed, qs, page_param, headers = tpl
    q = {k: list(v) for k, v in qs.items()}
    q["number"] = [pattern]
    return (parsed, q, page_param, headers)


def fetch_patterns(page, tpl, patterns: list) -> dict:
    """Page 0 of every number pattern: parallel first, failures retried through the browser."""
    tpls = {p: with_number(tpl, p) for p in patterns}
    res = {}
    if WORKERS > 1:
        with cf.ThreadPoolExecutor(max_workers=WORKERS) as pool:
            for p, data in zip(patterns, pool.map(lambda x: fetch_http(tpls[x], 0), patterns)):
                res[p] = data
    STATS["pages"] += len(patterns)
    for p in patterns:
        if res.get(p) is None:
            STATS["fallback"] += 1
            for attempt in range(5):
                try:
                    res[p] = fetch_pw(page, tpls[p], 0)
                    break
                except RuntimeError:
                    if attempt == 4:
                        raise
                    print(f"   {p} alınmadı, 30 san gözlənilir...", flush=True)
                    time.sleep(30)
    return res


def crawl(page, tpl, queue: list, sink, stats: dict, index: dict, purge: list, shrunk: list,
          checkpoint=None, deadline=True) -> bool:
    """Walks the number space by prefix ("3******" -> "33*****" ...) until a pattern holds <= 50 numbers
    (the site's plain paging overlaps and misses numbers; one page of a small pattern is complete).
    queue items are [pattern, old_total]; a node whose total equals the stored one is skipped with its whole
    subtree. Re-read leaves are reported through sink(); `purge` lists patterns whose old numbers must go.
    Returns True when the queue is empty, False when stopped by the time limit."""
    batch = WORKERS * 40
    n_batches = 0
    while queue:
        if deadline and time.time() - START > MAX_RUNTIME:
            return False
        take = [queue.pop() for _ in range(min(batch, len(queue)))]
        results = fetch_patterns(page, tpl, [p for p, _ in take])
        for p, old in take:
            data = results[p]
            items, pag = extract_list_and_pagination(data)
            total = pag.get("total")
            if not isinstance(total, int):
                total = len(items)
            if p == ROOT:
                stats["root_total"] = total
            index[p] = total
            depth = len(p.rstrip("*"))
            is_leaf = (total <= PAGE_SIZE and len(items) >= total) or depth >= NUMBER_LEN
            if old is not None and old == total and (is_leaf or depth > ALWAYS_DEPTH):
                continue  # unchanged subtree
            if old is not None and old > PAGE_SIZE and (total <= PAGE_SIZE or depth >= NUMBER_LEN):
                shrunk.append(p)  # was internal, now a leaf: forget old children
            if total == 0:
                purge.append(p)
                continue
            if is_leaf:
                if depth >= NUMBER_LEN and total > len(items):
                    stats["incomplete"] = stats.get("incomplete", 0) + 1
                purge.append(p)
                sink(data)
                stats["leaves"] = stats.get("leaves", 0) + 1
                stats["leaf_total"] = stats.get("leaf_total", 0) + total
            else:
                if old is not None and old <= PAGE_SIZE:
                    purge.append(p)  # was a leaf, now splits
                for d in "0123456789":
                    child = p[:depth] + d + "*" * (NUMBER_LEN - depth - 1)
                    queue.append([child, index.get(child)])
        n_batches += 1
        if checkpoint and n_batches % 25 == 0:
            checkpoint()
    return True


def drop_descendants(index: dict, shrunk: list) -> None:
    if not shrunk:
        return
    prefixes = {p.rstrip("*") for p in shrunk}
    for key in list(index):
        d = key.rstrip("*")
        if any(d[:k] in prefixes for k in range(1, len(d))):
            del index[key]


def scrape_category(page, cat: str, tpl) -> dict:
    found: dict = {}
    stats: dict = {}
    crawl(page, tpl, [[ROOT, None]], lambda d: parse_items(d, found), stats, {}, [], [], deadline=False)
    print(f"   {cat}: saytda {stats.get('root_total', '?')}, yarpaq={stats.get('leaves', 0)}, "
          f"toplanan={stats.get('leaf_total', 0)}, tam alınmayan={stats.get('incomplete', 0)}", flush=True)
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


def git_blob_sha(text) -> str:
    data = text if isinstance(text, bytes) else text.encode("utf-8")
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

    def put_bytes(self, path: str, data: bytes, message: str) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        if not self.remote:
            return
        folder, name = os.path.dirname(path), os.path.basename(path)
        sha = self._listing(folder).get(name)
        if sha == git_blob_sha(data):
            return
        body = {"message": message, "content": base64.b64encode(data).decode("ascii"), "branch": self.branch}
        if sha:
            body["sha"] = sha
        github_request("PUT", self._url(path), self.token, body)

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
    path = state_path("progress.json")
    if RESUME and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                old = json.load(f)
            if old.get("v") == STATE_VERSION and old.get("mode") == MODE and old.get("min_price") == MIN_PRICE:
                simple = {"nums": array("I"), "prices": array("I")}
                st = old
                for key, fname in (("nums", "simple_nums.bin"), ("prices", "simple_prices.bin")):
                    p = state_path(fname)
                    if os.path.exists(p):
                        with open(p, "rb") as f:
                            simple[key].frombytes(f.read())
                if len(simple["nums"]) != len(simple["prices"]):
                    raise ValueError("state arrays mismatch")
                print(f"Davam edilir: hazır = {list(st['done'])}, Sadə növbə = {len(st['simple_queue'] or [])}, "
                      f"Sadə nömrə = {len(simple['nums'])}", flush=True)
                return st, simple
            print("State fərqli rejim/qiymət üçündür — sıfırdan başlanır.", flush=True)
        except (OSError, ValueError) as e:
            print(f"State oxunmadı ({e}) — sıfırdan başlanır.", flush=True)
    return {"v": STATE_VERSION, "mode": MODE, "min_price": MIN_PRICE, "done": {}, "simple_queue": None,
            "stats": {}, "index": None, "purge": [], "shrunk": [], "built": None,
            "incremental": False}, {"nums": array("I"), "prices": array("I")}


def set_output(key: str, value: str) -> None:
    path = os.getenv("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")


# ------------------------------------------------------------- "Sadə" scrape ----
def load_index() -> tuple[dict, Optional[float]]:
    """Stored node totals of the previous crawl (empty -> full crawl)."""
    if FULL or not os.path.exists(INDEX_FILE):
        return {}, None
    try:
        with gzip.open(INDEX_FILE, "rt", encoding="utf-8") as f:
            d = json.load(f)
        built = d.get("built", 0)
        if time.time() - built > FULL_REFRESH_DAYS * 86400:
            print("İndeks 28 gündən köhnədir — tam yoxlama.", flush=True)
            return {}, None
        return d["nodes"], built
    except (OSError, ValueError, KeyError):
        return {}, None


def save_index(index: dict, built: float, out: Output) -> None:
    raw = json.dumps({"built": built, "nodes": index}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    out.put_bytes(INDEX_FILE, gzip.compress(raw, mtime=0), "Update Sadə index")


SIMPLE_NAME = re.compile(r"^(?:([0-9.]+)_)?(0(?:55|99))_([0-9]{2})\.json$")


def read_existing_simple() -> dict:
    """{price: set(int)} from the checked-out Number/Simple files."""
    groups: dict = {}
    folder = os.path.join(OUT_DIR, "Simple")
    if not os.path.isdir(folder):
        return groups
    for name in os.listdir(folder):
        m = SIMPLE_NAME.match(name)
        if not m:
            continue
        price = float(m.group(1)) if m.group(1) else float(SIMPLE_PRICE)
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            groups.setdefault(price, set()).update(num_to_int(x) for x in json.load(f))
    return groups


def purged(n: int, prefixes: set) -> bool:
    msisdn = f"{n:09d}"[2:]
    return any(msisdn[:k] in prefixes for k in range(1, 8))


def simple_final_groups(simple: dict, st: dict) -> dict:
    fresh = simple_by_price(simple)
    if not st["incremental"]:
        return fresh
    existing = read_existing_simple()
    prefixes = {p.rstrip("*") for p in st["purge"]}
    old_total = sum(len(v) for v in existing.values())
    merged: dict = {}
    for price, nums in existing.items():
        merged[price] = set() if "" in prefixes else {n for n in nums if not purged(n, prefixes)}
    for price, nums in fresh.items():
        merged.setdefault(price, set()).update(nums)
    seen: set = set()
    for price in sorted(merged):
        merged[price] -= seen
        seen |= merged[price]
    new_total = len(seen)
    print(f"   Sadə fərq: köhnə={old_total}, yeni={new_total}, yenidən oxunan nömrə={len(simple["nums"])}", flush=True)
    if old_total and new_total < old_total * 0.5:
        raise SystemExit("XƏTA: Sadə siyahı 50%-dən çox azalır — şübhəli, heç nə silinmədi.")
    return merged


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
    if st["index"] is None:  # fresh start: load the stored totals of the previous crawl
        old, built = load_index()
        st["index"] = dict(old)
        st["incremental"] = bool(old)
        st["built"] = built or time.time()
        print(f"   Rejim: {'artımlı (yalnız dəyişənlər)' if old else 'tam yoxlama'} | indeks: {len(old)} düyün", flush=True)
    if "partial_ok" not in st:  # decided once per build
        st["partial_ok"] = not st["incremental"] and not out.has_files(os.path.join(OUT_DIR, "Simple"))
        print(f"   Saatlıq yarımçıq yazma: {'bəli (ilk tam yığım)' if st['partial_ok'] else 'xeyr'}", flush=True)
    index = st["index"]
    if st["simple_queue"] is None:
        st["simple_queue"] = [[ROOT, index.get(ROOT)]]
    queue = st["simple_queue"]
    stats = st["stats"]
    last_publish = [time.time()]
    last_log = [time.time()]
    last_save = [time.time()]

    def sink(data):
        tmp: dict = {}
        parse_items(data, tmp)
        for number, price in tmp.items():
            simple["nums"].append(num_to_int(number))
            simple["prices"].append(int(round(price * 100)))

    def checkpoint():
        if time.time() - last_save[0] > 300:
            save_state(st, simple)
            last_save[0] = time.time()
        if time.time() - last_log[0] > 300:
            last_log[0] = time.time()
            elapsed = (time.time() - START) / 60
            print(f"   Sadə: toplanan={stats.get('leaf_total', 0)}/{stats.get('root_total', '?')} | "
                  f"nömrə={len(simple['nums'])} | növbə={len(queue)} | {elapsed:.0f} dəq | "
                  f"paralel alınmayan: {STATS['fallback']}/{STATS['pages']}", flush=True)
        if st.get("partial_ok") and time.time() - last_publish[0] >= PUBLISH_INTERVAL:
            t0 = time.time()
            publish_partial(simple, out)
            time.sleep(max(0, PAUSE_SEC - (time.time() - t0)))
            last_publish[0] = time.time()

    finished = crawl(page, tpl, queue, sink, stats, index, st["purge"], st["shrunk"], checkpoint)
    if not finished and st.get("partial_ok"):
        publish_partial(simple, out)
    if finished:
        drop_descendants(index, st["shrunk"])
        st["shrunk"] = []
        if index.get(ROOT) == 0:
            raise SystemExit("XƏTA: Sadə üçün 0 nömrə göründü. Saytdan/API-dən xəta ola bilər — heç nə silinmədi.")
    save_state(st, simple)
    print(f"   Sadə: yarpaq={stats.get('leaves', 0)}, toplanan={stats.get('leaf_total', 0)}, "
          f"saytda={stats.get('root_total', '?')}, tam alınmayan={stats.get('incomplete', 0)}", flush=True)
    return finished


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
            prefix = "" if price == SIMPLE_PRICE else f"{clean_price(price)}_"
            buckets: dict = {}
            for i in sorted(nums):
                d = f"{i:09d}"
                buckets.setdefault(f"0{d[0:2]}_{d[2:4]}", []).append(int_to_num(i))
            for key, lst in buckets.items():
                sfiles[f"{prefix}{key}.json"] = json.dumps(lst, ensure_ascii=False, separators=(",", ":"))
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
    simple_todo = do_simple and st["simple_queue"] != []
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
            browser.close()

    if not finished_simple:
        print("\n6 saatlıq limit yaxınlaşır — irəliləyiş saxlanıldı, workflow davam edəcək.", flush=True)
        set_output("incomplete", "true")
        return

    groups = simple_final_groups(simple, st) if do_simple else None
    count = sum(len(v) for v in done.values()) + (sum(len(g) for g in groups.values()) if groups else 0)
    if count == 0 or (do_simple and not groups):
        raise SystemExit("XƏTA: nömrə tapılmadı. Saytdan/API-dən xəta ola bilər — heç nə silinmədi.")
    finalize(done, prem_cats, groups, out)
    if do_simple:
        save_index(st["index"], st["built"], out)
    shutil.rmtree(STATE_DIR, ignore_errors=True)
    set_output("incomplete", "false")


if __name__ == "__main__":
    main()
