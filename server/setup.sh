#!/bin/bash
# Turns a new Ubuntu 24.04 server into a private Offcut server, with HTTPS and a password.
# Run make-setup.bat to fill in the password, then use the result as the server's cloud-init script.
set -euo pipefail
exec > >(tee -a /var/log/offcut-setup.log) 2>&1

PASSWORD_HASH='__PASSWORD_HASH__'
SOURCE="${OFFCUT_SOURCE:-https://github.com/jawsawn/offcut}"
HOME_DIR=/opt/offcut
export DEBIAN_FRONTEND=noninteractive HOME=/root

[[ "$PASSWORD_HASH" == '$2'* ]] || { echo "No password set. Run make-setup.bat first."; exit 1; }

echo "== Memory"
if (( $(awk '/MemTotal/ {print $2}' /proc/meminfo) < 2000000 )) && ! swapon --show | grep -q .; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo "/swapfile none swap sw 0 0" >> /etc/fstab
fi

echo "== Packages"
apt-get -o DPkg::Lock::Timeout=600 update -q
apt-get -o DPkg::Lock::Timeout=600 install -yq git python3-venv caddy curl

echo "== Offcut"
id offcut &>/dev/null || useradd --system --home-dir "$HOME_DIR/cache" --shell /usr/sbin/nologin offcut
[[ -d "$HOME_DIR" ]] || git clone -q --depth 1 "$SOURCE" "$HOME_DIR"
python3 -m venv "$HOME_DIR/.venv"
"$HOME_DIR/.venv/bin/pip" install -q --disable-pip-version-check -r "$HOME_DIR/requirements.txt" deno
install -d -o offcut -g offcut "$HOME_DIR/cache"

# With no domain name of its own, the server uses sslip.io, where 1-2-3-4.sslip.io leads to 1.2.3.4.
ADDRESS="${OFFCUT_ADDRESS:-$(curl -4fsS --retry 5 https://checkip.amazonaws.com | tr . -).sslip.io}"

cat > /etc/systemd/system/offcut.service <<UNIT
[Unit]
Description=Offcut
After=network-online.target
Wants=network-online.target

[Service]
User=offcut
WorkingDirectory=$HOME_DIR
Environment=OFFCUT_SITE=$ADDRESS HOME=$HOME_DIR/cache PYTHONDONTWRITEBYTECODE=1
Environment=PATH=$HOME_DIR/.venv/bin:/usr/bin:/bin
ExecStart=$HOME_DIR/.venv/bin/python app.py
Restart=always
RestartSec=3
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=$HOME_DIR/cache
ProtectHome=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
UNIT

# Every night: get the latest downloader, then restart, which also clears videos older than a day.
cat > /etc/systemd/system/offcut-update.service <<UNIT
[Unit]
Description=Update Offcut's downloader

[Service]
Type=oneshot
ExecStart=-$HOME_DIR/.venv/bin/pip install -q -U --disable-pip-version-check "yt-dlp[default]"
ExecStart=/usr/bin/systemctl restart offcut
UNIT
cat > /etc/systemd/system/offcut-update.timer <<UNIT
[Timer]
OnCalendar=*-*-* 09:00
RandomizedDelaySec=1h

[Install]
WantedBy=timers.target
UNIT

echo "== HTTPS and password"
cat > /etc/caddy/Caddyfile <<CADDY
$ADDRESS {
	${OFFCUT_TLS:+tls $OFFCUT_TLS}
	basicauth {
		offcut $PASSWORD_HASH
	}
	reverse_proxy 127.0.0.1:5077
}
CADDY
chown root:caddy /etc/caddy/Caddyfile
chmod 640 /etc/caddy/Caddyfile

# Oracle's Ubuntu closes every port except SSH.
if iptables -S INPUT | grep -q REJECT; then
  iptables -I INPUT -p tcp -m multiport --dports 80,443 -j ACCEPT
  if command -v netfilter-persistent >/dev/null; then netfilter-persistent save; fi
fi

systemctl daemon-reload
systemctl enable --now offcut offcut-update.timer caddy
systemctl restart caddy
echo "== Done: https://$ADDRESS  (user name: offcut)"
