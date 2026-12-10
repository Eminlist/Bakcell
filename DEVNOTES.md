# Dev notes (key decisions)

- Script: `bakcell.py`; workflow `.github/workflows/bakcell.yml` (daily cron 02:23 UTC, auto-restart at 330 min via cache `state/`).
- Output: `Number/` -> `<English>_<price>.json` (numbers only, `055 xxx xx xx`), `Number/Simple/` (3 AZN, ~5 MB files `[price_]0PP_DD.json`), `Number/Dublikat.json`. No `Satilan.json` (not wanted).
- Every run deletes numbers no longer on the site (sold) in every mode (premium/sade/all). Duplicates: keep cheapest.
- Sade uses pattern crawl + incremental index `data/sade_index.json.gz` (full refresh every 28 days or FULL=true). First full build ~30-40 h; later daily runs are short.
- Site cap ~9 req/s: more runners do not help. Net-zero changes in a node may be missed (~1-2%).
- Verify a finished run: log `toplanan` == `saytda`; `Number/Simple/055_00.json...` exist; index committed; old `1.json` chunk purged.
- Full Sade run in progress: 47429434504 (started 2026-12-04 21:31 UTC). Hourly partial `Number/Simple/1.json` is temporary.
