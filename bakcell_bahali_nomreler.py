#!/usr/bin/env python3
"""
Bakcell eSIM / SIM nömrə skraperi
3 ₼ və yuxarı nömrələri tapır, qiymətə uyğun JSON fayllarına (məsələn: nomrəler/3m.json, nomrəler/1800m.json)
yazır və GitHub repozitoriyasında `nomrəler` qovluğu altında həmin JSON fayllarını yaradır/yeniləyir.

İstifadə:
  export GITHUB_TOKEN="ghp_..."
  export GITHUB_REPO="username/repo"
  python bakcell_bahali_nomreler.py
"""

import argparse
import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Optional
from playwright.sync_api import sync_playwright

DEFAULT_MIN_PRICE = float(os.getenv("MIN_PRICE", "3"))
DEFAULT_LOCAL_DIR = os.getenv("LOCAL_DIR", "nomrəler")
DEFAULT_GITHUB_FOLDER = os.getenv("GITHUB_FOLDER", "nomrəler")
BASE_URL = "https://bakcell.com/number-sale"

# Kateqoriyalar (bahalıdan ucuza doğru)
CATEGORIES = ["Platin", "Qızıl", "Titan", "Gümüş", "Bürünc", "Xrom", "Dəmir", "Sadə"]


def format_number(prefix: str, msisdn: str) -> str:
    """055 + 3352450 → 055 335 24 50"""
    full = f"{prefix}{msisdn}".replace(" ", "")
    digits = re.sub(r"\D", "", full)
    if len(digits) == 9:
        return f"0{digits[0:2]} {digits[2:5]} {digits[5:7]} {digits[7:9]}"
    if len(digits) == 10:
        return f"0{digits[0:2]} {digits[2:5]} {digits[5:7]} {digits[7:10]}"
    return f"0{digits[:2]} {digits[2:]}"


def price_label(price: float) -> str:
    """1800.0 -> '1800', 3.5 -> '3.5'"""
    if price == int(price):
        return str(int(price))
    return f"{price:g}"


def save_number_to_price_file(
    output_dir: str,
    tab: str,
    number: str,
    price: float,
    level: str,
    raw_item: dict,
    seen_per_price: dict,
):
    """Nömrəni qiymətə uyğun <qiymət>m.json faylına əlavə edir."""
    os.makedirs(output_dir, exist_ok=True)
    p_str = price_label(price)
    file_path = os.path.join(output_dir, f"{p_str}m.json")

    if p_str not in seen_per_price:
        if os.path.exists(file_path):
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    existing = json.load(f)
                existing_nums = {
                    entry.get("number")
                    for entry in existing.get("numbers", [])
                    if isinstance(entry, dict) and entry.get("number")
                }
            except Exception:
                existing = None
                existing_nums = set()
        else:
            existing = None
            existing_nums = set()

        seen_per_price[p_str] = {
            "path": file_path,
            "filename": f"{p_str}m.json",
            "data": existing
            if isinstance(existing, dict) and isinstance(existing.get("numbers"), list)
            else {
                "price_azn": int(price) if price == int(price) else price,
                "currency": "AZN",
                "tab": tab,
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "count": 0,
                "numbers": [],
            },
            "seen_numbers": existing_nums,
        }

    bucket = seen_per_price[p_str]
    if number in bucket["seen_numbers"]:
        return False

    bucket["seen_numbers"].add(number)
    bucket["data"]["numbers"].append(
        {
            "number": number,
            "price": int(price) if price == int(price) else price,
            "level": level,
            "prefix": str(raw_item.get("prefix", "")).strip(),
            "msisdn": str(raw_item.get("msisdn", "")).strip(),
            "found_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
    )
    bucket["data"]["count"] = len(bucket["data"]["numbers"])
    bucket["data"]["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")

    with open(bucket["path"], "w", encoding="utf-8") as f:
        json.dump(bucket["data"], f, ensure_ascii=False, indent=2)

    return True


def github_request(method: str, url: str, token: str, payload: Optional[dict] = None) -> Optional[dict]:
    """GitHub REST API sorğusu göndərir."""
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
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        if e.code == 404 and method == "GET":
            return None
        err_body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub API xətası ({e.code}): {err_body}") from e


def upload_price_files_to_github(
    seen_per_price: dict,
    repo: str,
    token: str,
    branch: str,
    github_folder: str,
):
    """Qiymətə uyğun JSON fayllarını GitHub-da `<github_folder>/<qiymət>m.json` yoluna yazır."""
    clean_folder = github_folder.strip("/")
    print("\nGitHub-a yükləmə başlayır...")
    print(f"Repo: {repo} | Branch: {branch} | Qovluq: {clean_folder}")

    for p_str in sorted(seen_per_price.keys(), key=lambda x: float(x), reverse=True):
        bucket = seen_per_price[p_str]
        filename = bucket["filename"]
        repo_path = f"{clean_folder}/{filename}" if clean_folder else filename
        api_url = f"https://api.github.com/repos/{repo}/contents/{urllib.parse.quote(repo_path)}"

        # Mövcud faylın SHA dəyərini yoxla (varsa yeniləmək üçün lazımdır)
        existing_meta = github_request("GET", f"{api_url}?ref={urllib.parse.quote(branch)}", token)
        existing_sha = existing_meta.get("sha") if isinstance(existing_meta, dict) else None

        # Əgər fayl GitHub-da artıq varsa, köhnə nömrələrlə birləşdir
        merged_data = bucket["data"]
        if existing_meta and "content" in existing_meta:
            try:
                old_raw = base64.b64decode(existing_meta["content"]).decode("utf-8")
                old_json = json.loads(old_raw)
                if isinstance(old_json, dict) and isinstance(old_json.get("numbers"), list):
                    by_num = {
                        item["number"]: item
                        for item in old_json["numbers"]
                        if isinstance(item, dict) and item.get("number")
                    }
                    for item in bucket["data"]["numbers"]:
                        by_num[item["number"]] = item
                    merged_list = list(by_num.values())
                    merged_data = {
                        "price_azn": bucket["data"]["price_azn"],
                        "currency": "AZN",
                        "tab": bucket["data"]["tab"],
                        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "count": len(merged_list),
                        "numbers": merged_list,
                    }
            except Exception:
                pass

        encoded_content = base64.b64encode(
            json.dumps(merged_data, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii")

        payload = {
            "message": f"Add/update {repo_path} ({merged_data['count']} numbers)",
            "content": encoded_content,
            "branch": branch,
        }
        if existing_sha:
            payload["sha"] = existing_sha

        github_request("PUT", api_url, token, payload=payload)
        print(f"  ✓ {repo_path} ({merged_data['count']} nömrə)")


def extract_from_api(
    data,
    found: dict,
    min_price: float,
    max_price: Optional[float],
    output_dir: str,
    tab: str,
    seen_per_price: dict,
):
    """API cavabından nömrə + qiymət çıxarır."""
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

        if formatted not in found or price > found[formatted][0]:
            found[formatted] = (price, level)

        save_number_to_price_file(
            output_dir=output_dir,
            tab=tab,
            number=formatted,
            price=price,
            level=level,
            raw_item=item,
            seen_per_price=seen_per_price,
        )


def click_category(page, name: str) -> bool:
    """Kateqoriya düyməsinə kliklə."""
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


def click_show_more(page, max_clicks: int = 25) -> int:
    """'Daha çox göstər' düyməsini bas."""
    clicks = 0
    for _ in range(max_clicks):
        try:
            btn = page.locator("button:has-text('Daha çox'), button:has-text('Show more')").first
            if btn.count() == 0 or not btn.is_visible() or not btn.is_enabled():
                break
            btn.click(timeout=4000)
            page.wait_for_timeout(1500)
            clicks += 1
        except Exception:
            break
    return clicks


def main():
    parser = argparse.ArgumentParser(description="Bakcell nömrə skraperi + GitHub uploader")
    parser.add_argument("--tab", choices=["esim", "sim"], default="esim",
                        help="eSIM və ya adi SIM (default: esim)")
    parser.add_argument("--min-price", type=float, default=DEFAULT_MIN_PRICE,
                        help=f"Minimum qiymət (default: {DEFAULT_MIN_PRICE})")
    parser.add_argument("--max-price", type=float, default=None,
                        help="Maksimum qiymət (boş/None = limitsiz)")
    parser.add_argument("--max-show-more", type=int, default=25,
                        help="Hər kateqoriyada 'Daha çox' basma limiti (default: 25)")
    parser.add_argument("--local-dir", type=str, default=DEFAULT_LOCAL_DIR,
                        help="Lokal JSON qovluğu (default: nomrəler)")
    parser.add_argument("--github-repo", type=str, default=os.getenv("GITHUB_REPO", ""),
                        help="GitHub repo (format: owner/repo)")
    parser.add_argument("--github-token", type=str, default=os.getenv("GITHUB_TOKEN", ""),
                        help="GitHub Personal Access Token")
    parser.add_argument("--github-branch", type=str, default=os.getenv("GITHUB_BRANCH", "main"),
                        help="GitHub branch (default: main)")
    parser.add_argument("--github-folder", type=str, default=DEFAULT_GITHUB_FOLDER,
                        help="GitHub-dakı qovluq adı (default: nomrəler)")
    parser.add_argument("--no-github", action="store_true",
                        help="GitHub-a yükləmədən yalnız lokal JSON faylları yarat")
    args = parser.parse_args()

    min_price = args.min_price
    max_price = args.max_price
    url = f"{BASE_URL}?tab={args.tab}"
    found = {}
    seen_per_price = {}

    max_str = f"{max_price} ₼" if max_price is not None else "limitsiz"
    print(f"URL: {url}")
    print(f"Qiymət aralığı: >= {min_price} ₼  |  maksimum: {max_str}")
    print(f"Lokal qovluq: {os.path.abspath(args.local_dir)}")
    print("-" * 55)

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
                data = response.json()
                extract_from_api(
                    data=data,
                    found=found,
                    min_price=min_price,
                    max_price=max_price,
                    output_dir=args.local_dir,
                    tab=args.tab,
                    seen_per_price=seen_per_price,
                )
            except Exception:
                pass

        page.on("response", handle_response)

        print("Səhifə açılır...")
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2500)

        for cat in CATEGORIES:
            print(f"  → {cat} kateqoriyası...", end=" ", flush=True)
            if click_category(page, cat):
                more = click_show_more(page, max_clicks=args.max_show_more)
                print(f"yükləndi (+{more} dəfə 'Daha çox')")
            else:
                print("tapılmadı")
            page.wait_for_timeout(800)

        browser.close()

    print("-" * 55)
    print(f"Ümumi unikal nömrə (>= {min_price} ₼): {len(found)}")
    print(f"Yaradılan qiymət faylları: {len(seen_per_price)} ədəd")

    for p_str in sorted(seen_per_price.keys(), key=lambda x: float(x), reverse=True):
        info = seen_per_price[p_str]
        print(f"  • {info['path']}  ({info['data']['count']} nömrə)")

    if not args.no_github and seen_per_price:
        if not args.github_repo or not args.github_token:
            print("\nXəbərdarlıq: GITHUB_REPO və ya GITHUB_TOKEN təyin olunmayıb, GitHub-a yüklənmədi.")
            print("Nümunə: export GITHUB_REPO='user/repo' GITHUB_TOKEN='ghp_...'")
        else:
            upload_price_files_to_github(
                seen_per_price=seen_per_price,
                repo=args.github_repo,
                token=args.github_token,
                branch=args.github_branch,
                github_folder=args.github_folder,
            )


if __name__ == "__main__":
    main()
