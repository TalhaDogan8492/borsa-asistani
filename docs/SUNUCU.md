# Sunucuda çalıştırma

Asistan sunucuda üç Docker konteyneri olarak çalışır:

| Konteyner | Görevi |
| --- | --- |
| `bot` | Telegram botu. Her işlem günü 18:45'te (BIST) veriyi günceller, portföyleri işler, raporu gönderir ve yedek alır. ABD verisi veya portföyü varsa aynısını New York saatiyle 17:30'da (Türkiye'de gece 00:30/01:30) sessizce yapar. |
| `web` | Web paneli. Dışarıya kapalıdır, yalnızca Caddy üzerinden erişilir. |
| `caddy` | HTTPS. Let's Encrypt sertifikasını kendisi alır ve yeniler. |

Fiyatlar, portföy veritabanı ve yedekler `borsa_veri` adlı Docker biriminde (`/data`) durur.
Konteynerler yeniden kurulsa da veri kaybolmaz. `main`'e giren her değişiklik CI'dan geçince
GitHub Actions imajı derler ([yayin.yml](../.github/workflows/yayin.yml)). VPS'te iş akışı yeni
sürümü SSH ile sunucuya dağıtır; ev makinesinde sunucu yeni sürümü kendisi çeker
([Ev makinesi](#ev-makinesi-tailscale)).

## 1. Sunucu seçimi

| | VPS (önerilen) | Ev makinesi |
| --- | --- | --- |
| Erişim | Alan adıyla her yerden (HTTPS) | Tailscale ile yalnızca kendi cihazlarından |
| Maliyet | Aylık birkaç avro | Elektrik; makine 7/24 açık olmalı |
| Kurulum | Bu belgedeki adımlar | Aynı adımlar + [Ev makinesi](#ev-makinesi-tailscale) notları |

**Önerilen en düşük donanım:** 2 GB RAM, 1 vCPU, 20 GB disk, Ubuntu 24.04 (veya Debian 13),
x86_64 (ARM sunucu için bkz. [Sorun giderme](#sorun-giderme)). Günlük döngüde 100 hissenin
verisi işlenirken bellek birkaç yüz MB'a çıkar. 1 GB RAM'li sunucuda takas (swap) alanı açın.

## 2. Alan adı

Alan adınızın DNS ayarlarında, sunucunun IP adresini gösteren bir **A kaydı** açın
(ör. `borsa.ornek.com → 203.0.113.7`).

Alan adınız yoksa IP'den türetilen ücretsiz bir ad kullanabilirsiniz:
`203-0-113-7.sslip.io`. Caddy buna da geçerli bir sertifika alır.

## 3. Sunucuyu hazırlama

Sunucuya `root` olarak bağlanıp ayrı bir kullanıcı, güvenlik duvarı ve Docker kurun:

```bash
adduser --disabled-password --gecos "" borsa
mkdir -p /home/borsa/.ssh && cp ~/.ssh/authorized_keys /home/borsa/.ssh/
chown -R borsa:borsa /home/borsa/.ssh

ufw allow OpenSSH && ufw allow 80/tcp && ufw allow 443/tcp && ufw allow 443/udp && ufw --force enable

curl -fsSL https://get.docker.com | sh          # Docker ve Compose eklentisi
usermod -aG docker borsa

apt-get install -y unattended-upgrades          # güvenlik güncellemeleri kendiliğinden
```

SSH'ta parolayla girişi kapatın: `/etc/ssh/sshd_config` içinde `PasswordAuthentication no`,
ardından `systemctl reload ssh`.

> `docker` grubundaki kullanıcı sunucuda root yetkisine denk sayılır. Bu kullanıcının SSH
> anahtarlarını (ve aşağıdaki dağıtım anahtarını) gizli tutun.

## 4. Dosyalar ve ayarlar

Bundan sonraki her şey `borsa` kullanıcısıyla yapılır (`ssh borsa@sunucu`):

```bash
mkdir -p ~/borsa-asistani/deploy && cd ~/borsa-asistani
base=https://raw.githubusercontent.com/TalhaDogan8492/borsa-asistani/main
curl -fsSLo docker-compose.yml   $base/docker-compose.yml
curl -fsSLo deploy/Caddyfile     $base/deploy/Caddyfile
for f in guncelle.sh otomatik-guncelle.sh nabiz.sh ev-kurulum.sh; do
  curl -fsSLo deploy/$f $base/deploy/$f
done
curl -fsSLo .env                 $base/.env.example
chmod 600 .env
nano .env
```

`.env` içinde en az şunlar doldurulmalı:

| Ayar | Değer |
| --- | --- |
| `BORSA_DOMAIN` | `borsa.ornek.com` (2. adımdaki ad) |
| `BORSA_TELEGRAM_BOT_TOKEN`, `BORSA_TELEGRAM_CHAT_ID` | README'deki Telegram adımları |
| `BORSA_WEB_PASSWORD_HASH`, `BORSA_WEB_SECRET_KEY` | Kendi bilgisayarınızda `uv run borsa web password` |

Sunucuda `BORSA_DATA_DIR`, `BORSA_WEB_HOST` ve `BORSA_WEB_SECURE_COOKIE` ayarlarının bir
etkisi yoktur; bunları compose dosyası belirler.

**İmaj erişimi.** İmaj `ghcr.io/talhadogan8492/borsa-asistani` adresinde yayımlanır.
GitHub'da *Packages → borsa-asistani → Package settings → Change visibility → Public*
ile herkese açık yapılırsa sunucuda giriş gerekmez. Paket özel kalacaksa, yalnızca
`read:packages` izni olan bir token ile bir kez giriş yapın:
`docker login ghcr.io -u TalhaDogan8492`.

## 5. İlk veri

**Seçenek A: kendi bilgisayarınızdaki veriyi taşıyın** (en hızlısı; portföyler de gelir).
Önce kendi bilgisayarınızda veri klasörünü paketleyip sunucuya kopyalayın:

```bash
tar -czf borsa_veri.tgz -C ~/borsa_veri .
scp borsa_veri.tgz borsa@sunucu:borsa-asistani/
```

Sonra sunucuda paketi birime açın:

```bash
cd ~/borsa-asistani
docker compose pull
docker compose run --rm -T bot tar -xzf - -C /data < borsa_veri.tgz && rm borsa_veri.tgz
```

**Seçenek B: sunucuda sıfırdan.** Sektör listesi yaklaşık 17 dakika sürer.

```bash
docker compose run --rm bot borsa data update
docker compose run --rm bot borsa data sectors
docker compose run --rm bot borsa portfolio create trend --strategy trend
# İsteğe bağlı: ABD (S&P 500, ~5 dakika) ve USD portföyü
docker compose run --rm bot borsa data update --market ABD
docker compose run --rm bot borsa portfolio create abd-trend --strategy trend --market ABD
```

**Tahmin modelleri** bot çalışırken her cumartesi 09:00'da (eksik ya da 28 günden eskiyse)
kendiliğinden eğitilir. Beklemeden eğitmek için (BIST ~2 dk; ABD ~10 dk ve en fazla ~2 GB bellek):

```bash
docker compose exec bot borsa model train -m BIST
docker compose exec bot borsa model train -m ABD
docker compose exec bot borsa model status
```

Modeller birimde `modeller/` altında durur; yedeğe girmez (yeniden eğitilebilir).

## 6. Başlatma

```bash
bash deploy/guncelle.sh      # imajı çeker, başlatır, servisler sağlıklı olana kadar bekler
docker compose ps            # durum
docker compose logs -f bot   # loglar (Ctrl+C ile çıkılır)
```

Telegram'a "🟢 Borsa Asistanı başladı" mesajı gelir ve panel `https://borsa.ornek.com`
adresinde açılır. İlk sertifika birkaç saniye içinde alınır.

Sık kullanılan komutlar:

```bash
docker compose exec bot borsa portfolio list
docker compose exec bot borsa run --no-update      # günlük döngüyü elle çalıştır
docker compose exec bot borsa backtest --strategy trend
docker compose restart bot web
```

## 7. Otomatik dağıtım (GitHub Actions)

Bunu bir kez kurduktan sonra `main`'e giren her değişiklik CI'dan geçer, imajı derlenir ve
sunucuda yeni sürüm başlatılır. Servisler 3 dakika içinde sağlıklı hale gelmezse iş akışı
başarısız olur ve loglar Actions sayfasında görünür.

Kendi bilgisayarınızda yalnızca dağıtım için bir anahtar üretin ve sunucuya ekleyin:

```bash
ssh-keygen -t ed25519 -N "" -C borsa-dagitim -f borsa_dagitim
ssh-copy-id -i borsa_dagitim.pub borsa@sunucu
ssh-keyscan -t ed25519 sunucu > borsa_known_hosts     # sunucunun kimliği
```

Ardından GitHub'da *Settings → Environments → New environment* ile **`sunucu`** adlı ortamı
açın. *Deployment branches* bölümünde yalnızca `main`'e izin verin. Değerleri tarayıcıdan ya
da `gh` ile girin:

```bash
gh variable set DEPLOY_HOST --env sunucu --body borsa.ornek.com
gh variable set DEPLOY_USER --env sunucu --body borsa              # varsayılan: borsa
# isteğe bağlı: DEPLOY_PORT (22), DEPLOY_PATH (borsa-asistani)
gh secret set DEPLOY_SSH_KEY --env sunucu < borsa_dagitim
gh secret set DEPLOY_KNOWN_HOSTS --env sunucu < borsa_known_hosts
rm borsa_dagitim                                                   # özel anahtar artık GitHub'da
```

İlk dağıtımı denemek için: *Actions → Yayın → Run workflow*. `DEPLOY_HOST` tanımlı değilse
iş akışı yalnızca imajı yayımlar.

**Eski sürüme dönmek:** sunucuda istediğiniz commit'in imajıyla başlatın:

```bash
IMAGE=ghcr.io/talhadogan8492/borsa-asistani:<commit-kimliği> bash deploy/guncelle.sh
```

## 8. Yedekler

- **Ne zaman:** her işlem günü, günlük döngüden sonra.
- **Ne:** `portfoy.sqlite` ve `instruments.json`. Fiyat verisi yedeklenmez; kaynaktan yeniden iner.
- **Nerede:** `/data/yedekler/borsa-TARİH.zip`. Son 14 yedek saklanır (`BORSA_BACKUP_KEEP`).

**Sunucu dışı kopya.** `.env`'de `BORSA_BACKUP_TELEGRAM=true` yapılırsa her yedek
Telegram'a da sessizce (bildirim sesi olmadan) gönderilir. Sunucu tümüyle kaybolsa bile
yedek Telegram sohbetinde kalır. Elle indirmek için:

```bash
docker compose cp bot:/data/yedekler ./yedekler        # sunucuda, sonra scp ile alın
```

**Geri yükleme.** Önce mevcut durumun yedeği alınır, yedek doğrulanır, sonra dosyalar yerine
konur:

```bash
docker compose stop bot web
docker compose run --rm bot borsa backup list
docker compose run --rm bot borsa backup restore borsa-20261209-184912.zip --yes
docker compose start bot web
```

Telegram'dan indirdiğiniz bir yedek için önce dosyayı birime kopyalayın:
`docker compose cp borsa-....zip bot:/data/yedekler/` (bot durdurulmuş olsa da çalışır).

## 9. İzleme ve uyarılar

Telegram'a şu durumlarda mesaj gelir:
- Bot başladığında (her dağıtımda; sessiz mesaj).
- Günlük döngü başarısız olduğunda veya o gün işlenecek veri olmadığında.
- Veri kaynağına hiç erişilemediğinde.
- Yedek alınamadığında.
- Seans sürerken portföylerdeki veya açık önerilerdeki bir hisse sert düştüğünde (`/uyarilar`).
- Gün içi fiyatlar art arda birkaç kontrolde gelmediğinde (günde bir kez; sessiz mesaj).
- Programdaki diğer hatalarda. Mesaj yağmuru olmasın diye en fazla 10 dakikada bir uyarı
  gider; aradaki hatalar sayılır.

Botun kendisi durursa bunu Telegram'dan bildiremez. Bunun için dışarıdan bir izleme servisi
(UptimeRobot, Better Stack vb. ücretsiz planlar) `https://borsa.ornek.com/saglik` adresini
5 dakikada bir denetlesin. Bu adres giriş istemez. Sorun yoksa `200`, varsa `503` ve kısa
bir açıklama döner:

- Bot 5 dakikadan uzun süredir kalp atışı vermiyor (durmuş ya da takılmış).
- Bir portföy son işlem gününü işlememiş (döngü çalışmamış ya da veri inmemiş).
- Veritabanı okunamıyor.

Ev makinesinde panel internetten erişilemediği için bu servisler adresi denetleyemez. Orada
makine nabzı kendisi gönderir: [Dış izleme](#ev-makinesi-tailscale).

Docker da `bot` ve `web` için dakikada bir sağlık kontrolü yapar (`docker compose ps`).
Çöken konteyner kendiliğinden yeniden başlar. Loglar konteyner başına en fazla 30 MB tutulur.

## Ev makinesi (Tailscale)

Evdeki bir makinede (ör. eski bir dizüstü veya Raspberry Pi 4/5) internete port açmadan
çalıştırmak için:

1. Makineye ve telefonunuza [Tailscale](https://tailscale.com) kurun ve aynı hesapla girin.
2. 3–6. adımları uygulayın; alan adı (2. adım) gerekmez. Güvenlik duvarında 80/443 açmayın.
3. Kurulum klasöründe ev kurulumu betiğini bir kez çalıştırın:

   ```bash
   cd ~/borsa-asistani && sudo bash deploy/ev-kurulum.sh
   ```

   Betik şunları yapar (yeniden çalıştırmak zararsızdır):
   - `docker-compose.override.yml` ile paneli yalnızca bu makineye açar
     (`127.0.0.1:8000`) ve `caddy`'yi kapatır. Evde HTTPS'i Tailscale verir.
   - **Otomatik güncelleme** kurar: systemd zamanlayıcısı günde dört kez (08:15, 12:15,
     16:15, 21:15 İstanbul) yeni imaj var mı bakar. Varsa imajı, aynı commit'teki
     `docker-compose.yml` ve `deploy/` betiklerini indirip `guncelle.sh` ile başlatır.
     Saatler günlük döngülerle (18:45 BIST, 00:30/01:30 ABD) çakışmaz. GitHub'a SSH anahtarı
     veya Tailscale erişimi vermek gerekmez.
   - `.env`'de `BORSA_NABIZ_URL` varsa dış izleme nabzını açar (aşağıda).

4. HTTPS adresini Tailscale verir: `sudo tailscale serve --bg 8000`. Panel
   `https://<makine-adı>.<tailnet>.ts.net` adresinde, yalnızca sizin cihazlarınızdan açılır.
   443 portu doluysa başka bir HTTPS portu seçilebilir:
   `sudo tailscale serve --bg --https 8443 8000` → `https://<makine-adı>.<tailnet>.ts.net:8443`.
   Kurulu ayar: `tailscale serve status`.

Yeni sürümü beklemeden hemen almak için: `sudo systemctl start borsa-guncelle.service`
(sonuç: `journalctl -u borsa-guncelle.service -n 30`). Elle `bash deploy/guncelle.sh` da
çalışır, ama compose dosyasını güncellemez.

**Dış izleme (isteğe bağlı, önerilir).** Bot durursa ya da makine kapanırsa bunu kendisi
bildiremez. [healthchecks.io](https://healthchecks.io)'da ücretsiz bir hesap açın ve bir
*check* ekleyin (*Period* 5 dakika, *Grace* 15 dakika). *Integrations* bölümünden Telegram'ı
bağlayın. Check'in ping adresini (`https://hc-ping.com/...`) `.env`'e yazın ve betiği yeniden
çalıştırın:

```bash
BORSA_NABIZ_URL=https://hc-ping.com/<kimlik>
```

Makine 5 dakikada bir `/saglik`'i denetler. Sorun yoksa nabız, sorun varsa "sorun var" ve
açıklaması gider. Nabız hiç gelmezse (elektrik, internet, makine kapalı) servis uyarır.

Makine uykuya geçmemeli ve elektrik kesintisinden sonra kendiliğinden açılmalıdır (BIOS:
*Restore on AC power loss*). Docker konteynerleri ve zamanlayıcılar makine açılınca
kendiliğinden başlar.

## Sorun giderme

| Belirti | Çözüm |
| --- | --- |
| `docker compose ps`'te `bot` sürekli yeniden başlıyor | `docker compose logs bot`. Çoğunlukla `.env`'deki Telegram token'ı veya sohbet kimliği yanlıştır. |
| Sertifika alınamıyor | DNS kaydı sunucuyu gösteriyor mu (`dig +short borsa.ornek.com`), 80/443 açık mı? `docker compose logs caddy` |
| `/saglik` "portföy son işlem gününü işlememiş" | `docker compose logs bot`; elle `docker compose exec bot borsa run` |
| Evde yeni sürüm gelmiyor | `journalctl -u borsa-guncelle.service -n 30`; zamanlayıcı kurulu mu: `systemctl list-timers 'borsa-*'` |
| Evde 80/443 portlarında `caddy` çalışıyor | `sudo bash deploy/ev-kurulum.sh` (caddy'yi kapatır) |
| Panelde giriş "çok fazla deneme" | 15 dakika bekleyin; ya da `docker compose restart web` |
| `pull access denied` | İmaj özel: 4. adımdaki `docker login` veya paketi herkese açık yapın. |
| ARM sunucu (ör. Ampere, Raspberry Pi) | Depoda *Settings → Variables* altında `IMAGE_PLATFORMS=linux/amd64,linux/arm64` tanımlayın. Derleme uzar. |
