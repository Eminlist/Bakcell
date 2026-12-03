# Bakcell Bahalı Nömrə Skraperi

Bakcell saytından bahalı eSIM/SIM nömrələrini avtomatik toplayır.

## Lokal işə salma

```bash
pip install playwright
playwright install chromium
python bakcell_bahali_nomreler.py --min-price 80
```

## GitHub Actions

1. Repo → **Actions** → **Bakcell Nömrə Skraper** → **Run workflow**
2. İstəyə görə `min_price`, `tab`, `max_show_more` dəyiş
3. Bitəndən sonra **Artifacts** → `bahali-nomreler` yüklə

Nəticə `bahali_nomreler.txt` faylına yazılır.
