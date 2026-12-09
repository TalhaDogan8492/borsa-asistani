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
| `src/borsa_asistani/core` | Ayarlar, loglama, BIST saati |
| `src/borsa_asistani/cli.py` | `borsa` komut satırı arayüzü |
| `tests/` | Testler |

## Lisans

[MIT](LICENSE)
