#!/usr/bin/env python3
"""
Bakcell eSIM Nömrə Skraperi (Dəqiq Kateqoriya Tutulması)
- MODE=premium : Platin, Qızıl, Titan, Gümüş, Bürünc, Xrom, Dəmir
- MODE=sade    : Yalnız Sadə
- Hər kateqoriyanın öz API sorğusunu tutub yalnız onu axıra qədər çəkir (qarışıq ALL sorğusu yoxdur).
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
MODE = os.getenv("MODE", "premium").strip().lower()
BASE_URL = "https://bakcell.com/number-sale"

PREMIUM_CATEGORIES = ["Platin", "Qızıl", "Titan", "Gümüş", "Bürünc", "Xrom", "Dəmir"]
SADE_CATEGORIES = ["Sadə"]


def get_target_categories(mode: str) -> list[str]:
    if mode == "sade":
        return SADE_CATEGORIES
    if mode == "all":
        return PREMIUM_CATEGORIES + SADE_CATEGORIES
    return PREMIUM_CATEGORIES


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


def click_and_capture_category(page, name: str, found: dict) -> Optional[dict]:
    """Kateqoriya düyməsinə basır və həmin kateqoriyanın öz /stock/msisdn sorğusunu tutur."""
    try:
        btn = page.locator(f"button:has-text('{name}'), [role='tab']:has-text('{name}')").first
        if btn.count() == 0:
            btn = page.get_by_role("button", name=name).first
        if btn.count() == 0:
            return None

        btn.scroll_into_view_if_needed(timeout=4000)

        with page.expect_response(
            lambda r: "/stock/msisdn" in r.url and "levels=" in r.url,
            timeout=10000,
        ) as resp_info:
            btn.click(timeout=5000)

        resp = resp_info.value
        try:
            parse_items(resp.json(), found)
        except Exception:
            pass

        return {
            "category": name,
            "url": resp.url,
            "headers": resp.request.headers,
        }
    except Exception:
        return None


def fetch_category_all_pages(page, req_info: dict, found: dict):
    """Yalnız həmin kateqoriyanın `levels` sorğusunu 0-dan sonuna qədər çəkir."""
    cat_name = req_info["category"]
    parsed = urllib.parse.urlparse(req_info["url"])
    qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

    page_param = "page"
    for candidate in ["page", "pageNumber", "pageNo", "p", "pageIndex"]:
        if candidate in qs:
            page_param = candidate
            break

    levels_str = ",".join(qs.get("levels", ["?"]))
    print(f"\n→ [{cat_name}] (levels={levels_str}) bütün səhifələr çəkilir...", flush=True)

    page_num = 0
    seen_page_items = set()
    empty_streak = 0
    no_new_streak = 0

    while True:
        qs[page_param] = [str(page_num)]
        target_url = urllib.parse.urlunparse(
            parsed._replace(query=urllib.parse.urlencode(qs, doseq=True))
        )

        try:
            resp = page.context.request.get(target_url, headers=req_info["headers"], timeout=25000)
            if not resp.ok:
                print(f"   [{cat_name}] page={page_num}: HTTP {resp.status}", flush=True)
                break
            data = resp.json()
        except Exception as e:
            print(f"   [{cat_name}] page={page_num}: xəta {e}", flush=True)
            break

        items, pagination = extract_list_and_pagination(data)
        if not items:
            empty_streak += 1
            if empty_streak >= 2:
                print(f"   [{cat_name}] page={page_num}: boş səhifə — bitdi.", flush=True)
                break
            page_num += 1
            continue

        empty_streak = 0
        current_page_nums = tuple(
            f"{x.get('prefix','')}-{x.get('msisdn','')}"
            for x in items if isinstance(x, dict)
        )
        if page_num >= 2 and all(n in seen_page_items for n in current_page_nums if n != "-"):
            print(f"   [{cat_name}] page={page_num}: təkrar səhifə — bitdi.", flush=True)
            break

        for n in current_page_nums:
            if n != "-":
                seen_page_items.add(n)

        before = len(found)
        parse_items(data, found)
        added = len(found) - before

        if added == 0 and page_num >= 2:
            no_new_streak += 1
        else:
            no_new_streak = 0

        if page_num % 20 == 0 or added > 0:
            total_p = pagination.get("total_page", "?")
            print(
                f"   [{cat_name}] page={page_num}/{total_p}: gələn={len(items)}, yeni={added}, cəmi={len(found)}",
                flush=True,
            )

        if no_new_streak >= 8:
            print(f"   [{cat_name}] page={page_num}: yeni nömrə bitdi.", flush=True)
            break

        if pagination.get("has_next") is False:
            print(f"   [{cat_name}] page={page_num}: has_next=False — bitdi.", flush=True)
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
                print(f"Lokal silindi: {existing_name}", flush=True)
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
    print(f"\nGitHub '{clean_folder}/' bazası yenilənir...", flush=True)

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
    url = f"{BASE_URL}?tab=esim"
    found = {}
    captured_categories = []

    print(f"Rejim: {MODE} | Kateqoriyalar: {', '.join(categories)}", flush=True)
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

        print("Səhifə açılır...", flush=True)
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2000)

        # İlk açılışda Platin artıq seçili ola bilər: əvvəl başqa bir kateqoriyaya (məs. Qızıl)
        # toxunub sonra Platin-ə basırıq ki, Platin-in də `levels=...` sorğusu 100% tutulsun.
        if "Platin" in categories:
            try:
                qizil_btn = page.locator("button:has-text('Qızıl'), [role='tab']:has-text('Qızıl')").first
                if qizil_btn.count() > 0:
                    qizil_btn.click(timeout=4000)
                    page.wait_for_timeout(800)
            except Exception:
                pass

        for cat in categories:
            info = click_and_capture_category(page, cat, found)
            if info:
                captured_categories.append(info)
                print(f"  ✓ Kateqoriya tutuldu: {cat} (ilk səhifə ilə cəmi: {len(found)})", flush=True)
            else:
                print(f"  ! Kateqoriya sorğusu tutulmadı: {cat}", flush=True)

        for req_info in captured_categories:
            fetch_category_all_pages(page, req_info, found)

        browser.close()

    grouped = {}
    for number, price in found.items():
        grouped.setdefault(price, []).append(number)

    print(f"\nCəmi unikal nömrə (≥ {MIN_PRICE:g} ₼): {len(found)}", flush=True)
    sync_local_and_github(
        grouped=grouped,
        repo=os.getenv("GITHUB_REPO", ""),
        token=os.getenv("GITHUB_TOKEN", ""),
        branch=os.getenv("GITHUB_BRANCH", "main"),
        folder=GITHUB_FOLDER,
    )


if __name__ == "__main__":
    main()
