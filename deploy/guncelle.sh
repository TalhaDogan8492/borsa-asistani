#!/usr/bin/env bash
# Sunucuda yeni sürümü başlatır ve bot ile web sağlıklı olana kadar bekler.
# GitHub Actions (yayin.yml) SSH üzerinden çalıştırır; elle de kullanılabilir:
#
#   bash deploy/guncelle.sh                         # en son sürüm (latest)
#   IMAGE=ghcr.io/talhadogan8492/borsa-asistani:<commit> bash deploy/guncelle.sh   # belirli sürüm
set -euo pipefail

cd "${DIR:-$HOME/borsa-asistani}"
if [[ ! -f .env ]]; then
  echo ".env dosyası yok: önce kurulumu tamamlayın (docs/SUNUCU.md)." >&2
  exit 1
fi
if [[ -n "${IMAGE:-}" ]]; then
  export BORSA_IMAGE="$IMAGE"
fi

docker compose pull --quiet
docker compose up -d --remove-orphans

echo "Servislerin sağlıklı olması bekleniyor..."
for _ in $(seq 36); do
  states=$(docker compose ps --format '{{.Service}} {{.Health}}' bot web)
  if [[ $(grep -c ' healthy$' <<<"$states") -eq 2 ]]; then
    echo "$states"
    docker image prune --force >/dev/null
    echo "Yayında: ${BORSA_IMAGE:-latest}"
    exit 0
  fi
  sleep 5
done

echo "Servisler 3 dakikada sağlıklı hale gelmedi:" >&2
docker compose ps >&2
docker compose logs --tail 40 bot web >&2
exit 1
