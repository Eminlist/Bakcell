#!/usr/bin/env python3
"""
Bakcell eSIM / SIM Tam Nömrə Skraperi (100% Əksiksiz + Satılanların Təyini)
- Saytın API sorğusunu tutaraq BÜTÜN səhifələri (axıra qədər) çəkir.
- Hər qiymət üçün <qiymət>m.json faylını cari aktiv nömrələrlə yeniləyir.
- Əvvəlki yoxlamada olub indi saytda tapılmayan (satılan) nömrələri `satilanlar.json` faylına yazır.
"""

import argparse
import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional
from playwright.sync_api import sync_playwright

DEFAULT_MIN_PRICE = float(os.getenv("MIN_PRICE", "3"))
DEFAULT_LOCAL_DIR = os.getenv("LOCAL_DIR", "nomrəler")
DEFAULT_GITHUB_FOLDER = os.getenv("GITHUB_FOLDER", "nomrəler")
BASE_URL = "https://bakcell.com/number-sale"

CATEGORIES = ["Platin", "Qızıl", "Titan", "Gümüş", "Bürünc", "Xrom", "Dəmir", "Sadə"]


def format_number(prefix: str, msisdn: str) -> str:
    full = f"{prefix}{msisdn}".replace(" ", "")
    digits = re.sub(r"\D", "", full)
    if len(digits) == 9:
        return f"0{digits[0:2]} {digits[2:5]} {digits[5:7]} {digits[7:9]}"
    if len(digits) == 10:
        return f"0{digits[0:2]} {digits[2:5]} {digits[5:7]} {digits[7:10]}"
    return f"0{digits[:2]} {digits[2:]}"


def price_label(price: float) -> str:
    if price == int(price):
        return str(int(price))
    return f"{price:g}"


def parse_items(data, found: dict, min_price: float, max_price: Optional[float]) -> int:
    """API cavabından nömrələri oxuyur və neçə yeni/mövcud item tapıldığını qaytarır."""
    if not isinstance(data, dict):
        return 0
    items = data.get("data") or data.get("content") or []
    if not isinstance(items, list):
        return 0

    count = 0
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

        prefix = str(item.get("prefix", "")).strip()
        msisdn = str(item.get("msisdn", "")).strip()
        if not prefix or not msisdn:
            continue

        if not prefix.startswith("0"):
            prefix = "0" + prefix

        formatted = format_number(prefix, msisdn)
        level = str(item.get("levelName") or item.get("level") or "").strip()

        if price < min_price:
            continue
        if max_price is not None and price > max_price:
            continue

        count += 1
        if formatted not in found or price > found[formatted]["price"]:
            found[formatted] = {
                "number": formatted,
                "price": int(price) if price == int(price) else price,
                "level": level,
                "prefix": prefix,
                "msisdn": msisdn,
            }
    return count


def fetch_all_pages_via_api(page, captured_requests: list, found: dict, min_price: float, max_price: Optional[float]):
    """Tutulmuş API endpointləri ilə bütün səhifələri (axıra qədər) çəkir."""
    seen_templates = set()

    for req_info in captured_requests:
        raw_url = req_info["url"]
        parsed = urllib.parse.urlparse(raw_url)
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

        # Səhifə parametrini müəyyən et (page, pageNumber, offset və s.)
        page_param = None
        for candidate in ["page", "pageNumber", "pageNo", "p"]:
            if candidate in qs:
                page_param = candidate
                break

        # Eyni sorğu şablonunu təkrar işlətmə
        qs_no_page = {k: v for k, v in qs.items() if k != page_param}
        template_key = (parsed.netloc, parsed.path, json.dumps(qs_no_page, sort_keys=True))
        if template_key in seen_templates:
            continue
        seen_templates.add(template_key)

        if not page_param:
            continue

        # Səhifə ölçüsünü maksimuma (məsələn 100) qaldırmağa çalış
        for size_param in ["size", "pageSize", "limit", "perPage"]:
            if size_param in qs:
                qs[size_param] = ["100"]

        start_page = int(qs[page_param][0]) if qs[page_param] and qs[page_param][0].isdigit() else 0
        print(f"\n  [API Tam Yükləmə] {parsed.path} (param: {page_param}, start: {start_page})")

        current_page = start_page
        empty_streak = 0

        while True:
            qs[page_param] = [str(current_page)]
            new_query = urllib.parse.urlencode(qs, doseq=True)
            target_url = urllib.parse.urlunparse(parsed._replace(query=new_query))

            try:
                resp = page.context.request.get(target_url, headers=req_info["headers"], timeout=20000)
                if not resp.ok:
                    break
                data = resp.json()
            except Exception:
                break

            items = (data.get("data") or data.get("content") or []) if isinstance(data, dict) else []
            if not items:
                empty_streak += 1
                if empty_streak >= 2:
                    break
                current_page += 1
                continue

            empty_streak = 0
            before = len(found)
            parse_items(data, found, min_price, max_price)
            added = len(found) - before

            if current_page % 10 == 0 or added > 0:
                print(f"    Səhifə {current_page}: +{added} yeni (Cəmi unikal: {len(found)})")

            # Əgər API totalPages qaytarıbsa və sona çatmışıqsa dayan
            total_pages = data.get("totalPages") or data.get("lastPage")
            if isinstance(total_pages, int) and current_page + 1 >= total_pages:
                break

            current_page += 1
            page.wait_for_timeout(150)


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


def click_show_more_until_end(page, max_clicks: int = 500) -> int:
    """'Daha çox' düyməsi yox olana qədər basır."""
    clicks = 0
    for _ in range(max_clicks):
        try:
            btn = page.locator("button:has-text('Daha çox'), button:has-text('Show more')").first
            if btn.count() == 0 or not btn.is_visible() or not btn.is_enabled():
                break
            btn.click(timeout=4000)
            page.wait_for_timeout(900)
            clicks += 1
        except Exception:
            break
    return clicks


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


def sync_with_github(
    grouped_by_price: dict,
    tab: str,
    repo: str,
    token: str,
    branch: str,
    github_folder: str,
):
    """
    1. GitHub-dakı mövcud <qiymət>m.json fayllarını oxuyur və əvvəl olub indi olmayanları
       'satilanlar.json' siyahısına əlavə edir.
    2. Hər <qiymət>m.json faylını YALNIZ hazırda saytda olan aktiv nömrələrlə yeniləyir.
    """
    clean_folder = github_folder.strip("/")
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    sold_records = []

    print("\nGitHub sinxronizasiyası başlayır...")

    # Mövcud qovluqdakı faylları yoxla
    folder_api = f"https://api.github.com/repos/{repo}/contents/{urllib.parse.quote(clean_folder)}?ref={urllib.parse.quote(branch)}"
    existing_files = github_request("GET", folder_api, token)
    existing_price_files = {}
    if isinstance(existing_files, list):
        for f in existing_files:
            name = f.get("name", "")
            if name.endswith("m.json") and name != "satilanlar.json":
                existing_price_files[name] = f

    all_filenames = set(existing_price_files.keys()) | {f"{p}m.json" for p in grouped_by_price.keys()}

    for filename in sorted(all_filenames):
        p_str = filename[:-6]  # "1800m.json" -> "1800"
        repo_path = f"{clean_folder}/{filename}"
        api_url = f"https://api.github.com/repos/{repo}/contents/{urllib.parse.quote(repo_path)}"

        existing_meta = github_request("GET", f"{api_url}?ref={urllib.parse.quote(branch)}", token)
        existing_sha = existing_meta.get("sha") if isinstance(existing_meta, dict) else None

        current_nums = grouped_by_price.get(p_str, [])
        current_set = {item["number"] for item in current_nums}

        # Əvvəlki faylda olub indi olmayan nömrələri tap (SATILANLAR)
        if existing_meta and "content" in existing_meta:
            try:
                old_raw = base64.b64decode(existing_meta["content"]).decode("utf-8")
                old_json = json.loads(old_raw)
                old_list = old_json.get("numbers", []) if isinstance(old_json, dict) else []
                for old_item in old_list:
                    num = old_item.get("number")
                    if num and num not in current_set:
                        sold_records.append({
                            "number": num,
                            "price": old_item.get("price"),
                            "level": old_item.get("level", ""),
                            "tab": old_json.get("tab", tab),
                            "sold_detected_at": now_str,
                        })
            except Exception:
                pass

        # Faylı cari aktiv nömrələrlə yenilə
        price_val = int(float(p_str)) if float(p_str) == int(float(p_str)) else float(p_str)
        file_payload_json = {
            "price_azn": price_val,
            "currency": "AZN",
            "tab": tab,
            "updated_at": now_str,
            "count": len(current_nums),
            "numbers": sorted(current_nums, key=lambda x: x["number"]),
        }

        encoded = base64.b64encode(
            json.dumps(file_payload_json, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii")

        put_body = {
            "message": f"Update {repo_path} ({len(current_nums)} active numbers)",
            "content": encoded,
            "branch": branch,
        }
        if existing_sha:
            put_body["sha"] = existing_sha

        github_request("PUT", api_url, token, payload=put_body)
        print(f"  ✓ {repo_path}: {len(current_nums)} aktiv nömrə")

    # Satılan nömrələr varsa satilanlar.json faylını yenilə
    if sold_records:
        sold_path = f"{clean_folder}/satilanlar.json"
        sold_api = f"https://api.github.com/repos/{repo}/contents/{urllib.parse.quote(sold_path)}"
        sold_meta = github_request("GET", f"{sold_api}?ref={urllib.parse.quote(branch)}", token)
        sold_sha = sold_meta.get("sha") if isinstance(sold_meta, dict) else None

        prev_sold = []
        if sold_meta and "content" in sold_meta:
            try:
                raw = base64.b64decode(sold_meta["content"]).decode("utf-8")
                parsed_sold = json.loads(raw)
                if isinstance(parsed_sold, dict) and isinstance(parsed_sold.get("sold_numbers"), list):
                    prev_sold = parsed_sold["sold_numbers"]
            except Exception:
                pass

        combined_sold = sold_records + prev_sold
        sold_doc = {
            "updated_at": now_str,
            "total_sold": len(combined_sold),
            "newly_sold_count": len(sold_records),
            "sold_numbers": combined_sold,
        }
        encoded_sold = base64.b64encode(
            json.dumps(sold_doc, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii")

        put_sold = {
            "message": f"Record {len(sold_records)} sold numbers in {sold_path}",
            "content": encoded_sold,
            "branch": branch,
        }
        if sold_sha:
            put_sold["sha"] = sold_sha

        github_request("PUT", sold_api, token, payload=put_sold)
        print(f"  🔥 {sold_path}: +{len(sold_records)} yeni satılan nömrə qeyd edildi!")


def main():
    parser = argparse.ArgumentParser(description="Bakcell tam nömrə skraperi")
    parser.add_argument("--tab", choices=["esim", "sim", "both"], default="both",
                        help="esim, sim və ya both (default: both)")
    parser.add_argument("--min-price", type=float, default=DEFAULT_MIN_PRICE)
    parser.add_argument("--max-price", type=float, default=None)
    parser.add_argument("--max-show-more", type=int, default=500)
    parser.add_argument("--local-dir", type=str, default=DEFAULT_LOCAL_DIR)
    parser.add_argument("--github-repo", type=str, default=os.getenv("GITHUB_REPO", ""))
    parser.add_argument("--github-token", type=str, default=os.getenv("GITHUB_TOKEN", ""))
    parser.add_argument("--github-branch", type=str, default=os.getenv("GITHUB_BRANCH", "main"))
    parser.add_argument("--github-folder", type=str, default=DEFAULT_GITHUB_FOLDER)
    args = parser.parse_args()

    tabs_to_run = ["esim", "sim"] if args.tab == "both" else [args.tab]
    found = {}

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

        for tab in tabs_to_run:
            captured_requests = []
            url = f"{BASE_URL}?tab={tab}"
            print(f"\n=== Bölmə: {tab.upper()} ({url}) ===")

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
                    data = response.json()
                    parse_items(data, found, args.min_price, args.max_price)
                except Exception:
                    pass

            page.on("response", handle_response)
            page.goto(url, wait_until="networkidle", timeout=60000)
            page.wait_for_timeout(2500)

            for cat in CATEGORIES:
                print(f"  → {cat} kateqoriyası...", end=" ", flush=True)
                if click_category(page, cat):
                    more = click_show_more_until_end(page, max_clicks=args.max_show_more)
                    print(f"yükləndi (+{more} klik, cəmi: {len(found)})")
                else:
                    print("tapılmadı")
                page.wait_for_timeout(500)

            # Tutulmuş API sorğuları ilə qalan bütün səhifələri də tam çək
            fetch_all_pages_via_api(page, captured_requests, found, args.min_price, args.max_price)
            page.remove_listener("response", handle_response)

        browser.close()

    # Qiymətə görə qruplaşdır
    grouped_by_price = {}
    for item in found.values():
        p_str = price_label(float(item["price"]))
        grouped_by_price.setdefault(p_str, []).append(item)

    # Lokal qovluğa yaz
    os.makedirs(args.local_dir, exist_ok=True)
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    for p_str, items in grouped_by_price.items():
        price_val = int(float(p_str)) if float(p_str) == int(float(p_str)) else float(p_str)
        doc = {
            "price_azn": price_val,
            "currency": "AZN",
            "tab": args.tab,
            "updated_at": now_str,
            "count": len(items),
            "numbers": sorted(items, key=lambda x: x["number"]),
        }
        with open(os.path.join(args.local_dir, f"{p_str}m.json"), "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)

    print("-" * 55)
    print(f"Cəmi tapılan unikal nömrə: {len(found)}")
    for p_str in sorted(grouped_by_price.keys(), key=lambda x: float(x), reverse=True):
        print(f"  • {p_str}m.json -> {len(grouped_by_price[p_str])} nömrə")

    if args.github_repo and args.github_token:
        sync_with_github(
            grouped_by_price=grouped_by_price,
            tab=args.tab,
            repo=args.github_repo,
            token=args.github_token,
            branch=args.github_branch,
            github_folder=args.github_folder,
        )


if __name__ == "__main__":
    main()
