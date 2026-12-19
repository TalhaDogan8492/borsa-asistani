# Borsa Asistanı — Yol Haritası

Kişisel kullanım için, BIST ve ABD hisseleri üzerinde **önce sanal cüzdanla (paper trading)**
çalışan bir yatırım asistanı. Sinyaller, öneriler ve uyarılar Telegram'a gelir; portföy ve
analizler web panelinde görünür. Çıktılar **yatırım tavsiyesi değildir**, yalnızca kişisel
karar desteğidir.

## Asıl hedef

1. **Piyasalar:** BIST ve ABD hisse borsaları (NYSE/NASDAQ). Avrupa sonra değerlendirilecek.
   **Kripto yok.**
2. **Analiz:** Yalnızca grafik değil; bir hissenin günlük, haftalık ve aylık hareketini
   **nelerin etkilediğini** ölçer ve açıklar: genel piyasa, sektör, kur, faiz, emtia (petrol vb.),
   bilançolar, KAP/şirket bildirimleri, haberler.
3. **Öneri:** Telegram'da bütçe ve süre söylenir (ör. `/oner 50000 TL 3ay`, `/oner 2000 USD 1ay`);
   asistan o süreye göre en uygun hisseleri lot/adet dağılımıyla ve gerekçeleriyle önerir.
   **Tutarlar hissenin kendi para biriminde** (BIST → TL, ABD → USD).
4. **Takip ve uyarı:** Önerilen ve tutulan hisseleri izler. Yükselmesi beklenen bir hissede
   düşüş riski işaretleri görürse (olumsuz bildirim/haber, tahminin tersine dönmesi, önemli
   seviyenin kırılması, olağandışı hacim, piyasa şoku) **olabildiğince hızlı** uyarır ve nedenini söyler.
5. **Önce sanal, sonra gerçek:** Öneriler sanal cüzdanda uygulanmış gibi izlenir. Açık onay
   verilene kadar gerçek para yok. Gerçeğe geçiş ayrı bir faz ve ölçütleri baştan yazılır.

## Gerçekçi beklentiler

Bu maddeler tasarımı yönlendirir:

- Hiçbir model düşüşleri düzenli olarak önceden bilemez. Hedef: sıralamada küçük ama ölçülebilir
  bir avantaj, iyi risk takibi ve iyi açıklama. "Neden hareket ediyor" analizi tahminden daha
  güvenilirdir; asıl değer büyük ölçüde oradadır.
- Uyarılar "düşüş olmadan önce" değil, **risk arttığında** veya **düşüş başladığında hızla** gelir.
- **Hız sınırı veri kaynağıdır:** Ücretsiz BIST verisi (borsapy) ~15 dk gecikmeli; gerçek zamanlı
  BIST verisi ücretlidir. ABD için ücretsiz/ucuz gerçek zamanlı seçenekler var (ör. Alpaca IEX,
  Finnhub) ama sınırlı. Başlangıç: ücretsiz kaynaklarla dakikalar içinde uyarı; gerçeğe
  geçerken ücretli gerçek zamanlı veri değerlendirilir.
- Her öneri **kayda geçer ve süresi dolunca puanlanır** (piyasayı geçti mi, maliyet sonrası
  getiri). Asistanın güvenilirliği bu kayıtla ölçülür; hiçbir model bu ölçüm olmadan
  "çalışıyor" sayılmaz.
- Yalnızca kişisel kullanım. Öneriler başkalarına sunulursa SPK yatırım danışmanlığı lisansı gerekir.

## Önceki denemeden çıkan dersler

| Neyi koruyoruz | Neyi değiştiriyoruz |
| --- | --- |
| `uv` + `ruff` + `pytest`, her adım ayrı dal ve PR | Her şeyi baştan planlamak yerine **dikey dilimler**: her faz sonunda çalışan, kullanılabilir bir şey olacak |
| Parquet + DuckDB fiyat deposu, atomik yazma | Kapsam büyüdükçe yalnızca veri katmanı bitmişti: **her faz bitince işe yaradığı ölçülür**, sonra sonrakine geçilir |
| Bölünme/bedelsiz düzeltmeli fiyat, seans içi yarım mumu atmak | Boş modül klasörleri açmıyoruz; modül ihtiyaç doğunca eklenir |
| İnternete bağlanan testlerin `live` işaretiyle ayrılması | İlk günden GitHub Actions (CI) ve Docker'a uygun yapı |

## Çalışma ilkeleri

- Her model için başarı ölçütü **önceden** yazılır; eğitimde görülmeyen dönemde (walk-forward),
  maliyetler düşüldükten sonra, mevcut trend stratejisi ve endeks (XU100 / S&P 500) ile
  karşılaştırılır. Geçemeyen model rafa kalkar.
- Basit → karmaşık: önce istatistik ve LightGBM; derin öğrenme ancak açık bir gerekçeyle.
- Dil modeli (Claude API) tahmin için kullanılmaz; haber/bildirim özeti, gerekçe yazımı ve
  serbest Türkçe komutları anlamak için kullanılır.

## Teknoloji seçimleri

| Alan | Seçim | Neden |
| --- | --- | --- |
| Dil / ortam | Python 3.13, `uv` | Hızlı, kilit dosyalı, tekrarlanabilir kurulum |
| Kod kalitesi | `ruff`, `pytest`, `pre-commit`, GitHub Actions | Testler ve denetim geçmeden `main`'e bir şey girmez |
| BIST fiyat verisi | `borsapy` (TradingView, ~15 dk gecikmeli) | Günlük (swing) strateji için yeterli |
| ABD fiyat verisi | `yfinance` ile başlangıç; kaynak arayüzü değiştirilebilir | Ücretsiz, bölünme düzeltmeli günlük veri |
| Fiyat deposu | Parquet + DuckDB | Hızlı, tek dosya, SQL ile sorgulanabilir |
| Uygulama verisi | SQLite + SQLAlchemy | Cüzdan, işlem, sinyal kayıtları; sunucuda tek dosya |
| Zamanlayıcı | APScheduler / bot iş kuyruğu | Seans kapanışı sonrası günlük döngü |
| Bildirim | `python-telegram-bot` | Sinyal, günlük rapor, komutlar, uyarılar |
| Web panel | FastAPI + Jinja/HTMX + Lightweight Charts | Ayrı bir frontend projesi gerektirmez, grafikler hafif |
| Tahmin modelleri | LightGBM (Faz 9) | Tablo verisinde güçlü, hızlı, yorumlanabilir |
| Dil modeli | Claude API (Faz 10 ve 12) | Özet, gerekçe ve serbest komut; tahmin için değil |
| Dağıtım | Docker + Docker Compose | Sunucu seçimi ne olursa olsun aynı şekilde çalışır |

## Fazlar

Her faz birkaç küçük adımdan oluşur; her faz = bir dal + bir PR + testler.

### Faz 0 — Temel (v0.0) ✅

- [x] Repo, `uv` paket iskeleti, `src/` yapısı
- [x] `ruff`, `pytest`, `pre-commit` kurulumu
- [x] GitHub Actions: her PR'da lint + test
- [x] Ayarlar (`pydantic-settings`, `.env`), loglama, BIST saat dilimi yardımcıları
- [x] README, LICENSE, sorumluluk reddi

**Bitti sayılır:** Boş proje CI'da yeşil, `uv run borsa --help` çalışıyor.

### Faz 1 — Veri (v0.1) ✅

- [x] Ortak veri modeli (enstrüman, günlük mum) ve doğrulama
- [x] BIST adaptörü (BIST 100, düzeltilmiş fiyat, istek sınırlama)
- [x] Parquet deposu + kaldığı yerden güncelleme
- [x] CLI: `borsa data update / status / show`
- [x] Veri kalitesi kontrolleri (eksik gün, sıfır hacim, ani sıçrama)

**Bitti sayılır:** Tek komutla BIST 100'ün yıllara yayılan günlük verisi indirilip güncellenebiliyor.

### Faz 2 — Analiz ve backtest (v0.2) ✅

- [x] İndikatörler: hareketli ortalamalar, RSI, MACD, ATR, hacim
- [x] Strateji arayüzü + ilk 2 kural tabanlı strateji (trend takibi, ortalamaya dönüş)
- [x] Backtest motoru: komisyon, kayma (slippage), tam sayı lot, tavan/taban kilidi
  (T+2 portföy içi alım-satımı kısıtlamadığı için modellenmedi; fiyat adımı kuralları
  düzeltilmiş geçmiş fiyatlarda yanıltıcı olduğu için Faz 3'teki sanal aracı kuruma bırakıldı)
- [x] Metrikler: getiri, maks. düşüş, Sharpe, kazanma oranı, XU100'e karşı performans
- [x] CLI: `borsa backtest <strateji>` ve HTML rapor

**Bitti sayılır:** Bir stratejinin geçmiş performansı endeksle karşılaştırmalı raporlanabiliyor.

### Faz 3 — Sanal cüzdan ve risk (v0.3) ✅

- [x] Sanal aracı kurum: emir, gerçekleşme, komisyon, BIST fiyat adımları
- [x] Cüzdan: nakit, pozisyonlar, günlük değer geçmişi (SQLite)
- [x] Risk kuralları: pozisyon büyüklüğü, stop-loss, maks. pozisyon sayısı, sektör sınırı
- [x] Günlük döngü: veri güncelle → sinyal üret → risk süz → sanal işlem → kaydet
  (backtest ile aynı planlama ve gerçekleşme kodunu kullanır; kaçırılan günleri telafi eder,
  bedelsiz/bölünmede pozisyonu düzeltir; nakit temettü henüz hesaba katılmıyor)

**Bitti sayılır:** Sistem kendi başına her akşam çalışıp sanal cüzdanı güncelliyor.

### Faz 4 — Telegram botu (v0.4 · **MVP**) ✅

- [x] Günlük rapor: cüzdan değeri, yeni sinyaller, açılan/kapanan pozisyonlar
- [x] Anlık uyarılar: stop-loss tetiklendi, bedelsiz düzeltmesi
  (yeni alım sinyalleri günlük raporun "sonraki açılışta" bölümünde; veri günlük olduğu için
  uyarılar da günlük döngüyle birlikte gelir)
- [x] Komutlar: `/portfoy`, `/sinyaller`, `/hisse THYAO`, `/performans`, `/yardim`
- [x] Yalnızca senin sohbet kimliğine yanıt veren güvenlik kontrolü
- [x] CLI: `borsa bot` (komutlar + günlük döngü aynı süreçte), `borsa notify test`

**Bitti sayılır:** Bilgisayarında çalışan asistan, her gün Telegram'dan rapor gönderiyor. → **İlk kullanılabilir sürüm**

### Faz 5 — Web panel (v0.5) ✅

- [x] FastAPI uygulaması ve basit giriş koruması (PBKDF2 parola özeti, imzalı oturum çerezi,
  hatalı deneme sınırı, içerik güvenlik politikası)
- [x] Sayfalar: özet (dashboard), portföy, hisse detay grafiği, sinyal geçmişi, backtest sonuçları
  (ayrıca tüm hisselerin listesi)
- [x] Cüzdan değeri vs. XU100 grafiği
- [x] CLI: `borsa web`, `borsa web password`

**Bitti sayılır:** Tarayıcıdan portföy ve grafikler izlenebiliyor.

### Faz 6 — Sunucuya taşıma (v1.0) ✅

- [x] Dockerfile + `docker-compose.yml` (bot, zamanlayıcı, web)
- [x] Kurulum: ev makinesi (Linux) + Tailscale; panel yalnızca kendi cihazlardan açılır.
  Rehber: [docs/SUNUCU.md](docs/SUNUCU.md) ("Ev makinesi (Tailscale)" bölümü)
- [x] GitHub Actions ile imaj yayını; SSH ile otomatik dağıtım hazır (VPS)
- [x] Ev makinesine otomatik dağıtım: sunucu yeni imajı günde dört kez kendisi denetleyip
  çeker (`deploy/ev-kurulum.sh`); GitHub'a ev ağına erişim verilmez
- [x] Dış izleme: makine 5 dakikada bir healthchecks.io'ya nabız gönderir (isteğe bağlı)
- [x] HTTPS (Caddy; ev kurulumunda Tailscale), gizli bilgilerin yönetimi
- [x] Günlük yedekleme, sağlık kontrolü, hata olunca Telegram'a uyarı

**Bitti sayılır:** Asistan 7/24 sunucuda çalışıyor, `main`'e giren her değişiklik otomatik yayına çıkıyor.

### Faz 7 — Çoklu piyasa ve para birimi (v1.1) ✅

- [x] Piyasaya ABD (NYSE/NASDAQ); piyasa başına saat dilimi, seans saatleri, tatil takvimi
  (`holidays.financial_holidays("NYSE")`), kesinleşme gecikmesi
- [x] Enstrümana para birimi; portföy başına para birimi (TL portföyü, USD portföyü)
- [x] ABD veri kaynağı (`yfinance` ile başla; kaynak arayüzü değiştirilebilir kalsın) ve evren:
  S&P 500. Kıyaslama: SPY
- [x] ABD maliyet modeli (komisyon, kayma; fiyat adımı 0,01 USD), kesirli değil tam adet
- [x] Backtest, sanal cüzdan, Telegram ve web panelinin piyasa/para birimi seçebilmesi

**Bitti sayılır:** `borsa data update --market ABD` çalışıyor; trend stratejisi ABD'de backtest
edilip S&P 500'e (SPY) karşı raporlanıyor; bir USD sanal portföyü günlük döngüde işleniyor.

Sonuç (trend, 100.000 USD, 2015–2026): yıllık %20,7, maks. düşüş -%31,3; SPY %10,9 / -%34,1.
Hisse, S&P 500'e girdiği günden önce alınmaz; yine de hayatta kalma yanlılığı vardır
(endeksten çıkan şirketler evrende yok).

### Faz 8 — Etki verisi ve "neden hareket ediyor" analizi (v1.2) ✅

- [x] Makro ve piyasa verisi, anahtarsız kaynaklardan: TCMB politika faizi ve TÜFE (borsapy),
  Fed faizi ve ABD TÜFE (FRED CSV), USD/TRY, EUR/TRY, petrol, altın, ABD 10 yıllık faiz,
  dolar endeksi, VIX (Yahoo). Sektör etkeni, sektördeki diğer hisselerin ortalamasından
- [x] Olay verisi: bilanço günleri (BIST, ABD; ABD'de kâr beklentisi ve gerçekleşen), KAP
  bildirimleri (BIST). SEC EDGAR bildirimleri sonraya (iletişim bilgili istemci adı ister)
- [x] Faktör analizi: piyasa, sektör (piyasadan arındırılmış), kur, faiz, emtia
  hassasiyetleri (son 250 gün, en küçük kareler); 1 gün / 1 hafta / 1 ay / 3 ay pencerelerinde
  hareketin ne kadarının hangi etkenden geldiği
- [x] Olay analizi: olay günündeki olağandışı getiri, bilanço günlerinin ortalama tepkisi
- [x] Telegram `/neden THYAO [1g|1h|1a|3a]`, `borsa neden`, web panelinde hisse sayfasına
  "Etkenler" bölümü

**Bitti sayılır:** Herhangi bir hisse için "son ayki hareketin şu kadarı piyasadan, şu kadarı
kurdan, şu kadarı şirkete özel" açıklaması üretiliyor ve testlerle doğrulanıyor.

### Faz 9 — Süreye göre tahmin modelleri (v1.3)

- [x] Hedefler: 1 hafta, 1 ay, 3 ay sonrası için endeksi geçme olasılığı ve beklenen getiri aralığı
- [x] Girdiler: teknik göstergeler + Faz 8 hassasiyetleri + makro + olay/bilanço yakınlığı
  (piyasa rejimi göstergeleri dahil). Eksik: Türkiye faiz/enflasyon geçmiş serisi ve geçmiş
  bilanço tarihleri depoda yok; yerine kur hareketi, endeks rejimi, çeyrek içi konum ve
  olağandışı hacim kullanıldı
- [x] LightGBM; walk-forward doğrulama, eğitim ve test arasında boşluk (sızıntı önleme);
  olasılık ve aralık ayarı yalnızca önceki yılların görülmemiş tahminleriyle
- [x] Başarı ölçütü önceden yazılır (aşağıda)
- [x] Öneri/tahmin kayıt tablosu: her tahmin tarihiyle saklanır, süresi dolunca puanlanır

**Bitti sayılır:** Modeller ölçütü geçiyor (geçmeyen süre için model kullanılmıyor) ve
tahmin isabeti raporlanabiliyor.

**Durum (2026-12-16):** Altyapı tamam (deneme, ölçüt, eğitim, günlük kayıt ve puanlama,
`/tahmin`, `borsa model`). **Hiçbir piyasa/süre ölçütü geçmedi** (sonuçlar README'de); kurala
göre modeller kullanılmıyor, tahminleri yalnızca ölçüm için kaydediliyor. İlk denemede BIST
1 ay ve 3 ay "geçiyor" görünüyordu; bunun hayatta kalma yanlılığından geldiği bulundu
(bugünkü BIST 100 listesi geçmişe uygulanınca model "o gün küçük olan hisse büyüyecek"
bilgisini sızdırıyordu) ve "o gün hacimce üst yarıda olma" kuralıyla giderildi. Bu düzeltme ve
olasılık ayarı ilk sonuçlar görüldükten sonra eklendi; ölçütün kendisi değişmedi.

#### Faz 9 başarı ölçütü (sonuçlar görülmeden yazıldı, 2026-12-16)

Her piyasa (BIST, ABD) ve her süre (1 hafta = 5, 1 ay = 21, 3 ay = 63 işlem günü) ayrı
değerlendirilir; ölçüt sonuçlara bakılarak değiştirilmez.

1. **Test dönemi:** 2020-01-01'den son veriye kadar, yıl yıl ileri yürüyen (walk-forward)
   deneme. Her yılın tahminleri, yalnızca o yıldan önce sonucu kesinleşmiş verilerle eğitilen
   modelden gelir: son eğitim örneğinin hedef günü test başlangıcından öncedir (süre kadar boşluk).
2. **Modelin stratejisi:** Her süre dolduğunda (5, 21 veya 63 işlem gününde bir) endeksi geçme
   olasılığı %50'nin üstünde olan hisselerden en yüksek 10 tanesi tutulur. Eşit ağırlık, aynı
   sektörden en fazla 3, stop yok; trend stratejisiyle aynı maliyetler, aynı backtest motoru,
   aynı "endekse girmeden alınmaz" kuralı.
3. **Geçme şartı (ikisi birden):** Aynı dönemde maliyetler sonrası
   - Sharpe oranı trend stratejisininkinden **yüksek**,
   - en büyük düşüşü trend stratejisininkinden **kötü değil**.
4. Ölçütü geçmeyen piyasa/süre için model öneri ve uyarılarda **kullanılmaz**; tahminleri
   yalnızca isabet ölçümü için kaydedilir. Model her ay yeniden eğitilir ve yeniden sınanır.

### Faz 10 — Bütçe ve süreye göre öneri (v1.4)

- [x] Telegram `/oner <tutar> <TL|USD> <süre>` (`borsa oner`)
- [ ] Serbest Türkçe: "50 binim var, 3 aylık ne önerirsin" (Faz 12'deki dil modeliyle birlikte)
- [x] Öneri motoru: trend stratejisinin sıralaması → risk kuralları (sektör, tek hisse sınırı,
  çeşitlendirme) → lot/adet yuvarlama → gerekçeli liste. Süre modelleri Faz 9 ölçütünü
  geçmediği için kullanılmıyor; geçen olursa bu adım yeniden ele alınır
- [x] Her öneri ayrı bir sanal portföy olarak açılır ve takip edilir (onay adımı yok)
- [x] `/onerilerim`: geçmiş öneriler ve gerçekleşen sonuçları (isabet oranı)

**Bitti sayılır:** Öneri komutu çalışıyor; her öneri sanal olarak takip ediliyor ve puanlanıyor.

**Durum (2026-12-19):** Tamam. `/oner` yanıtı önerinin trend stratejisinden geldiğini, modellerin
ölçütü geçmediği için kullanılmadığını ve BIST'te trendin 2020'den beri endeksi belirgin şekilde
geçmediğini her seferinde yazar. Geçmişe uygulanınca BIST'te 1 haftalık öneriler endeksin
gerisinde, 1 aylıklar başa baş, 3 aylıklar biraz önde kaldı (sayılar README'de). Önerilerin gerçekten işe yarayıp yaramadığını `/onerilerim`
kaydı gösterecek.

### Faz 11 — Gün içi izleme ve hızlı uyarılar (v1.5) ✅

- [x] Seans içinde izleme listesi (öneriler + portföyler) için sık fiyat kontrolü: BIST (gecikmeli)
  ve ABD 5 dakikada bir. ABD'de websocket akışı eklenmedi; gerekirse sonra değerlendirilir
- [x] Uyarı kuralları: gün içi düşüş, son 60 dakikada hızlı düşüş, derinleşen düşüş; endeks de
  sert düşüyorsa "piyasa geneli" notu
- [ ] Sonraya kalan kurallar: hacim patlaması, önemli seviye kırılması, stop yaklaşması; olumsuz
  bildirim (Faz 12 ile). Tahminin tersine dönmesi, ölçütü geçen model olmadığı için yok
- [x] Gürültü kontrolü: aynı uyarıyı tekrar etmeme, tek mesajda toplama, sessiz saatler
- [x] Uyarıdan gerçek düşüşe isabetin ölçümü (yanlış alarm oranı, sıradan haftalarla kıyas)

**Bitti sayılır:** İzlenen hissede olay olduktan sonra uyarı, veri gecikmesi + birkaç dakika
içinde Telegram'a geliyor; yanlış alarm oranı raporlanıyor.

**Durum (2026-12-19):** Düşüş uyarıları çalışıyor ve isabetleri `/uyarilar` ile raporlanıyor. Geçmiş
denemesinde (2024–2026) uyarıdan bir hafta sonra fiyatın daha aşağıda olma oranı BIST'te %52 (sıradan
haftalarda %49), ABD'de %45 (%48): uyarı olanı haber verir, düşüşün süreceğini göstermez.

### Faz 12 — Haber ve bildirim analizi (v1.6)

- [ ] KAP ve şirket haberlerinin toplanması; Claude API ile özet ve olumlu/olumsuz/önemsiz sınıflama
- [ ] Uyarılara ve önerilere haber gerekçesi; günlük raporda portföydeki hisselerin haber özeti
- [ ] Maliyet sınırı (günlük çağrı/token bütçesi) ve önbellek

**Bitti sayılır:** Önemli bir bildirim geldiğinde dakikalar içinde özetli uyarı geliyor;
dil modeli maliyeti bütçe içinde.

### Faz 13 — Gerçeğe geçiş (v2.0)

- [ ] Geçiş ölçütleri önceden yazılır (ör. en az X ay sanal kayıt, maliyet sonrası
  endeksi geçmek, maks. düşüş sınırı, uyarı isabeti)
- [ ] İlk aşama **elle uygulama**: asistan önerir, işlem aracı kurumda elle yapılır,
  gerçekleşen işlemler asistana girilir; sanal ve gerçek sonuç yan yana izlenir
- [ ] Otomatik emir yalnızca sonra ve ayrıca değerlendirilir (aracı kurum API'si, tutar
  sınırları, onay adımı). BIST'te bireysel API erişimi sınırlı; ABD'de seçenek daha fazla
- [ ] Gerçek zamanlı ücretli veri ihtiyacının değerlendirilmesi

## Kararlar

| Konu | Karar |
| --- | --- |
| Sunucu | Ev makinesi (Linux) + Tailscale |
| ABD evreni | S&P 500 |
| ABD kıyaslaması | SPY |
| Kripto | Yok |

## Açık kararlar

- ABD'den sonra Avrupa borsaları eklenecek mi?
- Ücretli veri (gerçek zamanlı BIST, ABD haber) için aylık bütçe ne kadar?
- Gerçeğe geçiş ölçütlerinin sayıları.

## Sonraya bırakılanlar

Eski "Faz 7 — Genişleme" maddelerinden yeni fazlara girmeyenler:

- TEFAS fonları
- Nakit temettülerin sanal cüzdana eklenmesi
- Hayatta kalma yanlılığının giderilmesi (tarihsel endeks bileşenleri)

## Çalışma kuralları

- Her adım ayrı dalda (`faz7/coklu-piyasa` gibi) geliştirilir ve PR ile `main`'e girer.
- `ruff check` ve `pytest` geçmeden, CI yeşil olmadan birleştirme yapılmaz.
- Gizli bilgiler (`.env`, tokenlar) asla repoya girmez.
- Her faz sonunda sürüm etiketi (`v0.1`, `v0.2` …) atılır.
