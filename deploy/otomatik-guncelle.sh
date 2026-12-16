#!/usr/bin/env bash
# Sunucunun kendini güncellemesi (ev makinesi gibi GitHub'ın SSH ile ulaşamadığı sunucular).
# GitHub'da yeni imaj yayımlandıysa onu ve aynı commit'teki compose dosyasıyla betikleri
# indirir, sonra deploy/guncelle.sh ile başlatır. Yeni sürüm yoksa hiçbir şey yapmaz.
#
# deploy/ev-kurulum.sh bunu systemd zamanlayıcısıyla günde dört kez, günlük döngülerin
# dışındaki saatlerde çalıştırır. Elle: bash deploy/otomatik-guncelle.sh
set -euo pipefail

cd "${DIR:-$HOME/borsa-asistani}"
if [[ ! -f .env ]]; then
  echo ".env dosyası yok: önce kurulumu tamamlayın (docs/SUNUCU.md)." >&2
  exit 1
fi
repo=TalhaDogan8492/borsa-asistani
files=(docker-compose.yml deploy/Caddyfile deploy/guncelle.sh deploy/otomatik-guncelle.sh
  deploy/nabiz.sh deploy/ev-kurulum.sh)

# .env'de sürüm sabitlendiyse o, yoksa en son sürüm
image=$(sed -n 's/^BORSA_IMAGE=//p' .env | tail -n 1 | tr -d "\"'")
image=${image:-ghcr.io/talhadogan8492/borsa-asistani:latest}

docker pull --quiet "$image" >/dev/null
latest=$(docker image inspect --format '{{.Id}}' "$image")
current=""
container=$(docker compose ps --quiet bot 2>/dev/null || true)
if [[ -n "$container" ]]; then
  current=$(docker inspect --format '{{.Image}}' "$container")
fi
if [[ "$latest" == "$current" ]]; then
  echo "Güncel: $image"
  exit 0
fi

rev=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")
if [[ "$rev" =~ ^[0-9a-f]{40}$ ]]; then
  # Dosyalar önce aynı klasördeki geçici bir yere iner; hepsi inince yerlerine taşınır.
  # mv aynı disk içinde dosyayı değiştirmez, yenisiyle yer değiştirir: çalışmakta olan bu
  # betik bozulmaz.
  tmp=$(mktemp -d .guncelleme.XXXXXX)
  trap 'rm -rf "$tmp"' EXIT
  for f in "${files[@]}"; do
    mkdir -p "$tmp/$(dirname "$f")"
    curl -fsSL --retry 3 -o "$tmp/$f" "https://raw.githubusercontent.com/$repo/$rev/$f"
  done
  mkdir -p deploy
  for f in "${files[@]}"; do
    mv -f "$tmp/$f" "$f"
  done
  echo "Dosyalar güncellendi: ${rev:0:7}"
else
  echo "İmajda commit bilgisi yok; compose dosyası güncellenmeden başlatılıyor." >&2
fi

bash deploy/guncelle.sh
