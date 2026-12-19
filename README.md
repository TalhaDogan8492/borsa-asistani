# Borsa Asistanı

[![CI](https://github.com/TalhaDogan8492/borsa-asistani/actions/workflows/ci.yml/badge.svg)](https://github.com/TalhaDogan8492/borsa-asistani/actions/workflows/ci.yml)

Borsa İstanbul (BIST) ve ABD (S&P 500) hisseleri üzerinde sanal cüzdanla (paper trading)
çalışan kişisel borsa asistanı. TL ve USD portföyleri ayrı tutulur; her piyasa kendi saati,
tatil takvimi, maliyetleri ve kıyaslama endeksiyle (XU100, SPY) işlenir.
Sinyaller ve günlük raporlar Telegram'a gelir; portföy ve analizler web panelinde izlenir.
Bir hissenin hareketinin ne kadarının piyasadan, sektörden, kurdan, emtiadan ve faizden,
ne kadarının şirkete özel olduğu ayrıştırılır (`/neden`). 1 hafta, 1 ay ve 3 ay için tahmin
modelleri önceden yazılmış bir başarı ölçütüyle sınanır; ölçütü geçmeyen model kullanılmaz
(`/tahmin`). Tutar ve süre söylenince trend stratejisinden hisse önerir, her öneriyi sanal
portföy olarak izler ve sonucunu endeksle karşılaştırır (`/oner`, `/onerilerim`). Seans sürerken
portföylerdeki ve açık önerilerdeki hisselerde sert düşüş olursa haber verir (`/uyarilar`).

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
uv run borsa status     # BIST ve ABD saati, seans durumu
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
uv run borsa data update --market ABD  # S&P 500'ün tamamı (~5 dakika); -m ABD de olur
uv run borsa data show AAPL -m ABD
```

Veri komutlarının hepsi `--market` (`-m`) alır: `BIST` (varsayılan) veya `ABD`. Piyasanın
kıyaslama endeksi (XU100, SPY) de her güncellemede indirilir. Piyasanın tamamı
güncellenirken etken serileri ve makro veriler de güncellenir (bkz. [Etken analizi](#etken-analizi-neden-hareket-etti)).

Veri `~/borsa_veri/bars/<piyasa>/` altında, hisse başına bir Parquet dosyası olarak durur
(`BORSA_DATA_DIR` ile değiştirilebilir). Fiyatlar bölünme/bedelsiz için düzeltilmiştir
(temettü için değil) ve yalnızca seansı kesinleşmiş günler kaydedilir.

| | BIST | ABD |
| --- | --- | --- |
| Kaynak | borsapy (~15 dk gecikmeli) | yfinance (Yahoo Finance; resmî olmayan arayüz) |
| Evren | BIST 100 (`BORSA_BIST_UNIVERSE`) | S&P 500 (liste Wikipedia'dan) |
| Kıyaslama | XU100 | SPY |
| Saat / tatiller | İstanbul, 10:00–18:10 | New York, 9:30–16:00 (yarım günler 13:00), NYSE tatilleri |
| Para birimi, miktar | TL, lot | USD, tam adet |
| Fiyat adımı (sanal cüzdan) | BIST kademeleri | 0,01 USD |
| Komisyon / kayma (varsayılan) | %0,15 / %0,1 | %0,1 / %0,05 |

### Backtest

```bash
uv run borsa strategies                              # stratejileri listele
uv run borsa backtest trend                          # depodaki tüm hisselerle dene
uv run borsa backtest trend --start 2018-01-01       # tarih aralığı
uv run borsa backtest donus --max-positions 5 --commission 0.002
uv run borsa backtest trend -m ABD --start 2015-01-01   # S&P 500, SPY'a karşı
```

Piyasanın varsayılanları (başlangıç parası, komisyon, kayma, kıyaslama) ayarlardan gelir.
ABD'de bir hisse, S&P 500'e girdiği günden önce alınmaz: bugün endekste olan hisseleri
yükselişlerinden önce almak gerçekçi olmaz (rapor bunu not eder).

Her çalıştırma `~/borsa_veri/reports/` altına grafikli bir HTML rapor yazar
(`--report yol.html` ile değiştirilebilir, `--no-report` ile kapatılır).
İşlemler sinyalin ertesi günü açılışta gerçekleşir; komisyon ve kayma her iki yönde düşülür.

Risk kuralları backtest ve sanal cüzdanda aynıdır:

| Seçenek | Varsayılan | Anlamı |
| --- | --- | --- |
| `--max-positions` | 10 | En fazla pozisyon; her pozisyona portföy değerinin 1/N'i ayrılır |
| `--stop-atr` | yok | Stop-loss: ör. `3` → alış fiyatının 3 ATR(14) altı |
| `--sector-limit` | 3 | Aynı sektörden en fazla hisse (`borsa data sectors` gerekir) |

Stop ile çıkılan hisse 10 işlem günü boyunca yeniden alınmaz.

2014–2026 BIST 100 denemesinde (trend stratejisi, 10 pozisyon) ATR stop'u getiriyi
her ayarda düşürdü; çıkışı zaten strateji yapıyor. Sektör sınırı 3 ise yıllık getiriyi
%28,4'ten %33,4'e çıkardı. Bu yüzden stop varsayılan olarak kapalıdır.

ABD'de aynı strateji (100.000 USD, 10 pozisyon, sektör sınırı 3):

| Dönem | Yıllık getiri | Maks. düşüş | Sharpe | SPY yıllık | SPY maks. düşüş |
| --- | --- | --- | --- | --- | --- |
| 2000– | %12,9 | -%62,7 | 0,62 | %6,2 | -%56,5 |
| 2015– | %20,7 | -%31,3 | 0,82 | %10,9 | -%34,1 |
| 2020– | %20,4 | -%31,2 | 0,74 | %11,8 | -%34,1 |

> Sonuçlar hayatta kalma yanlılığı içerir: hisse evreni bugünkü BIST 100 / S&P 500
> bileşenleridir; endeksten çıkarılmış (çoğu zaman kötü giden) şirketler yoktur. Gerçek
> getiri büyük olasılıkla daha düşüktür.

### Sanal cüzdan

```bash
uv run borsa data sectors                              # sektör bilgisi (bir kez, birkaç dakika)
uv run borsa portfolio create trend --strategy trend   # 100.000 TL'lik sanal portföy
uv run borsa portfolio create donus --strategy donus --cash 50000 --max-positions 5
uv run borsa portfolio create abd-trend --strategy trend -m ABD   # 100.000 USD
uv run borsa run                                       # veriyi güncelle ve portföyleri işle
uv run borsa run -m ABD                                # yalnızca ABD
uv run borsa portfolio list                            # tüm portföylerin özeti
uv run borsa portfolio show trend                      # pozisyonlar, bekleyen emirler, işlemler
uv run borsa scheduler                                 # her işlem günü kendiliğinden çalış
```

Her akşam kesinleşen kapanış fiyatlarıyla sinyaller üretilir ve emirler planlanır; emirler
ertesi işlem gününün açılış fiyatından, piyasanın fiyat adımına yuvarlanarak gerçekleşir.
Portföyün piyasası ve para birimi oluşturulurken seçilir, sonra değişmez; TL ve USD
portföyleri birbirine çevrilmez.

`borsa run` ABD'yi yalnızca ABD verisi veya portföyü varsa işler. `borsa scheduler` (ve
`borsa bot`) her piyasayı kendi saatinde çalıştırır: BIST İstanbul saatiyle 18:45
(`BORSA_RUN_AT`), ABD New York saatiyle 17:30 (`BORSA_US_RUN_AT`; Türkiye'de 00:30 ya da
01:30). Saatler `--at` / `--us-at` ile de verilebilir.
Program birkaç gün çalışmazsa sonraki `run` kaçırılan günleri sırayla işler.
Portföyler `~/borsa_veri/portfoy.sqlite` dosyasında durur. Nakit temettüler henüz
hesaba katılmaz.

### Telegram botu

Asistan her işlem günü akşamı Telegram'dan rapor gönderir ve komutlara yanıt verir.

**1. Bot oluştur.** Telegram'da [@BotFather](https://t.me/BotFather)'a `/newbot` yaz, bota bir ad
ve `_bot` ile biten bir kullanıcı adı ver. Verdiği token'ı (`123456:ABC-...`) `.env` dosyasına yaz:

```bash
BORSA_TELEGRAM_BOT_TOKEN=123456:ABC-...
```

**2. Sohbet kimliğini öğren.** Yeni botuna Telegram'dan herhangi bir mesaj gönder, sonra tarayıcıda
`https://api.telegram.org/bot<TOKEN>/getUpdates` adresini aç (`<TOKEN>` yerine kendi token'ın).
Yanıttaki `"chat":{"id":123456789,...}` sayısını `.env` dosyasına yaz:

```bash
BORSA_TELEGRAM_CHAT_ID=123456789
```

**3. Dene ve başlat.**

```bash
uv run borsa notify test          # deneme mesajı
uv run borsa bot                  # komutları dinle + her işlem günü günlük döngü ve rapor
uv run borsa bot --at 19:00       # farklı BIST saati (--us-at: ABD, New York saati)
uv run borsa bot --no-schedule    # yalnızca komutlar
```

`borsa bot` günlük döngüyü kendisi çalıştırdığı için `borsa scheduler` ile birlikte
çalıştırılmamalıdır. Telegram ayarlıysa `borsa run` ve `borsa scheduler` da raporu gönderir
(`borsa run --no-notify` ile kapatılır).

| Komut | Yanıt |
| --- | --- |
| `/portfoy` (`/portfoy trend`) | Portföy değeri, getirisi, nakit ve pozisyonlar |
| `/sinyaller` | Son kapanışa göre planlanan, sonraki açılışta uygulanacak emirler |
| `/hisse THYAO`, `/hisse AAPL` | Son fiyat, SMA50/200, RSI, ATR, hacim, stratejilerin durumu |
| `/performans` | Portföy getirisi, aynı dönemde piyasanın endeksi (XU100/SPY), en büyük düşüş, işlem istatistikleri |
| `/neden THYAO`, `/neden AAPL 3a` | Hareketin etkenlere ayrışması, dönemdeki KAP/bilanço olayları, makro bağlam (bkz. [Etken analizi](#etken-analizi-neden-hareket-etti)) |
| `/tahmin`, `/tahmin THYAO` | Tahmin modellerinin deneme sonucu ve isabeti; hissenin 1 hafta / 1 ay / 3 ay tahmini (yalnızca ölçütü geçen süreler; bkz. [Tahmin modelleri](#tahmin-modelleri-1-hafta-1-ay-3-ay)) |
| `/oner 50000 TL 3a`, `/oner 2000 USD 1a` | Tutara ve süreye göre hisse önerisi; sanal portföy olarak izlenir (bkz. [Öneriler](#öneriler)) |
| `/onerilerim` | Önerilerin güncel durumu, sonuçları ve isabet oranı |
| `/uyarilar` | Son gün içi düşüş uyarıları, isabetleri ve izlemenin durumu (bkz. [Gün içi uyarılar](#gün-içi-düşüş-uyarıları)) |
| `/yardim` | Komut listesi |

Günlük rapor her portföy için değeri ve günlük değişimi, gerçekleşen alış/satışları, kapanan
işlemlerin kâr/zararını ve sonraki açılışta uygulanacak emirleri içerir. Stop ve bedelsiz
düzeltmesi gibi olaylar ayrıca "Uyarılar" mesajıyla gelir; gönderilemezse sonraki çalıştırmada
yeniden denenir. ABD raporu Türkiye'de gece geldiği için sessiz (bildirim sesi olmadan) gönderilir.

Bot yalnızca `BORSA_TELEGRAM_CHAT_ID`'deki sohbete yanıt verir; başka birinden gelen mesajlar
yanıtsız kalır ve loglanır. Bot açılınca kısa bir "başladı" mesajı gönderir; programda bir hata
olursa da Telegram'a uyarı gelir (en fazla 10 dakikada bir). Bot çalıştığı sürece yanıt verir;
7/24 çalışması için bkz. [Sunucuda çalıştırma](#sunucuda-çalıştırma).

### Etken analizi: neden hareket etti?

```bash
uv run borsa neden THYAO            # son 1 ay
uv run borsa neden AAPL --sure 3a   # 1g (son gün), 1h (hafta), 1a (ay), 3a (3 ay)
```

Telegram'da `/neden THYAO 1h`, web panelinde hisse sayfasındaki "Etkenler" bölümü aynı
sonucu verir. Hissenin son bir yıldaki (250 işlem günü) günlük getirileri, aynı günlerdeki
etkenlerle çok etkenli regresyonla açıklanır; seçilen dönemdeki her etkenin katkısı
"hassasiyet × etkenin o dönemdeki hareketi"dir, geriye kalan kısım şirkete özeldir. Katkıların
toplamı hissenin değişimine eşittir.

| | BIST | ABD |
| --- | --- | --- |
| Piyasa | XU100 | SPY |
| Sektör | Aynı sektördeki diğer hisselerin ortalaması (piyasadan arındırılmış) | Aynı (GICS sektörü) |
| Diğer etkenler | Dolar/TL, Brent petrol, altın | ABD 10 yıllık faiz, dolar endeksi, ham petrol (WTI), altın |
| Olaylar | KAP bildirimleri, bilanço günleri | Bilanço günleri, kâr beklentisi ve gerçekleşen |
| Makro bağlam | TCMB politika faizi, TÜFE | Fed faiz oranı, ABD TÜFE |

- **Olağandışı getiri:** etkenlerle açıklanamayan günlük hareket. Bir olay gününde günlük
  oynaklığın iki katını aşarsa ⚠️ ile işaretlenir.
- **Kaynaklar** anahtar gerektirmez: etkenler Yahoo Finance'ten, Türkiye makro verisi ve KAP
  borsapy'den, ABD makro verisi FRED'den gelir. Etkenler `~/borsa_veri/bars/ETKEN/`,
  makro veriler `makro.json`, olaylar `olaylar/` altında saklanır.
- **Sınırlar:** hassasiyetler geçmiş bir yılın ortalamasıdır ve zamanla değişir. Saat farkı
  nedeniyle (ör. BIST kapandıktan sonra oluşan petrol fiyatı) bir etkinin bir kısmı ertesi
  güne kayabilir. Analiz geçmişi açıklar, geleceği tahmin etmez.

### Tahmin modelleri (1 hafta, 1 ay, 3 ay)

```bash
uv run borsa model train -m BIST    # yıl yıl dene, ölçütü uygula, son modelleri eğit (~1-2 dk)
uv run borsa model train -m ABD     # 500 hisse: ~10 dk, en fazla ~2 GB bellek
uv run borsa model status           # deneme sonuçları ve kayıtlı tahminlerin isabeti
uv run borsa tahmin THYAO           # son tahmin (yalnızca ölçütü geçen süreler)
```

Her süre için LightGBM modelleri hissenin **endeksi geçme olasılığını** ve **getiri aralığını**
(%10–%90 dilimleri: 10 durumdan 8'inde getirinin kaldığı bant) tahmin eder. Girdiler: teknik
göstergeler, endekse ve sektöre göre getiri, piyasa ve etken hassasiyetleri (Faz 8), piyasa
rejimi (endeksin trendi, oynaklığı, 200 günlük ortalamanın üstündeki hisse oranı), etkenlerin
son hareketleri, ABD'de 10 yıllık faiz düzeyi, çeyrek içindeki konum.

- **Deneme:** 2020'den bugüne her yıl, model yalnızca o yıldan önce sonucu kesinleşmiş veriyle
  eğitilir ve o yılı tahmin eder. Olasılıklar ve aralık da yalnızca önceki yılların görülmemiş
  dönem tahminleriyle ayarlanır.
- **Başarı ölçütü** ([ROADMAP.md](ROADMAP.md#faz-9-başarı-ölçütü-sonuçlar-görülmeden-yazıldı-2026-12-16),
  sonuçlar görülmeden yazıldı): modelin seçtiği en iyi 10 hisseyi her süre dolunca yenileyen
  strateji, maliyetler sonrası trend stratejisinden yüksek Sharpe'a ve daha kötü olmayan en büyük
  düşüşe sahip olmalı. **Geçmeyen süre öneri ve uyarılarda kullanılmaz**; tahminleri yalnızca
  isabet ölçümü için kaydedilir.
- **Hayatta kalma yanlılığı:** hisse listesi bugünün endeksidir. Hisse, ABD'de endekse girdiği
  günden, BIST'te (giriş tarihleri bilinmediği için) o gün işlem hacmine göre listenin üst
  yarısında olduğu günlerden itibaren kullanılır. İlk denemede bu kural yokken BIST modeli
  "o gün küçük olan hisse ileride büyür" bilgisini geçmişten sızdırıp 3 ayda yıllık %73
  gösteriyordu; kural eklenince üstünlük kayboldu.
- **Kayıt:** günlük döngü her akşam tahminleri `predictions` tablosuna yazar, süresi dolanları
  gerçekleşen getiriyle puanlar (`/tahmin`, `borsa model status`). Bot her cumartesi 09:00'da
  28 günden eski ya da eksik modelleri yeniden eğitir ve sonucu sessizce bildirir.

İlk deneme sonuçları (2020 – Aralık 2026, maliyetler sonrası; AUC 0,50 = yazı-tura):

| Piyasa | Süre | Model Sharpe | Trend Sharpe | Model en büyük düşüş | Trend en büyük düşüş | AUC | Sonuç |
| --- | --- | --- | --- | --- | --- | --- | --- |
| BIST | 1 hafta | 0,33 | 1,18 | -%36 | -%43 | 0,50 | geçmedi |
| BIST | 1 ay | 0,45 | 1,18 | -%40 | -%43 | 0,50 | geçmedi |
| BIST | 3 ay | 0,29 | 1,18 | -%38 | -%43 | 0,47 | geçmedi |
| ABD | 1 hafta | 0,46 | 0,73 | -%57 | -%31 | 0,50 | geçmedi |
| ABD | 1 ay | -0,10 | 0,73 | -%61 | -%31 | 0,48 | geçmedi |
| ABD | 3 ay | 0,45 | 0,73 | -%41 | -%31 | 0,53 | geçmedi |

Yani yalnızca fiyat ve etken verisiyle, bu hisse evrenlerinde trend stratejisini geçen bir tahmin
bulunamadı; modeller şimdilik kullanılmıyor. Kayıt, gerçekten görülmemiş günlerdeki isabeti
ölçmeye devam eder. Yeni veri kaynakları (bilanço oranları, haber analizi) eklendikçe ölçüt
yeniden uygulanır.

### Öneriler

```bash
uv run borsa oner 50000 TL 3a     # Telegram'da: /oner 50000 TL 3a
uv run borsa oner 2000 USD 1a     # dolar → ABD hisseleri
uv run borsa onerilerim           # sonuçlar ve isabet oranı
```

Para birimi piyasayı belirler: TL → BIST, USD → ABD. Süre `1h` (1 hafta), `1a` (1 ay) veya `3a`
(3 ay); `50.000 TL 3 ay`, `50 bin TL 1 hafta` gibi yazımlar da olur.

- **Nereden geliyor:** Öneriler **trend stratejisinden** ve sanal cüzdanla aynı risk kurallarından
  gelir: en fazla 10 hisse, hisse başına tutarın en fazla %10'u, aynı sektörden en fazla 3. Tahmin
  modelleri başarı ölçütünü geçmediği için kullanılmaz. Trend stratejisinin süre kavramı yoktur;
  süre hisse seçimini değiştirmez, yalnızca önerinin ne kadar izleneceğini belirler.
- **Tutara uyarlama:** Yalnızca tam lot/adet alınır. Bir birimi bile hisse başı paya sığmayan hisse
  atlanır, yerine sıradaki gelir ve atlananlar yazılır. Artan para nakitte kalır.
- **İzleme:** Her öneri `oneri-N` adlı bir sanal portföydür. Alışlar, önerinin istendiği andan
  **sonraki** ilk açılışta yapılır (seans sürerken istenen öneri o günün geçmiş açılışından alınmış
  sayılmaz). Trendi bozulan hisse ertesi açılışta satılır ve haber verilir; yerine yenisi alınmaz.
  Süre dolunca kalanlar o günün kapanışından satılır; o gün kilitli olan hisse, işlem gördüğü ilk
  açılışı bekler.
- **İsabet:** `/onerilerim` süresi dolan önerilerin kaçının kazandırdığını ve kaçının kendi endeksini
  (XU100, SPY) geçtiğini maliyetler sonrası gösterir. Aynı istek aynı veriyle tekrarlanırsa ikinci
  kez sayılmaz. Veri 3 işlem gününden eskiyse öneri verilmez.

Stratejinin 2020 – Aralık 2026 sonucu (10 pozisyon, sektör sınırı 3, maliyetler sonrası); `/oner`
yanıtı da bunu yazar:

| | Trend yıllık | Endeks yıllık | Trend Sharpe | Endeks Sharpe | Trend en büyük düşüş | Endeks en büyük düşüş |
| --- | --- | --- | --- | --- | --- | --- |
| BIST (XU100) | %38,1 | %37,7 | 1,18 | 1,30 | -%43 | -%32 |
| ABD (SPY) | %19,8 | %11,4 | 0,73 | 0,64 | -%31 | -%34 |

Yani **BIST'te trend stratejisi endeksi belirgin şekilde geçmedi**; getirisi aynı düzeyde, dalgalanması
daha fazlaydı. ABD'de 2023 sonunda endeksin gerisindeydi, fark 2024 ve 2026'dan geliyor. BIST satırı
[tahmin modellerindeki](#tahmin-modelleri-1-hafta-1-ay-3-ay) işlem hacmi kuralıyla ölçüldü; kural
olmadan yıllık %43 görünür, ama o sonuç hayatta kalma yanlılığına daha açıktır (Sharpe yine
endeksin altında: 1,28). Öneriler bu
backtest'ten farklıdır: süreyle sınırlıdır ve satılan hissenin yerine yenisi alınmaz. Bu yüzden
önerilerin kendisi de ayrıca denendi: 2020'den beri her ayın 1'i ve 15'i akşamı 100.000 TL/USD'lik
öneri verilseydi (aynı kod, maliyetler sonrası, fiyat adımı yuvarlaması kapalı):

| | Öneri sayısı | Endeksi geçen | Endeksle ortalama fark |
| --- | --- | --- | --- |
| BIST 1 hafta | 167 | %40 | -0,9 puan |
| BIST 1 ay | 166 | %50 | +0,1 puan |
| BIST 3 ay | 162 | %54 | +2,2 puan |
| ABD 1 hafta | 167 | %48 | -0,2 puan |
| ABD 1 ay | 166 | %52 | +0,3 puan |
| ABD 3 ay | 162 | %48 | +1,6 puan |

**BIST'te 1 haftalık öneriler endeksin belirgin gerisinde kaldı:** bu kadar kısa sürede alım-satım
maliyeti (~%0,5) tek başına büyük bir yüktür. 3 aylık önerilerin dönemleri üst üste bindiği için
bağımsız deneme sayısı göründüğünden çok daha azdır. BIST satırlarında işlem hacmi kuralı yoktur
(öneriler bugünün listesinden seçilir), yani hayatta kalma yanlılığı nedeniyle iyimserdirler. Bu
ölçüm yalnızca bilgi içindir; kurallar sonuca bakılarak değiştirilmedi. Bedelsiz sonrası düzeltilmiş
eski fiyatlar birkaç kuruşa indiği için fiyat adımı yuvarlaması geçmişte gerçekte olmayan bir maliyet
ekler (ilk ölçümde açıktı ve BIST'i 0,3 puan kadar kötü gösteriyordu); bu yüzden kapalı ölçülür.
Bugünün fiyatlarıyla çalışan sanal portföylerde yuvarlama açıktır. Asıl ölçü, önceden
bilinmeyen günlerdeki `/onerilerim` kaydıdır.

### Gün içi düşüş uyarıları

`borsa bot` çalıştığı sürece, seans açıkken 5 dakikada bir portföylerdeki ve süresi dolmamış
önerilerdeki hisselerin fiyatına bakar; sert düşüşü Telegram'dan bildirir. Kurulum gerekmez.

```bash
uv run borsa izle              # şu anda bir kez bak (kaydetmez, bildirim göndermez)
uv run borsa uyarilar          # kayıt ve isabet (Telegram'da: /uyarilar)
```

Eşikler hissenin kendi günlük oynaklığıyla (σ, son 60 gün) ölçeklenir:

| Uyarı | Ne zaman |
| --- | --- |
| Gün düşüşü | Önceki kapanışa göre en az 2σ ve en az %3 düşüş |
| Hızlı düşüş | Son 60 dakikanın en yüksek fiyatına göre en az 1,25σ ve en az %2 düşüş |
| Düşüş sürüyor | O gün zaten uyarı verildiyse, fiyat son uyarının gün eşiğinin yarısı kadar daha altına inerse |

- **Tekrar yok:** hisse kaç portföyde olursa olsun tek uyarı gelir; aynı düşüş ancak belirgin
  derinleşirse yeniden bildirilir. Uyarılar veritabanında tutulduğu için bot yeniden başlasa da
  tekrarlanmaz. Aynı kontrolde çıkanlar tek mesajda toplanır.
- **Gecikme:** fiyatlar Yahoo Finance'ten gelir. BIST ~15 dakika gecikmeli, ABD neredeyse anlıktır;
  üstüne en fazla bir kontrol aralığı eklenir. Mesajda fiyatın saati yazar.
- **Temettü ve bölünme** günlerinde önceki kapanış düzeltilir; aksi halde fiyatın temettü kadar
  düşük açılması (BIST'te %12'ye varan örnekler var) sahte alarm üretirdi. BIST'te günlük sınırı aşan
  "düşüş" bozuk veri sayılır; uyarı verilmez, `/uyarilar`'da gösterilir.
- **Sessiz kalmaz:** fiyatlar gelmezse "izleme çalışmıyor" mesajı gider (günde bir kez).
- 23:00–08:00 arasındaki uyarılar sesli bildirim olmadan gelir. Aralık `BORSA_ALERT_INTERVAL`
  (dakika) ile değişir; `0` izlemeyi kapatır. `borsa scheduler` gün içi izleme yapmaz.

**Uyarılar satış sinyali değildir.** Ölçüt, sonuçlar görülmeden belirlendi: uyarıdan 5 işlem günü
sonraki kapanış uyarı fiyatının altındaysa isabet, değilse yanlış alarm. Aynı kurallar Ocak 2024 –
Aralık 2026 saatlik fiyatlarına, o gün trend stratejisinin tutacağı hisselerde uygulanınca:

| | Uyarı | İsabet | Yanlış alarm | Aynı hisselerde sıradan haftalarda düşüş oranı | Uyarıdan bir hafta sonra ortalama |
| --- | --- | --- | --- | --- | --- |
| BIST | 1.190 | %52 | %48 | %49 | +%0,1 |
| ABD | 6.656 | %45 | %55 | %48 | +%0,6 |

Yani uyarı olan düşüşü haber verir, **düşüşün süreceğini göstermez**; ABD'de bu hisseler sonrasında
ortalamada biraz toparlanmış. Bu yüzden her uyarı mesajında bu oranlar yazar. Saatlik veri 5 dakikalık
kontrolden kabadır (kısa süreli hızlı düşüşlerin bir kısmını görmez) ve hisse listesi bugünün
endeksidir. Eşikler isabete değil uyarı sayısına bakılarak seçildi ve bu sonuca göre değiştirilmedi.
Gerçek uyarıların isabeti her akşam günlük kapanışlarla ölçülür ve `/uyarilar`'da sıradan haftalarla
yan yana gösterilir. 10 hisselik bir portföyde ayda kabaca 8–20 uyarı beklenir.

### Web paneli

Portföyler, grafikler ve sinyal geçmişi tarayıcıda izlenir. Panel yalnızca okur; portföyleri
`borsa run` / `borsa bot` günceller.

**1. Parola belirle.** Komut, `.env` dosyasına yazılacak iki satır üretir (parolanın kendisi
saklanmaz, yalnızca özeti):

```bash
uv run borsa web password
# BORSA_WEB_PASSWORD_HASH=pbkdf2_sha256:600000:...
# BORSA_WEB_SECRET_KEY=...
```

**2. Başlat** ve tarayıcıda <http://127.0.0.1:8000> adresini aç:

```bash
uv run borsa web                  # parolalı
uv run borsa web --port 9000      # farklı port
uv run borsa web --no-auth        # parolasız (yalnızca 127.0.0.1 üzerinde)
```

| Sayfa | İçerik |
| --- | --- |
| Özet | Öneriler, portföy kartları (değer, günlük/toplam getiri, piyasanın endeksi), getiri grafiği, bekleyen emirler, son olaylar |
| Portföy | Değer ve endeks (XU100/SPY) grafiği, düşüş ve işlem istatistikleri, pozisyonlar, kapanan işlemler |
| Hisseler | Piyasa sekmeleri (BIST, ABD); son fiyat, günlük ve ~1 aylık değişim; arama ve sıralama |
| Hisse | Mum grafiği, SMA50/200, hacim, portföy işlemleri; indikatörler ve strateji durumu |
| Sinyaller | Tüm emirlerin geçmişi; portföy, durum ve hisseye göre süzme |
| Backtest | `borsa backtest` ile üretilen HTML raporlar |

Aynı adresten 15 dakikada 5 hatalı parola denemesi olursa giriş geçici olarak kapanır.
Oturum 7 gün geçerlidir; parola değişince eski oturumlar düşer. Grafikler
[Lightweight Charts](https://www.tradingview.com/lightweight-charts/) ile çizilir ve
kitaplık sürümü sabitlenmiş olarak CDN'den yüklenir (internet bağlantısı gerekir).

Evdeki başka bir cihazdan açmak için `BORSA_WEB_HOST=0.0.0.0` yapın. İnternete yalnızca HTTPS
arkasında açın (sunucu kurulumunda Caddy bunu yapar).

`/saglik` adresi giriş istemez ve dış izleme servisleri içindir: sorun yoksa `200`, bir
portföy son işlem gününü işlememişse veya (sunucuda) bot durmuşsa `503` döner.

### Yedekleme

Portföy veritabanı ve sektör listesi `<veri>/yedekler/borsa-TARİH.zip` dosyasına yedeklenir.
`borsa bot` ve `borsa scheduler` her günlük döngüden sonra (ABD etkinse günde iki kez) yedek alır;
son 14 yedek saklanır (`BORSA_BACKUP_KEEP`). `BORSA_BACKUP_TELEGRAM=true` ile her yedek
Telegram'a da sessizce gönderilir.

```bash
uv run borsa backup                                   # şimdi yedek al
uv run borsa backup list                              # yedekler (en yenisi başta)
uv run borsa backup restore borsa-20261209-184912.zip # geri yükle (önce mevcut durumu yedekler)
```

Geri yüklemeden önce bot ve web panelini durdurun. Fiyat verisi yedeklenmez; `borsa data update`
ile yeniden iner.

## Sunucuda çalıştırma

Asistan sunucuda Docker ile 7/24 çalışır: `bot` (Telegram, günlük döngü, yedek), `web` (panel)
ve `caddy` (HTTPS). `main`'e giren her değişiklik CI'dan geçince GitHub Actions imajı derleyip
`ghcr.io/talhadogan8492/borsa-asistani` adresine gönderir. VPS'e SSH ile dağıtılır; ev
makinesi (Tailscale) yeni sürümü günde dört kez kendisi denetleyip çeker.

```bash
# sunucuda, docker-compose.yml ve .env bulunan klasörde
bash deploy/guncelle.sh      # en son sürümü başlat, sağlıklı olana kadar bekle
docker compose ps            # durum ve sağlık
docker compose logs -f bot   # loglar
docker compose exec bot borsa portfolio list
```

Kurulum (sunucu hazırlığı, alan adı, ilk veri, otomatik dağıtım, yedekten dönme, izleme)
adım adım [docs/SUNUCU.md](docs/SUNUCU.md) dosyasındadır. Yerelde denemek için:
`docker build -t borsa-yerel .` ve ardından `BORSA_IMAGE=borsa-yerel docker compose up`
(panel: <https://localhost>, Caddy'nin yerel sertifikasıyla).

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
| `src/borsa_asistani/core` | Ayarlar, loglama, piyasa tanımları, BIST ve NYSE saati/tatil takvimi |
| `src/borsa_asistani/data` | Veri modeli, BIST (borsapy) ve ABD (yfinance) adaptörleri, etken serileri, makro veriler, şirket olayları, güncelleyici, kalite kontrolleri |
| `src/borsa_asistani/storage` | Parquet + DuckDB fiyat deposu, hisse/sektör bilgisi |
| `src/borsa_asistani/analysis` | Teknik indikatörler (SMA, EMA, RSI, MACD, ATR...), etken analizi ve "neden hareket etti" |
| `src/borsa_asistani/forecast` | Tahmin modelleri: özellikler, LightGBM, yıl yıl deneme, ayar, tahmin kaydı |
| `src/borsa_asistani/recommend` | Bütçe ve süreye göre öneri: isteğin okunması, önerinin hazırlanması, izleme, isabet |
| `src/borsa_asistani/watch` | Gün içi düşüş uyarıları: kurallar, kontrol, isabet |
| `src/borsa_asistani/strategies` | Strateji arayüzü, trend takibi, ortalamaya dönüş |
| `src/borsa_asistani/trading` | Backtest ve sanal cüzdanın ortak kuralları: risk, emir planı, gerçekleşme |
| `src/borsa_asistani/backtest` | Backtest motoru, performans ölçütleri, HTML rapor |
| `src/borsa_asistani/portfolio` | Sanal cüzdan: SQLite veritabanı ve günlük döngü |
| `src/borsa_asistani/notify` | Telegram: mesaj biçimleri, gönderici, bot komutları |
| `src/borsa_asistani/web` | Web paneli: FastAPI uygulaması, şablonlar, grafikler, parola koruması |
| `src/borsa_asistani/ops` | Sağlık kontrolü (kalp atışı), yedekleme ve geri yükleme |
| `src/borsa_asistani/cli.py` | `borsa` komut satırı arayüzü |
| `tests/` | Testler |
| `Dockerfile`, `docker-compose.yml`, `deploy/` | Docker imajı, sunucu kurulumu, Caddy, güncelleme betiği |
| `.github/workflows/` | CI (lint, test, Docker imajı) ve yayın (imaj + sunucuya dağıtım) |

## Lisans

[MIT](LICENSE)
