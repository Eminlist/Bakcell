# Bakcell Bahalı Nömrə Skraperi

Bakcell saytından bahalı eSIM/SIM nömrələrini avtomatik toplayır.

## Lokal işə salma

```bash
pip install -r requirements.txt
playwright install chromium

# MODE: premium | sade | all
MIN_PRICE=3 MODE=all python bakcell.py
```

## GitHub Actions

1. Repo → **Actions** → **Bakcell Nömrə Skraper** → **Run workflow**
2. **Rejim** (`premium`, `sade`, `all`) və **Minimum qiymət** seç. Maksimum limitsizdir.
3. Nəticə `Number/` qovluğuna yazılır.

## Nəticə formatı

`Number/Platin.json`, `Qızıl.json`, `Titan.json`, `Gümüş.json`, `Bürünc.json`, `Xrom.json`, `Dəmir.json`, `Sadə.json`:

```json
[{"number": "055 335 24 50", "price": 50}]
```

- Hər run seçilmiş kateqoriyaların fayllarını **tam əvəz edir**: saytda olmayan nömrələr silinir.
- Eyni nömrə iki kateqoriyada çıxsa, **ən ucuz** qiymətli qalır. Təkrarlar `Number/Dublikat.json`-da qeyd olunur: `number`, `kept` (qalan kateqoriya), `price`, `also` (digər kateqoriyalar və qiymətləri), `diff` (qiymət fərqi).
- API səhifəsi alınmasa run xəta ilə dayanır və heç nə silinmir.
- 6 saatlıq limit yaxınlaşanda irəliləyiş `state/scrape_state.json`-a yazılır, workflow özünü yenidən işə salıb qaldığı yerdən davam edir.
