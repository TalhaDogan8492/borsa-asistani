# Borsa Asistanı — Yol Haritası

Kişisel kullanım için, BIST üzerinde **sanal cüzdanla (paper trading)** çalışan bir borsa asistanı.
Sinyaller Telegram'a gelir, portföy ve analizler web panelinde görünür.
Çıktılar **yatırım tavsiyesi değildir**, yalnızca karar desteğidir.

## Önceki denemeden çıkan dersler

| Neyi koruyoruz | Neyi değiştiriyoruz |
| --- | --- |
| `uv` + `ruff` + `pytest`, her adım ayrı dal ve PR | Her şeyi baştan planlamak yerine **dikey dilimler**: her faz sonunda çalışan, kullanılabilir bir şey olacak |
| Parquet + DuckDB fiyat deposu, atomik yazma | ML, TEFAS, KAP, EVDS gibi parçalar MVP'den çıkarıldı, sonraki fazlara taşındı |
| Bölünme/bedelsiz düzeltmeli fiyat, seans içi yarım mumu atmak | Boş modül klasörleri açmıyoruz; modül ihtiyaç doğunca eklenir |
| İnternete bağlanan testlerin `live` işaretiyle ayrılması | İlk günden GitHub Actions (CI) ve Docker'a uygun yapı |

## Teknoloji seçimleri

| Alan | Seçim | Neden |
| --- | --- | --- |
| Dil / ortam | Python 3.12+, `uv` | Hızlı, kilit dosyalı, tekrarlanabilir kurulum |
| Kod kalitesi | `ruff`, `pytest`, `pre-commit`, GitHub Actions | Testler ve denetim geçmeden `main`'e bir şey girmez |
| Fiyat verisi | `borsapy` (TradingView, ~15 dk gecikmeli) | Günlük (swing) strateji için yeterli |
| Fiyat deposu | Parquet + DuckDB | Hızlı, tek dosya, SQL ile sorgulanabilir |
| Uygulama verisi | SQLite + SQLAlchemy | Cüzdan, işlem, sinyal kayıtları; sunucuda tek dosya |
| Zamanlayıcı | APScheduler | Seans kapanışı sonrası günlük döngü |
| Bildirim | `python-telegram-bot` | Sinyal, günlük rapor, komutlar |
| Web panel | FastAPI + Jinja/HTMX + Lightweight Charts | Ayrı bir frontend projesi gerektirmez, grafikler hafif |
| Dağıtım | Docker + Docker Compose | Sunucu seçimi ne olursa olsun aynı şekilde çalışır |

## Fazlar

Her faz birkaç küçük adımdan oluşur; her adım = bir dal + bir PR + testler.

### Faz 0 — Temel (v0.0)
- [x] Repo, `uv` paket iskeleti, `src/` yapısı
- [x] `ruff`, `pytest`, `pre-commit` kurulumu
- [x] GitHub Actions: her PR'da lint + test
- [x] Ayarlar (`pydantic-settings`, `.env`), loglama, BIST saat dilimi yardımcıları
- [x] README, LICENSE, sorumluluk reddi

**Bitti sayılır:** Boş proje CI'da yeşil, `uv run borsa --help` çalışıyor.

### Faz 1 — Veri (v0.1)
- [x] Ortak veri modeli (enstrüman, günlük mum) ve doğrulama
- [x] BIST adaptörü (BIST 100, düzeltilmiş fiyat, istek sınırlama)
- [x] Parquet deposu + kaldığı yerden güncelleme
- [x] CLI: `borsa data update / status / show`
- [x] Veri kalitesi kontrolleri (eksik gün, sıfır hacim, ani sıçrama)

**Bitti sayılır:** Tek komutla BIST 100'ün yıllara yayılan günlük verisi indirilip güncellenebiliyor.

### Faz 2 — Analiz ve backtest (v0.2)
- [x] İndikatörler: hareketli ortalamalar, RSI, MACD, ATR, hacim
- [x] Strateji arayüzü + ilk 2 kural tabanlı strateji (trend takibi, ortalamaya dönüş)
- [x] Backtest motoru: komisyon, kayma (slippage), tam sayı lot, tavan/taban kilidi
  (T+2 portföy içi alım-satımı kısıtlamadığı için modellenmedi; fiyat adımı kuralları
  düzeltilmiş geçmiş fiyatlarda yanıltıcı olduğu için Faz 3'teki sanal aracı kuruma bırakıldı)
- [x] Metrikler: getiri, maks. düşüş, Sharpe, kazanma oranı, XU100'e karşı performans
- [x] CLI: `borsa backtest <strateji>` ve HTML rapor

**Bitti sayılır:** Bir stratejinin geçmiş performansı endeksle karşılaştırmalı raporlanabiliyor.

### Faz 3 — Sanal cüzdan ve risk (v0.3)
- [x] Sanal aracı kurum: emir, gerçekleşme, komisyon, BIST fiyat adımları
- [x] Cüzdan: nakit, pozisyonlar, günlük değer geçmişi (SQLite)
- [x] Risk kuralları: pozisyon büyüklüğü, stop-loss, maks. pozisyon sayısı, sektör sınırı
- [x] Günlük döngü: veri güncelle → sinyal üret → risk süz → sanal işlem → kaydet
  (backtest ile aynı planlama ve gerçekleşme kodunu kullanır; kaçırılan günleri telafi eder,
  bedelsiz/bölünmede pozisyonu düzeltir; nakit temettü henüz hesaba katılmıyor)

**Bitti sayılır:** Sistem kendi başına her akşam çalışıp sanal cüzdanı güncelliyor.

### Faz 4 — Telegram botu (v0.4 · **MVP**)
- [x] Günlük rapor: cüzdan değeri, yeni sinyaller, açılan/kapanan pozisyonlar
- [x] Anlık uyarılar: stop-loss tetiklendi, bedelsiz düzeltmesi
  (yeni alım sinyalleri günlük raporun "sonraki açılışta" bölümünde; veri günlük olduğu için
  uyarılar da günlük döngüyle birlikte gelir)
- [x] Komutlar: `/portfoy`, `/sinyaller`, `/hisse THYAO`, `/performans`, `/yardim`
- [x] Yalnızca senin sohbet kimliğine yanıt veren güvenlik kontrolü
- [x] CLI: `borsa bot` (komutlar + günlük döngü aynı süreçte), `borsa notify test`

**Bitti sayılır:** Bilgisayarında çalışan asistan, her gün Telegram'dan rapor gönderiyor. → **İlk kullanılabilir sürüm**

### Faz 5 — Web panel (v0.5)
- [x] FastAPI uygulaması ve basit giriş koruması (PBKDF2 parola özeti, imzalı oturum çerezi,
  hatalı deneme sınırı, içerik güvenlik politikası)
- [x] Sayfalar: özet (dashboard), portföy, hisse detay grafiği, sinyal geçmişi, backtest sonuçları
  (ayrıca tüm hisselerin listesi)
- [x] Cüzdan değeri vs. XU100 grafiği
- [x] CLI: `borsa web`, `borsa web password`

**Bitti sayılır:** Tarayıcıdan portföy ve grafikler izlenebiliyor.

### Faz 6 — Sunucuya taşıma (v1.0)
- [x] Dockerfile + `docker-compose.yml` (bot, zamanlayıcı, web)
- [ ] Sunucu kararı (VPS / ev makinesi) ve kurulum — rehber hazır: [docs/SUNUCU.md](docs/SUNUCU.md)
- [x] GitHub Actions ile otomatik dağıtım
- [x] HTTPS (Caddy), gizli bilgilerin yönetimi
- [x] Günlük yedekleme, sağlık kontrolü, hata olunca Telegram'a uyarı

**Bitti sayılır:** Asistan 7/24 sunucuda çalışıyor, `main`'e giren her değişiklik otomatik yayına çıkıyor.

### Faz 7 — Genişleme (v1.x)
- [ ] TEFAS fonları
- [ ] KAP haberleri ve bildirimleri
- [ ] Makro veriler (TCMB EVDS: faiz, enflasyon, kur)
- [ ] ML modelleri (LightGBM ile sinyal skorlama, BERTurk ile haber duyarlılığı)
- [ ] Piyasa rejimi tespiti, global piyasalar

## Çalışma kuralları

- Her adım ayrı dalda (`faz1/bist-adaptoru` gibi) geliştirilir ve PR ile `main`'e girer.
- `ruff check` ve `pytest` geçmeden birleştirme yapılmaz.
- Gizli bilgiler (`.env`, tokenlar) asla repoya girmez.
- Her faz sonunda sürüm etiketi (`v0.1`, `v0.2` …) atılır.
