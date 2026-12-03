#!/usr/bin/env python3
"""
Bakcell eSIM Nömrə Skraperi - Final stabil versiya
"""

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional
from playwright.sync_api import sync_playwright

MIN_PRICE = float(os.getenv("MIN_PRICE", "3"))
MAX_PAGES_PER_TEMPLATE = int(os.getenv("MAX_PAGES_PER_TEMPLATE", "300"))
MAX_TOTAL_ITEMS = int(os.getenv("MAX_TOTAL_ITEMS", "0"))
LOCAL_DIR = os.getenv("LOCAL_DIR", "nomrəler")
GITHUB_FOLDER = os.getenv("GITHUB_FOLDER", "nomrəler")
MODE = os.getenv("MODE", "premium").strip().lower()
BASE_URL = "https://bakcell.com/number-sale"
PAGE_SIZE = 50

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

PREMIUM_CATEGORIES = ["Platin", "Qızıl", "Titan", "Gümüş", "Bürünc", "Xrom", "Dəmir"]
SADE_CATEGORIES = ["Sadə"]


def get_target_categories(mode: str) -> list[str]:
    if mode == "sade":
        return SADE_CATEGORIES
    if mode == "all":
        return PREMIUM_CATEGORIES + SADE_CATEGORIES
    return PREMIUM_CATEGORIES


def level_mode(levels: str) -> Optional[str]:
    for cat, lv in CATEGORY_LEVELS.items():
        if lv == levels:
            return "sade" if cat in SADE_CATEGORIES else "premium"
    return None


def get_target_levels(mode: str) -> set[str]:
    cats = get_target_categories(mode)
    return {CATEGORY_LEVELS[c] for c in cats if c in CATEGORY_LEVELS}


def format_number(prefix: str, msisdn: str) -> str:
    full = f"{prefix}{msisdn}".replace(" ", "")
    digits = re.sub(r"\D", "", full).lstrip("0")
    if len(digits) == 9:
        return f"0{digits[0:2]} {digits[2:5]} {digits[5:7]} {digits[7:9]}"
    return f"0{digits[:2]} {digits[2:]}"


def price_filename(price: float) -> str:
    if price == int(price):
        return f"{int(price)}.json"
    return f"{price:g}.json"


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


def parse_items(data, found: dict) -> int:
    items, _ = extract_list_and_pagination(data)
    added = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_price = item.get("price")
        if raw_price is None:
            continue
        try:
            price = float(raw_price)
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

        formatted = format_number(prefix, msisdn)
        if formatted not in found or price > found[formatted]:
            found[formatted] = price
            added += 1
    return added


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


def fetch_all_pages_for_templates(page, captured_requests: list, found_by_mode: dict, target_levels: set[str]):
    seen_templates = set()
    templates = []

    for req_info in captured_requests:
        raw_url = req_info["url"]
        if "/stock/msisdn" not in raw_url:
            continue

        parsed = urllib.parse.urlparse(raw_url)
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

        page_param = None
        for candidate in ["page", "pageNumber", "pageNo", "p", "pageIndex"]:
            if candidate in qs:
                page_param = candidate
                break
        if not page_param:
            continue

        levels_list = qs.get("levels", [])
        levels_str = ",".join(v.strip() for v in levels_list if v.strip()) if levels_list else ""

        # Boş levels (ALL) və hədəfdə olmayanları at
        if not levels_str or levels_str not in target_levels:
            continue

        qs_no_page = {k: v for k, v in qs.items() if k != page_param}
        qs_no_page["size"] = [str(PAGE_SIZE)]

        template_key = (parsed.netloc, parsed.path, json.dumps(qs_no_page, sort_keys=True))
        if template_key in seen_templates:
            continue
        seen_templates.add(template_key)

        templates.append((parsed, qs_no_page, page_param, req_info["headers"], levels_str))

    # Capture-dan gəlməyənləri də əlavə et
    existing_levels = {t[4] for t in templates}
    for lv in sorted(target_levels):
        if lv not in existing_levels:
            base_parsed = urllib.parse.urlparse(
                "https://esim.bakcell.com/api/number-discovery/stock/msisdn/level/organization"
            )
            qs = {
                "size": [str(PAGE_SIZE)],
                "number": ["*******"],
                "levels": [lv],
                "organization": ["1"],
                "msisdnType": ["E_SIM"],
            }
            templates.append((base_parsed, qs, "page", {}, lv))
            print(f"  + Əlavə şablon yaradıldı: levels={lv}", flush=True)

    print(f"\n[API] {len(templates)} uyğun şablon yoxlanılır...", flush=True)

    for parsed, base_qs, page_param, headers, levels_str in templates:
        qs = {k: list(v) for k, v in base_qs.items()}
        print(f"\n→ Şablon: levels={levels_str}", flush=True)

        found = found_by_mode[level_mode(levels_str)]
        page_num = 0
        seen_page_items = set()
        empty_streak = 0

        while True:
            if MAX_PAGES_PER_TEMPLATE > 0 and page_num >= MAX_PAGES_PER_TEMPLATE:
                print(f"   page={page_num}: MAX_PAGES limitinə çatıldı.", flush=True)
                break

            qs[page_param] = [str(page_num)]
            target_url = urllib.parse.urlunparse(
                parsed._replace(query=urllib.parse.urlencode(qs, doseq=True))
            )

            try:
                resp = page.context.request.get(target_url, headers=headers or None, timeout=35000)
                if not resp.ok:
                    print(f"   page={page_num}: HTTP {resp.status}", flush=True)
                    break
                data = resp.json()
            except Exception as e:
                print(f"   page={page_num}: xəta → {e}", flush=True)
                break

            items, pagination = extract_list_and_pagination(data)

            if page_num == 0:
                total_hint = pagination.get("total")
                if MAX_TOTAL_ITEMS > 0 and total_hint and total_hint > MAX_TOTAL_ITEMS:
                    print(f"   page=0: total={total_hint} > {MAX_TOTAL_ITEMS} → atılır.", flush=True)
                    break
                print(f"   total≈{total_hint or '?'} | total_page={pagination.get('total_page', '?')}", flush=True)

            if not items:
                empty_streak += 1
                if empty_streak >= 2:
                    print(f"   page={page_num}: boş — bitdi.", flush=True)
                    break
                page_num += 1
                continue

            empty_streak = 0

            current_ids = tuple(
                f"{x.get('prefix','')}-{x.get('msisdn','')}"
                for x in items if isinstance(x, dict)
            )
            if page_num >= 2 and current_ids and all(n in seen_page_items for n in current_ids if n != "-"):
                print(f"   page={page_num}: təkrar səhifə — bitdi.", flush=True)
                break

            for n in current_ids:
                if n != "-":
                    seen_page_items.add(n)

            before = len(found)
            parse_items(data, found)
            added = len(found) - before

            if page_num % 5 == 0 or added > 0 or page_num < 3:
                print(
                    f"   page={page_num}/{pagination.get('total_page', '?')}: "
                    f"items={len(items)}, yeni={added}, cəmi={len(found)}",
                    flush=True,
                )

            if pagination.get("has_next") is False:
                print(f"   page={page_num}: has_next=False — bitdi.", flush=True)
                break

            page_num += 1


def github_request(method: str, url: str, token: str, payload: Optional[dict] = None) -> Optional[dict]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "bakcell-number-scraper",
    }
    data_bytes = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data_bytes = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        if e.code == 404 and method == "GET":
            return None
        err_body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub API xətası ({e.code}): {err_body}") from e


def sync_local_and_github(grouped: dict, repo: str, token: str, branch: str, folder: str, local_dir: str):
    """Fully replace one mode folder: numbers no longer on the site are removed."""
    os.makedirs(local_dir, exist_ok=True)
    active_filenames = {price_filename(p) for p, nums in grouped.items() if nums}

    for existing_name in os.listdir(local_dir):
        if existing_name.endswith(".json") and existing_name not in active_filenames:
            try:
                os.remove(os.path.join(local_dir, existing_name))
                print(f"Lokal silindi: {existing_name}", flush=True)
            except OSError:
                pass

    for price in sorted(grouped.keys(), reverse=True):
        nums = sorted(grouped[price])
        if not nums:
            continue
        fname = price_filename(price)
        with open(os.path.join(local_dir, fname), "w", encoding="utf-8") as f:
            json.dump(nums, f, ensure_ascii=False, indent=2)
        print(f"Lokal yazıldı: {fname} → {len(nums)} nömrə", flush=True)

    if not (repo and token):
        return

    clean_folder = folder.strip("/")
    print(f"\nGitHub '{clean_folder}/' yenilənir...", flush=True)

    folder_url = f"https://api.github.com/repos/{repo}/contents/{urllib.parse.quote(clean_folder)}?ref={urllib.parse.quote(branch)}"
    remote_entries = github_request("GET", folder_url, token)

    if isinstance(remote_entries, list):
        for entry in remote_entries:
            r_name = entry.get("name", "")
            r_sha = entry.get("sha")
            if r_name.endswith(".json") and r_name not in active_filenames and r_sha:
                r_path = f"{clean_folder}/{r_name}" if clean_folder else r_name
                del_url = f"https://api.github.com/repos/{repo}/contents/{urllib.parse.quote(r_path)}"
                github_request(
                    "DELETE",
                    del_url,
                    token,
                    payload={"message": f"Remove stale {r_path}", "sha": r_sha, "branch": branch},
                )
                print(f"  ✗ Silindi: {r_path}", flush=True)

    for price in sorted(grouped.keys(), reverse=True):
        nums = sorted(grouped[price])
        if not nums:
            continue
        fname = price_filename(price)
        repo_path = f"{clean_folder}/{fname}" if clean_folder else fname
        api_url = f"https://api.github.com/repos/{repo}/contents/{urllib.parse.quote(repo_path)}"

        existing_meta = github_request("GET", f"{api_url}?ref={urllib.parse.quote(branch)}", token)
        existing_sha = existing_meta.get("sha") if isinstance(existing_meta, dict) else None

        encoded = base64.b64encode(
            json.dumps(nums, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii")

        put_body = {
            "message": f"Sync {repo_path} ({len(nums)} numbers)",
            "content": encoded,
            "branch": branch,
        }
        if existing_sha:
            put_body["sha"] = existing_sha

        github_request("PUT", api_url, token, payload=put_body)
        print(f"  ✓ {repo_path} ({len(nums)} nömrə)", flush=True)


def main():
    categories = get_target_categories(MODE)
    modes = ("premium", "sade") if MODE == "all" else (("sade",) if MODE == "sade" else ("premium",))
    target_levels = get_target_levels(MODE)
    url = f"{BASE_URL}?tab=esim"
    found_by_mode = {m: {} for m in ("premium", "sade") if m in modes}
    captured_requests = []

    print(f"Rejim: {MODE}", flush=True)
    print(f"Kateqoriyalar: {', '.join(categories)}", flush=True)
    print(f"Hədəf levels: {sorted(target_levels)}", flush=True)
    print(f"MAX_TOTAL_ITEMS = {MAX_TOTAL_ITEMS}", flush=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            locale="az-AZ",
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        )
        page = context.new_page()

        def handle_response(response):
            try:
                ct = response.headers.get("content-type", "")
                if "application/json" not in ct:
                    return
                if "msisdn" not in response.url.lower():
                    return
                captured_requests.append({
                    "url": response.url,
                    "headers": dict(response.request.headers),
                })
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(response.url).query)
                lv = ",".join(v.strip() for v in qs.get("levels", []) if v.strip())
                if lv not in target_levels:
                    return
                found = found_by_mode[level_mode(lv)]
                try:
                    parse_items(response.json(), found)
                except Exception:
                    pass
            except Exception:
                pass

        page.on("response", handle_response)
        print("\nSəhifə açılır...", flush=True)
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2000)

        for cat in categories:
            if click_category(page, cat):
                print(f"  ✓ {cat} (unikal: {sum(len(d) for d in found_by_mode.values())})", flush=True)
            else:
                print(f"  ✗ {cat} tapılmadı", flush=True)

        fetch_all_pages_for_templates(page, captured_requests, found_by_mode, target_levels)
        browser.close()

    empty = [m for m, d in found_by_mode.items() if not d]
    if empty:
        raise SystemExit(
            f"XƏTA: '{', '.join(empty)}' üçün 0 nömrə tapıldı (≥ {MIN_PRICE:g} ₼). "
            "Saytdan/API-dən xəta ola bilər — heç nə silinmədi."
        )

    repo = os.getenv("GITHUB_REPO", "")
    token = os.getenv("GITHUB_TOKEN", "")
    branch = os.getenv("GITHUB_BRANCH", "main")

    for mode, found in found_by_mode.items():
        grouped = {}
        for number, price in found.items():
            grouped.setdefault(price, []).append(number)

        print(f"\n{'='*50}", flush=True)
        print(f"[{mode}] unikal nömrə (≥ {MIN_PRICE:g} ₼): {len(found)}", flush=True)
        print(f"{'='*50}", flush=True)
        for price in sorted(grouped.keys(), reverse=True):
            print(f"  {price:>6g} ₼ → {len(grouped[price]):4d} nömrə", flush=True)

        sync_local_and_github(
            grouped=grouped,
            repo=repo,
            token=token,
            branch=branch,
            folder=f"{GITHUB_FOLDER}/{mode}",
            local_dir=os.path.join(LOCAL_DIR, mode),
        )


if __name__ == "__main__":
    main()
