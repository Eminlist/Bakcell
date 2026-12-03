# Bakcell Bahalı Nömrə Skraperi

Bakcell saytından bahalı eSIM/SIM nömrələrini avtomatik toplayır.

## Lokal işə salma

```bash
pip install playwright
playwright install chromium

# Minimum 80 ₼, maksimum limitsiz (MODE: premium | sade | all)
MIN_PRICE=80 MODE=premium python bakcell_bahali_nomreler.py
```

## GitHub Actions

1. Repo → **Actions** → **Bakcell Nömrə Skraper** → **Run workflow**
2. **Rejim** və **Minimum qiymət** seç (məs: 80, 150, 500) — **maksimum limitsizdir**
3. Bitəndən sonra **Artifacts** → `bahali-nomreler` yüklə

Nəticə `nomrəler/premium/` və `nomrəler/sade/` qovluqlarındakı `<qiymət>.json` fayllarına yazılır və repoya push olunur.

Hər run seçilmiş rejimin qovluğunu **tam əvəz edir**: saytda olmayan nömrələr və boş qalan qiymət faylları silinir. Saytdan 0 nömrə gələrsə (xəta ehtimalı), heç nə silinmir və run xəta ilə dayanır.
