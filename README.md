# Bakcell Bahalı Nömrə Skraperi

Bakcell saytından bahalı eSIM/SIM nömrələrini avtomatik toplayır.

## Lokal işə salma

```bash
pip install playwright
playwright install chromium

# Minimum 80 ₼, maksimum limitsiz
python bakcell_bahali_nomreler.py --min-price 80

# Minimum 200 ₼
python bakcell_bahali_nomreler.py --min-price 200
```

## GitHub Actions

1. Repo → **Actions** → **Bakcell Nömrə Skraper** → **Run workflow**
2. **Minimum qiymət** seç (məs: 80, 150, 500) — **maksimum limitsizdir**
3. Bitəndən sonra **Artifacts** → `bahali-nomreler` yüklə

Nəticə `bahali_nomreler.txt` faylına yazılır.
