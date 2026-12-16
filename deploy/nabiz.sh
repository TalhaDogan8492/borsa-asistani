#!/usr/bin/env bash
# Dış izleme servisine (healthchecks.io) nabız gönderir. Bot kendi durduğunu Telegram'dan
# bildiremez; makine kapanır ya da internet giderse hiç bildiremez. Bu yüzden:
#   - /saglik sorunsuzsa servise "çalışıyorum" denir,
#   - sorunluysa "sorun var" denir ve sorunun açıklaması gönderilir,
#   - nabız hiç gelmezse servis kendisi uyarır (e-posta, Telegram...).
# Adres .env'deki BORSA_NABIZ_URL'den gelir; boşsa hiçbir şey yapılmaz.
# deploy/ev-kurulum.sh bunu 5 dakikada bir çalıştırır.
set -uo pipefail

cd "${DIR:-$HOME/borsa-asistani}" || exit 1
url=$(sed -n 's/^BORSA_NABIZ_URL=//p' .env 2>/dev/null | tail -n 1 | tr -d "\"'")
if [[ -z "$url" ]]; then
  exit 0
fi

# Panelin bu makinedeki adresi (docker-compose.override.yml: 127.0.0.1:8000)
health=${BORSA_NABIZ_SAGLIK:-http://127.0.0.1:8000/saglik}
response=$(curl -sS -m 10 -w '\n%{http_code}' "$health" 2>&1)
code=${response##*$'\n'}
body=${response%$'\n'*}

if [[ "$code" == 200 ]]; then
  curl -fsS -m 10 --retry 3 -o /dev/null "$url"
else
  curl -fsS -m 10 --retry 3 -o /dev/null --data-raw "HTTP $code: $body" "$url/fail"
fi
