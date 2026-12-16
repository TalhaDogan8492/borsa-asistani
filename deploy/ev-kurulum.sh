#!/usr/bin/env bash
# Ev makinesi (Tailscale) kurulumunu tamamlar. Kurulum klasöründe bir kez çalıştırılır;
# yeniden çalıştırmak zararsızdır (ayarlar değiştiyse günceller):
#
#   cd ~/borsa-asistani && sudo bash deploy/ev-kurulum.sh
#
# 1. caddy konteynerini kapatır: evde HTTPS'i Tailscale verir, caddy gerekmez.
# 2. Otomatik güncellemeyi kurar: systemd zamanlayıcısı günde dört kez (08:15, 12:15,
#    16:15, 21:15 İstanbul) yeni sürüm var mı bakar (deploy/otomatik-guncelle.sh).
#    Bu saatler günlük döngülerle (18:45 BIST, 00:30/01:30 ABD) çakışmaz.
# 3. .env'de BORSA_NABIZ_URL varsa 5 dakikada bir dış izleme servisine nabız gönderir
#    (deploy/nabiz.sh). Yoksa nabız zamanlayıcısı kapatılır.
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "sudo ile çalıştırın: sudo bash deploy/ev-kurulum.sh" >&2
  exit 1
fi
user=${SUDO_USER:-}
if [[ -z "$user" || "$user" == root ]]; then
  echo "Kendi kullanıcınızdan sudo ile çalıştırın (root oturumundan değil)." >&2
  exit 1
fi
if [[ ! -f docker-compose.yml || ! -f .env ]]; then
  echo "Kurulum klasöründe çalıştırın (docker-compose.yml ve .env'in olduğu yer)." >&2
  exit 1
fi
dir=$PWD
if ! id -nG "$user" | tr ' ' '\n' | grep -qx docker; then
  echo "UYARI: $user docker grubunda değil; otomatik güncelleme çalışamaz." >&2
  echo "       sudo usermod -aG docker $user  (sonra oturumu kapatıp açın)" >&2
fi

# --- 1. caddy kapalı ---------------------------------------------------------------
override=docker-compose.override.yml
if [[ ! -f $override ]]; then
  cat >"$override" <<'EOF'
# Ev makinesi: panel yalnızca bu makineye açık (Tailscale HTTPS'i buradan alır),
# caddy çalışmaz.
services:
  web:
    ports: ["127.0.0.1:8000:8000"]
  caddy:
    profiles: [kapali]
EOF
  chown "$user": "$override"
  echo "$override oluşturuldu."
elif grep -Eq '^[[:space:]]+caddy:' "$override"; then
  echo "$override içinde caddy ayarı zaten var."
else
  # services altındaki girintiyle aynı girintide ekle
  indent=$(awk '/^services:/ {f=1; next} f && /^[[:space:]]+[^[:space:]#]/ {match($0, /^[[:space:]]+/); print substr($0, 1, RLENGTH); exit}' "$override")
  top_keys=$(grep -c '^[^[:space:]#]' "$override" || true)
  if [[ -n "$indent" && "$top_keys" == 1 ]] && grep -q '^services:' "$override"; then
    cp "$override" "$override.yedek"
    printf '%scaddy:\n%s%sprofiles: [kapali]\n' "$indent" "$indent" "$indent" >>"$override"
    if docker compose config --quiet; then
      rm "$override.yedek"
      echo "$override: caddy kapatıldı."
    else
      mv "$override.yedek" "$override"
      echo "UYARI: $override otomatik düzenlenemedi; elle ekleyin (docs/SUNUCU.md)." >&2
    fi
  else
    echo "UYARI: $override otomatik düzenlenemedi; elle ekleyin (docs/SUNUCU.md)." >&2
  fi
fi
# Daha önce başlatıldıysa durdur (adıyla anılan servis profili kapalı olsa da bulunur)
docker compose rm --stop --force caddy >/dev/null 2>&1 || true

# --- 2. otomatik güncelleme ----------------------------------------------------------
when="*-*-* 08,12,16,21:15:00 Europe/Istanbul"
if ! systemd-analyze calendar "$when" >/dev/null 2>&1; then
  # eski systemd saat dilimi yazımını bilmiyor: makinenin saati İstanbul varsayılır
  when="*-*-* 08,12,16,21:15:00"
fi

cat >/etc/systemd/system/borsa-guncelle.service <<EOF
[Unit]
Description=Borsa Asistanı: yeni sürüm varsa güncelle
Wants=network-online.target
After=network-online.target docker.service

[Service]
Type=oneshot
User=$user
Environment="DIR=$dir"
ExecStart=/bin/bash "$dir/deploy/otomatik-guncelle.sh"
EOF

cat >/etc/systemd/system/borsa-guncelle.timer <<EOF
[Unit]
Description=Borsa Asistanı: günde dört kez yeni sürüm denetimi

[Timer]
OnCalendar=$when
RandomizedDelaySec=5m

[Install]
WantedBy=timers.target
EOF

# --- 3. dış izleme nabzı -------------------------------------------------------------
cat >/etc/systemd/system/borsa-nabiz.service <<EOF
[Unit]
Description=Borsa Asistanı: dış izleme servisine nabız
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
User=$user
Environment="DIR=$dir"
ExecStart=/bin/bash "$dir/deploy/nabiz.sh"
EOF

cat >/etc/systemd/system/borsa-nabiz.timer <<EOF
[Unit]
Description=Borsa Asistanı: 5 dakikada bir nabız

[Timer]
OnBootSec=3min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now borsa-guncelle.timer >/dev/null
if grep -Eq '^BORSA_NABIZ_URL=.+' .env; then
  systemctl enable --now borsa-nabiz.timer >/dev/null
  systemctl start borsa-nabiz.service
  nabiz="açık (5 dakikada bir)"
else
  systemctl disable --now borsa-nabiz.timer >/dev/null 2>&1 || true
  nabiz="kapalı (.env'de BORSA_NABIZ_URL yok)"
fi

echo
echo "Otomatik güncelleme: açık. Sonraki denetim:"
systemctl list-timers borsa-guncelle.timer --no-pager | sed -n 2p
echo "Dış izleme nabzı: $nabiz"
echo
echo "Şimdi denemek için:  sudo systemctl start borsa-guncelle.service"
echo "Sonucu görmek için:  journalctl -u borsa-guncelle.service -n 30 --no-pager"
