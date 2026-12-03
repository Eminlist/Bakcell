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

Fayllarda **yalnız nömrə** var (`055 335 24 50`), qiymət fayl adındadır:

- `Number/Platinum_1800.json`, `Gold_400.json`, `Titanium_750.json`, `Silver_125.json`, `Silver_300.json`, `Bronze_50.json`, `Bronze_200.json`, `Chrome_100.json`, `Iron_50.json` (ad = kateqoriya, rəqəm = ₼)
- `Number/Simple/1.json`, `2.json`, ... — Sadə nömrələr (hamısı 3 ₼), hər fayl ≤ 300 000 nömrə (~4.8 MB)
- `Number/Dublikat.json` — iki kateqoriyada çıxan nömrələr: `number`, `kept`, `price`, `also`, `diff`

Qaydalar:
- Hər run seçilmiş kateqoriyaların fayllarını **tam əvəz edir**: saytda olmayan nömrələr və boş qalan fayllar silinir. Dəyişməyən fayllar yenidən yazılmır.
- Eyni nömrə iki kateqoriyada çıxsa, **ən ucuz** qiymətli qalır.
- API səhifəsi alınmasa run xəta ilə dayanır və heç nə silinmir.
- Sadə çox böyükdür (~6.7 milyon nömrə, ~135 000 səhifə). 6 saatlıq limit yaxınlaşanda irəliləyiş Actions keşinə (`state/`) yazılır, workflow özünü `resume=true` ilə yenidən işə salıb qaldığı yerdən davam edir.
