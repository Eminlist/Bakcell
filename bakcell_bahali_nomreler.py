#!/usr/bin/env python3
"""
Bakcell eSIM nömrə skraperi
3 ₼ və yuxarı bütün eSIM nömrələrini ən bahadan ən ucuza doğru axıra kimi yığır
və hər qiymət üçün ayrı JSON faylına (məsələn: nomrəler/1800.json, nomrəler/3.json) yazır.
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

# Ən bahadan ən ucuza
CATEGORIES = ["Platin", "Qızıl", "Titan", "Gümüş", "Bürünc", "Xrom", "Dəmir", "Sadə"]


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


def parse_items(data, found: dict):
    if not isinstance(data, dict):
        return
    items = data.get("data") or data.get("content") or []
    if not isinstance(items, list):
        return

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


def click_category(page, name: str) -> bool:
    try:
        btn = page.locator(f"button:has-text('{name}')").first
        if btn.count() == 0:
            btn = page.get_by_role("button", name=name).first
        if btn.count() == 0:
            return False
        btn.click(timeout=5000)
        page.wait_for_timeout(1000)
        return True
    except Exception:
        return False


def click_show_more_all_the_way(page):
    """Səhifədə 'Daha çox' bitənə qədər dayanmadan basır."""
    clicks = 0
    while True:
        try:
            btn = page.locator("button:has-text('Daha çox'), button:has-text('Show more')").first
            if btn.count() == 0 or not btn.is_visible() or not btn.is_enabled():
                break
            btn.click(timeout=5000)
            page.wait_for_timeout(700)
            clicks += 1
        except Exception:
            break
    return clicks


def fetch_all_api_pages(page, captured_requests: list, found: dict):
    """Tutulmuş API sorğularının bütün səhifələrini sonuna qədər çəkir."""
    seen_templates = set()

    for req_info in captured_requests:
        raw_url = req_info["url"]
        parsed = urllib.parse.urlparse(raw_url)
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

        page_param = None
        for candidate in ["page", "pageNumber", "pageNo", "p"]:
            if candidate in qs:
                page_param = candidate
                break

        qs_no_page = {k: v for k, v in qs.items() if k != page_param}
        template_key = (parsed.netloc, parsed.path, json.dumps(qs_no_page, sort_keys=True))
        if template_key in seen_templates:
            continue
        seen_templates.add(template_key)

        if not page_param:
            continue

        for size_param in ["size", "pageSize", "limit", "perPage"]:
            if size_param in qs:
                qs[size_param] = ["100"]

        current_page = int(qs[page_param][0]) if qs[page_param] and qs[page_param][0].isdigit() else 0
        empty_streak = 0
        print(f"  [API] {parsed.path} səhifələri çəkilir (başlanğıc: {current_page})...", flush=True)

        while True:
            qs[page_param] = [str(current_page)]
            new_query = urllib.parse.urlencode(qs, doseq=True)
            target_url = urllib.parse.urlunparse(parsed._replace(query=new_query))

            try:
                resp = page.context.request.get(target_url, headers=req_info["headers"], timeout=25000)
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
            parse_items(data, found)

            if current_page % 10 == 0:
                print(f"    səhifə {current_page} | +{len(found) - before} yeni | cəmi: {len(found)}", flush=True)

            total_pages = data.get("totalPages") or data.get("lastPage")
            if isinstance(total_pages, int) and current_page + 1 >= total_pages:
                break

            current_page += 1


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


def push_to_github(grouped: dict, repo: str, token: str, branch: str, folder: str):
    clean_folder = folder.strip("/")
    sorted_prices = sorted(grouped.keys(), reverse=True)

    for price in sorted_prices:
        fname = price_filename(price)
        repo_path = f"{clean_folder}/{fname}" if clean_folder else fname
        api_url = f"https://api.github.com/repos/{repo}/contents/{urllib.parse.quote(repo_path)}"

        existing_meta = github_request("GET", f"{api_url}?ref={urllib.parse.quote(branch)}", token)
        existing_sha = existing_meta.get("sha") if isinstance(existing_meta, dict) else None

        numbers_list = grouped[price]
        encoded = base64.b64encode(
            json.dumps(numbers_list, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii")

        payload = {
            "message": f"Update {repo_path} ({len(numbers_list)} numbers)",
            "content": encoded,
            "branch": branch,
        }
        if existing_sha:
            payload["sha"] = existing_sha

        github_request("PUT", api_url, token, payload=payload)
        print(f"  ✓ {repo_path} ({len(numbers_list)} nömrə)", flush=True)


def main():
    url = f"{BASE_URL}?tab=esim"
    found = {}
    captured_requests = []

    print(f"eSIM bölməsi yığılır: {url}", flush=True)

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

        fetch_all_api_pages(page, captured_requests, found)
        browser.close()

    # Qiymətə görə qruplaşdır (ən bahadan ən ucuza)
    grouped = {}
    for number, price in found.items():
        grouped.setdefault(price, []).append(number)

    os.makedirs(LOCAL_DIR, exist_ok=True)
    for price in sorted(grouped.keys(), reverse=True):
        numbers_sorted = sorted(grouped[price])
        fname = price_filename(price)
        with open(os.path.join(LOCAL_DIR, fname), "w", encoding="utf-8") as f:
            json.dump(numbers_sorted, f, ensure_ascii=False, indent=2)
        print(f"Lokal yazıldı: {fname} -> {len(numbers_sorted)} nömrə", flush=True)

    repo = os.getenv("GITHUB_REPO", "")
    token = os.getenv("GITHUB_TOKEN", "")
    branch = os.getenv("GITHUB_BRANCH", "main")

    if repo and token and grouped:
        print(f"\nGitHub '{GITHUB_FOLDER}/' qovluğuna yazılır...", flush=True)
        push_to_github(grouped, repo, token, branch, GITHUB_FOLDER)


if __name__ == "__main__":
    main()
