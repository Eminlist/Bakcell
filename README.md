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

## Gündəlik yeniləmə

Workflow hər gün 06:23 (Bakı) avtomatik işləyir (`mode=all`, `min_price=3`). Başqa run işləyirsə, gündəlik run keçilir.

- **Premium:** hər dəfə tam yenidən çəkilir (bir neçə dəqiqə).
- **Sadə:** ilk dəfə tam yığılır (təxminən 30-40 saat, 6 saatlıq hissələrlə avtomatik davam edir). Sonra hər gün **artımlı** işləyir: `data/sade_index.json.gz` hər prefiksin nömrə sayını saxlayır, yalnız sayı dəyişən hissələr yenidən çəkilir. Satılan nömrə siyahıdan silinir, yeni nömrə əlavə olunur.
- İlk 4 səviyyə (prefiks) hər dəfə yoxlanır (satış və yeni nömrə bir-birini ləğv edə bilər). Hələ də qaçan nadir hallar üçün 28 gündən bir avtomatik tam yoxlama edilir. İstəsən Actions-da `full=true` seç.
- Sayt dəqiqədə təxminən 9 sorğudan çox buraxmır (bir neçə runner da kömək etmir), ona görə tam yoxlama uzun çəkir.

## Nəticə formatı

Fayllarda **yalnız nömrə** var (`055 335 24 50`), qiymət fayl adındadır:

- `Number/Platinum_1800.json`, `Gold_400.json`, `Titanium_750.json`, `Silver_125.json`, `Silver_300.json`, `Bronze_50.json`, `Bronze_200.json`, `Chrome_100.json`, `Iron_50.json` (ad = kateqoriya, rəqəm = ₼)
- `Number/Simple/055_00.json` … `099_99.json` — Sadə nömrələr (3 ₼), ad = operator prefiksi və nömrənin ilk iki rəqəmi (təxminən 0.5 MB hər fayl)
- `Number/Dublikat.json` — iki kateqoriyada çıxan nömrələr: `number`, `kept`, `price`, `also`, `diff`

Qaydalar:
- Hər run saytda olmayan nömrələri silir (satılmış sayılır).
- Eyni nömrə iki kateqoriyada çıxsa, **ən ucuz** qiymətli qalır.
- Saytın adi səhifələməsi sabit deyil (nömrələrin təxminən 30%-i buraxılır), ona görə skript `number` axtarış şablonunu (`3******`, `33*****` ...) hissələrə bölür. Hər hissədə ≤ 50 nömrə olanda bir səhifə onu tam əhatə edir. Log sonunda `toplanan` ilə `saytda` saylarının uyğunluğu yoxlanır.
- API səhifəsi alınmasa və ya siyahı şübhəli dərəcədə (50%+) azalsa, run xəta ilə dayanır və heç nə silinmir.
