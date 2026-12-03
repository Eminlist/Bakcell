#!/usr/bin/env python3
"""
Bakcell eSIM Tam Baza Sinxronizatoru (Yalnız 055 və 099 prefiksləri)
- Saytdakı aktual eSIM nömrələrini (≥ MIN_PRICE) 055 və 099 üzrə tam yığır.
- Hər qiymət üçün nomrəler/<qiymət>.json faylını yeniləyir.
- Saytda artıq olmayan nömrələri silir; boş qalan qiymət fayllarını ləğv edir.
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
LOCAL_DIR = os.getenv("LOCAL_DIR", "nomrəler")
GITHUB_FOLDER = os.getenv("GITHUB_FOLDER", "nomrəler")
BASE_URL = "https://bakcell.com/number-sale"

CATEGORIES = ["Platin", "Qızıl", "Titan", "Gümüş", "Bürünc", "Xrom", "Dəmir", "Sadə"]
PREFIXES = ["", "055", "099"]


def format_number(prefix: str, msisdn: str) -> str:
    full = f"{prefix}{msisdn}".replace(" ", "")
    digits = re.sub(r"\D", "", full)
    if len(digits) == 9:
        return f"0{digits[0:2]} {digits[2:5]} {digits[5:7]} {digits[7:9]}"
    if len(digits) == 10:
        return f"0{digits[0:2]} {digits[2:5]} {digits[5:7]} {digits[7:10]}"
    return f"0{digits[:2]} {digits[2:]}"


def price_filename(price: float) -> str:
    if price == int(price):
        return f"{int(price)}.json"
    return f"{price:g}.json"


def extract_list_and_meta(data) -> tuple[list, dict]:
    if not isinstance(data, dict):
        return [], {}
    items = data.get("data")
    if isinstance(items, dict):
        items = items.get("content") or items.get("items") or items.get("data") or []
    if not isinstance(items, list):
        items = data.get("content") or data.get("items") or []
    if not isinstance(items, list):
        items = []

    meta = data.get("metadata")
    if not isinstance(meta, dict):
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    return items, meta


def parse_items(data, found: dict) -> int:
    items, _ = extract_list_and_meta(data)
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

        formatted = format_number(prefix, msisdn)
        if formatted not in found or price > found[formatted]:
            found[formatted] = price
            added += 1
    return added


def click_category(page, name: str) -> bool:
    try:
        btn = page.locator(f"button:has-text('{name}')").first
        if btn.count() == 0:
            btn = page.get_by_role("button", name=name).first
        if btn.count() == 0:
            return False
        btn.click(timeout=5000)
        page.wait_for_timeout(1200)
        return True
    except Exception:
        return False


def click_show_more_all_the_way(page) -> int:
    clicks = 0
    while True:
        try:
            btn = page.locator("button:has-text('Daha çox'), button:has-text('Show more')").first
            if btn.count() == 0 or not btn.is_visible() or not btn.is_enabled():
                break
            btn.click(timeout=5000)
            page.wait_for_timeout(800)
            clicks += 1
        except Exception:
            break
    return clicks


def fetch_exhaustive_api(page, captured_requests: list, found: dict):
    """
    Tutulmuş stock/msisdn sorğuları üzərindən 055 və 099 prefiksləri üzrə
    bütün səhifələri boş/təkrar cavab gələnə qədər tam çəkir.
    """
    stock_templates = {}

    for req_info in captured_requests:
        raw_url = req_info["url"]
        if "/stock/msisdn" not in raw_url:
            continue
        parsed = urllib.parse.urlparse(raw_url)
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        levels_val = tuple(qs.get("levels", [""]))
        org_val = tuple(qs.get("organization", [""]))
        tab_val = tuple(qs.get("msisdnType", [""]))
        key = (parsed.netloc, parsed.path, levels_val, org_val, tab_val)
        if key not in stock_templates:
            stock_templates[key] = (parsed, qs, req_info["headers"])

    print(f"\n[API Tam Tarama] {len(stock_templates)} səviyyə/filtr şablonu tapıldı.", flush=True)

    for idx, (parsed, base_qs, headers) in enumerate(stock_templates.values(), start=1):
        levels_str = ",".join(base_qs.get("levels", ["ALL"]))
        print(f"  [{idx}/{len(stock_templates)}] levels={levels_str} yoxlanılır...", flush=True)

        for pfx in PREFIXES:
            qs = {k: list(v) for k, v in base_qs.items()}
            qs["number"] = [f"{pfx}******" if pfx else ""]
            qs["size"] = ["50"]

            page_num = 0
            seen_page_signatures = set()
            stagnant_pages = 0

            while True:
                qs["page"] = [str(page_num)]
                new_query = urllib.parse.urlencode(qs, doseq=True)
                target_url = urllib.parse.urlunparse(parsed._replace(query=new_query))

                try:
                    resp = page.context.request.get(target_url, headers=headers, timeout=25000)
                    if not resp.ok:
                        break
                    data = resp.json()
                except Exception:
                    break

                items, meta = extract_list_and_meta(data)
                if not items:
                    break

                sig = tuple(
                    f"{x.get('prefix','')}-{x.get('msisdn','')}-{x.get('price','')}"
                    for x in items[:5] if isinstance(x, dict)
                )
                if sig in seen_page_signatures:
                    break
                seen_page_signatures.add(sig)

                before = len(found)
                parse_items(data, found)
                if len(found) == before:
                    stagnant_pages += 1
                else:
                    stagnant_pages = 0

                if stagnant_pages >= 5:
                    break

                total_pages = meta.get("totalPages") or meta.get("lastPage")
                if isinstance(total_pages, int) and page_num + 1 >= total_pages:
                    break

                page_num += 1

            if page_num > 0:
                print(
                    f"    pfx='{pfx or 'ALL'}': {page_num + 1} səhifə | cəmi unikal: {len(found)}",
                    flush=True,
                )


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
        with urllib.request.urlopen(req, timeout=25) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        if e.code == 404 and method == "GET":
            return None
        err_body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub API xətası ({e.code}): {err_body}") from e


def sync_local_and_github(grouped: dict, repo: str, token: str, branch: str, folder: str):
    os.makedirs(LOCAL_DIR, exist_ok=True)
    active_filenames = {price_filename(p) for p, nums in grouped.items() if nums}

    for existing_name in os.listdir(LOCAL_DIR):
        if existing_name.endswith(".json") and existing_name not in active_filenames:
            try:
                os.remove(os.path.join(LOCAL_DIR, existing_name))
                print(f"Lokal silindi (boş/köhnə): {existing_name}", flush=True)
            except OSError:
                pass

    for price in sorted(grouped.keys(), reverse=True):
        nums = sorted(grouped[price])
        if not nums:
            continue
        fname = price_filename(price)
        with open(os.path.join(LOCAL_DIR, fname), "w", encoding="utf-8") as f:
            json.dump(nums, f, ensure_ascii=False, indent=2)
        print(f"Lokal yazıldı: {fname} -> {len(nums)} nömrə", flush=True)

    if not (repo and token):
        return

    clean_folder = folder.strip("/")
    print(f"\nGitHub '{clean_folder}/' bazası sinxronlaşdırılır...", flush=True)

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
            "message": f"Sync {repo_path} ({len(nums)} active numbers)",
            "content": encoded,
            "branch": branch,
        }
        if existing_sha:
            put_body["sha"] = existing_sha

        github_request("PUT", api_url, token, payload=put_body)
        print(f"  ✓ {repo_path} ({len(nums)} nömrə)", flush=True)


def main():
    url = f"{BASE_URL}?tab=esim"
    found = {}
    captured_requests = []

    print(f"eSIM bazası yığılır: {url}", flush=True)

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
                url_lower = response.url.lower()
                if "msisdn" not in url_lower and "number" not in url_lower:
                    return
                captured_requests.append({
                    "url": response.url,
                    "headers": response.request.headers,
                })
                parse_items(response.json(), found)
            except Exception:
                pass

        page.on("response", handle_response)
        print("Səhifə açılır...", flush=True)
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2000)

        for cat in CATEGORIES:
            if click_category(page, cat):
                clicks = click_show_more_all_the_way(page)
                print(f"  {cat}: +{clicks} klik (toplam: {len(found)})", flush=True)

        fetch_exhaustive_api(page, captured_requests, found)
        browser.close()

    grouped = {}
    for number, price in found.items():
        grouped.setdefault(price, []).append(number)

    print(f"\nCəmi aktiv unikal nömrə (≥ {MIN_PRICE:g} ₼): {len(found)}", flush=True)
    sync_local_and_github(
        grouped=grouped,
        repo=os.getenv("GITHUB_REPO", ""),
        token=os.getenv("GITHUB_TOKEN", ""),
        branch=os.getenv("GITHUB_BRANCH", "main"),
        folder=GITHUB_FOLDER,
    )


if __name__ == "__main__":
    main()
