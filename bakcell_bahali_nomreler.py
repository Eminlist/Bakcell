def fetch_all_pages_for_templates(page, captured_requests: list, found: dict):
    seen_templates = set()
    specific_templates = []
    general_templates = []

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

        qs_no_page = {k: v for k, v in qs.items() if k != page_param}
        template_key = (parsed.netloc, parsed.path, json.dumps(qs_no_page, sort_keys=True))
        if template_key in seen_templates:
            continue
        seen_templates.add(template_key)

        entry = (parsed, qs, page_param, req_info["headers"])
        if "levels" in qs and qs["levels"] and any(v.strip() for v in qs["levels"]):
            specific_templates.append(entry)
        else:
            general_templates.append(entry)

    ordered_templates = specific_templates + general_templates
    print(f"\n[API] {len(ordered_templates)} şablon yoxlanılır...", flush=True)

    for parsed, base_qs, page_param, headers in ordered_templates:
        qs = {k: list(v) for k, v in base_qs.items()}
        levels_str = ",".join(qs.get("levels", ["ALL"]))
        print(f"\n→ Şablon: levels={levels_str}", flush=True)

        page_num = 0
        seen_page_items = set()
        empty_streak = 0

        while True:
            qs[page_param] = [str(page_num)]
            target_url = urllib.parse.urlunparse(
                parsed._replace(query=urllib.parse.urlencode(qs, doseq=True))
            )

            try:
                resp = page.context.request.get(target_url, headers=headers, timeout=25000)
                if not resp.ok:
                    print(f"   page={page_num}: HTTP {resp.status}", flush=True)
                    break
                data = resp.json()
            except Exception as e:
                print(f"   page={page_num}: xəta {e}", flush=True)
                break

            items, meta = extract_list_and_meta(data)
            if not items:
                empty_streak += 1
                print(f"   page={page_num}: items=0 (streak={empty_streak}) | meta={meta}", flush=True)
                if empty_streak >= 2:
                    break
                page_num += 1
                continue

            empty_streak = 0
            current_page_nums = tuple(
                f"{x.get('prefix','')}-{x.get('msisdn','')}"
                for x in items if isinstance(x, dict)
            )
            if page_num >= 2 and all(n in seen_page_items for n in current_page_nums if n != "-"):
                print(f"   page={page_num}: təkrar səhifə | meta={meta}", flush=True)
                break

            for n in current_page_nums:
                if n != "-":
                    seen_page_items.add(n)

            before = len(found)
            parse_items(data, found)
            added = len(found) - before
            sample_prices = [x.get("price") for x in items[:3] if isinstance(x, dict)]
            print(
                f"   page={page_num}: items={len(items)}, yeni={added}, cəmi={len(found)}, qiymətlər={sample_prices}, meta={meta}",
                flush=True,
            )

            page_num += 1
