#!/usr/bin/env python3
"""
Bakcell eSIM / SIM nömrə skraperi
Bahalı nömrələri (≥ MIN_PRICE) toplayır və fayla yazır.

İstifadə:
  python bakcell_bahali_nomreler.py
  MIN_PRICE=100 python bakcell_bahali_nomreler.py
  python bakcell_bahali_nomreler.py --tab sim --min-price 200
"""

import argparse
from typing import Optional
import os
import re
import time
from playwright.sync_api import sync_playwright

DEFAULT_MIN_PRICE = float(os.getenv("MIN_PRICE", "80"))
OUTPUT_FILE = "bahali_nomreler.txt"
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


def extract_from_api(data, found: dict, min_price: float, max_price: Optional[float] = None):
    """API cavabından nömrə + qiymət çıxarır. max_price=None → limitsiz."""
    if not isinstance(data, dict):
        return
    items = data.get("data") or data.get("content") or []
    if not isinstance(items, list):
        return

    for item in items:
        if not isinstance(item, dict):
            continue
        price = item.get("price")
        if price is None:
            continue
        try:
            price = float(price)
        except (TypeError, ValueError):
            continue

        prefix = str(item.get("prefix", "")).strip()
        msisdn = str(item.get("msisdn", "")).strip()
        if not prefix or not msisdn:
            continue

        if not prefix.startswith("0"):
            prefix = "0" + prefix

        formatted = format_number(prefix, msisdn)
        level = item.get("levelName") or item.get("level") or ""

        if price < min_price:
            continue
        if max_price is not None and price > max_price:
            continue

        if formatted not in found or price > found[formatted][0]:
            found[formatted] = (price, level)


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


def click_show_more(page, max_clicks: int = 8) -> int:
    """'Daha çox göstər' düyməsini bir neçə dəfə bas."""
    clicks = 0
    for _ in range(max_clicks):
        try:
            btn = page.locator("button:has-text('Daha çox'), button:has-text('Show more')").first
            if btn.count() == 0 or not btn.is_visible():
                break
            btn.click(timeout=4000)
            page.wait_for_timeout(1500)
            clicks += 1
        except Exception:
            break
    return clicks


def main():
    parser = argparse.ArgumentParser(description="Bakcell bahalı nömrə skraperi")
    parser.add_argument("--tab", choices=["esim", "sim"], default="esim",
                        help="eSIM və ya adi SIM (default: esim)")
    parser.add_argument("--min-price", type=float, default=DEFAULT_MIN_PRICE,
                        help=f"Minimum qiymət (default: {DEFAULT_MIN_PRICE})")
    parser.add_argument("--max-price", type=float, default=None,
                        help="Maksimum qiymət (boş/None = limitsiz)")
    parser.add_argument("--max-show-more", type=int, default=6,
                        help="Hər kateqoriyada 'Daha çox' basma sayı")
    args = parser.parse_args()

    min_price = args.min_price
    max_price = args.max_price  # None = limitsiz
    url = f"{BASE_URL}?tab={args.tab}"
    found = {}

    print(f"URL: {url}")
    max_str = f"{max_price} ₼" if max_price is not None else "limitsiz"
    print(f"Qiymət aralığı: ≥ {min_price} ₼  |  maksimum: {max_str}")
    print("-" * 50)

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
                extract_from_api(data, found, min_price, max_price)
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

        click_category(page, "Sadə")
        click_show_more(page, max_clicks=3)

        browser.close()

    sorted_items = sorted(found.items(), key=lambda x: (x[1][0], x[0]))

    max_label = f"{max_price} ₼" if max_price is not None else "limitsiz"
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write(f"# Bakcell bahalı nömrələr (≥ {min_price} ₼, max: {max_label}) – {args.tab.upper()}\n")
        f.write(f"# Tarix: {time.strftime('%Y-%m-%d %H:%M')}\n")
        f.write(f"# Tapılan: {len(sorted_items)} ədəd\n")
        f.write("-" * 40 + "\n")
        for num, (price, level) in sorted_items:
            price_str = str(int(price)) if price == int(price) else f"{price:.2f}"
            level_str = f"  [{level}]" if level else ""
            f.write(f"{num}   {price_str} ₼{level_str}\n")

    print("-" * 50)
    print(f"Tapılan nömrə sayı (≥ {min_price} ₼, max: {max_label}): {len(sorted_items)}")
    print(f"Siyahı '{OUTPUT_FILE}' faylına yazıldı.")

    if sorted_items:
        print("\nNümunə (ən bahalı 5-i):")
        for num, (price, level) in sorted_items[-5:][::-1]:
            p = int(price) if price == int(price) else price
            print(f"  {num}   {p} ₼  {level}")


if __name__ == "__main__":
    main()
