# Borsa Asistanı

[![CI](https://github.com/TalhaDogan8492/borsa-asistani/actions/workflows/ci.yml/badge.svg)](https://github.com/TalhaDogan8492/borsa-asistani/actions/workflows/ci.yml)

Borsa İstanbul (BIST) üzerinde sanal cüzdanla (paper trading) çalışan kişisel borsa asistanı.
Sinyaller ve günlük raporlar Telegram'a gelir; portföy ve analizler web panelinde izlenir.

> **Uyarı:** Bu proje eğitim ve kişisel kullanım amaçlıdır. Üretilen sinyaller ve
> raporlar yatırım tavsiyesi değildir.

## Durum

Proje geliştirme aşamasında. Planlanan fazlar ve ilerleme için [ROADMAP.md](ROADMAP.md) dosyasına bakın.

## Kurulum

Gereksinim: [uv](https://docs.astral.sh/uv/) (Python'u da kendisi kurar).

```bash
git clone https://github.com/TalhaDogan8492/borsa-asistani.git
cd borsa-asistani
uv sync                      # ortamı kur
cp .env.example .env         # ayarları düzenle
uv run pre-commit install    # commit öncesi otomatik denetim
```

## Kullanım

```bash
uv run borsa --help     # tüm komutlar
uv run borsa status     # BIST saati ve seans durumu
uv run borsa config     # geçerli ayarlar (gizli bilgiler maskelenir)
```

### Veri

```bash
uv run borsa data update               # BIST 100'ün tamamını indir/güncelle
uv run borsa data update THYAO ASELS   # yalnızca seçili hisseler
uv run borsa data update --full        # kayıtlıyı yok say, tüm geçmişi baştan indir
uv run borsa data status               # depoda ne var, güncel mi?
uv run borsa data show THYAO -n 10     # son 10 gün
uv run borsa data check                # veri kalitesi denetimi
```

Kıyaslama endeksi (varsayılan XU100) de her güncellemede indirilir.

Veri `~/borsa_veri/bars/BIST/` altında, hisse başına bir Parquet dosyası olarak durur
(`BORSA_DATA_DIR` ile değiştirilebilir). Fiyatlar bölünme/bedelsiz için düzeltilmiştir,
~15 dk gecikmelidir ve yalnızca seansı kesinleşmiş günler kaydedilir.

### Backtest

```bash
uv run borsa strategies                              # stratejileri listele
uv run borsa backtest trend                          # depodaki tüm hisselerle dene
uv run borsa backtest trend --start 2018-01-01       # tarih aralığı
uv run borsa backtest donus --max-positions 5 --commission 0.002
```

Her çalıştırma `~/borsa_veri/reports/` altına grafikli bir HTML rapor yazar
(`--report yol.html` ile değiştirilebilir, `--no-report` ile kapatılır).
İşlemler sinyalin ertesi günü açılışta gerçekleşir; komisyon ve kayma her iki yönde düşülür.

> Sonuçlar hayatta kalma yanlılığı içerir: hisse evreni bugünkü BIST 100 bileşenleridir.

## Geliştirme

```bash
uv run pytest            # testler
uv run ruff check .      # kod denetimi
uv run ruff format .     # biçimlendirme
```

İnternete bağlanan testler varsayılan olarak kapalıdır: `uv run pytest -m live`

Her değişiklik ayrı bir dalda geliştirilir ve PR ile `main`'e girer;
CI (lint + test) geçmeden birleştirme yapılmaz.

## Proje yapısı

| Klasör | Görevi |
| --- | --- |
| `src/borsa_asistani/core` | Ayarlar, loglama, BIST saati ve tatil takvimi |
| `src/borsa_asistani/data` | Veri modeli, BIST adaptörü, güncelleyici, kalite kontrolleri |
| `src/borsa_asistani/storage` | Parquet + DuckDB fiyat deposu |
| `src/borsa_asistani/analysis` | Teknik indikatörler (SMA, EMA, RSI, MACD, ATR...) |
| `src/borsa_asistani/strategies` | Strateji arayüzü, trend takibi, ortalamaya dönüş |
| `src/borsa_asistani/backtest` | Backtest motoru, performans ölçütleri, HTML rapor |
| `src/borsa_asistani/cli.py` | `borsa` komut satırı arayüzü |
| `tests/` | Testler |

## Lisans

[MIT](LICENSE)
