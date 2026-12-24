#!/usr/bin/env bash
# Instala o sandbox da ADR-026 na Pi. Rode uma vez, com sudo, a partir do checkout:
#   sudo infra/install_sandbox.sh <usuario-do-gateway> [--browser]
# Cria o usuário sem login, as pastas, o resolv.conf próprio (o da Pi aponta para o
# roteador, que fica bloqueado), o wrapper com o socket do systemd e o harness de
# coding (venv do root com Ruff, mypy, pytest e o neoson-core do checkout, mais o
# pyproject com os padrões do projeto). Com --browser,
# instala também o Chromium do sistema e o Playwright num venv do root, só leitura
# para o sandbox. Pode rodar de novo para atualizar.
set -euo pipefail

OWNER="${1:?uso: sudo infra/install_sandbox.sh <usuario-do-gateway>}"
if ! [[ "$OWNER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]]; then
  echo "usuário inválido" >&2
  exit 64
fi
BROWSER="${2:-}"
if [ -n "$BROWSER" ] && [ "$BROWSER" != "--browser" ]; then
  echo "opção inválida: $BROWSER" >&2
  exit 64
fi
if [ "$(id -u)" -ne 0 ]; then
  echo "rode com sudo" >&2
  exit 77
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
id neoson-sandbox >/dev/null 2>&1 || useradd --system --user-group \
  --home-dir /var/lib/neoson-sandbox --no-create-home --shell /usr/sbin/nologin \
  neoson-sandbox

install -d -m 0755 -o root -g root /var/lib/neoson-sandbox
# Só atravessa: cada sessão tem a própria pasta, do usuário do sandbox, 0700.
install -d -m 0711 -o root -g root /var/lib/neoson-sandbox/ws
install -d -m 0755 -o root -g root /etc/neoson-sandbox
printf 'nameserver 1.1.1.1\nnameserver 9.9.9.9\n' > /etc/neoson-sandbox/resolv.conf
chmod 0644 /etc/neoson-sandbox/resolv.conf
install -m 0755 -o root -g root "$HERE/sandbox_run.py" /usr/local/bin/neoson-sandbox-run

apt-get install -y --no-install-recommends python3-venv
LIB=/usr/local/lib/neoson-sandbox
install -d -m 0755 -o root -g root "$LIB" "$LIB/coding"
install -m 0644 -o root -g root "$HERE/coding/pyproject.toml" "$LIB/coding/pyproject.toml"
CODING=/opt/neoson-sandbox/coding
[ -x "$CODING/bin/python" ] || python3 -m venv "$CODING"
# Rode de novo depois de um deploy que mude o neoson-core, para o mypy ver a versão nova.
"$CODING/bin/pip" install --quiet --upgrade ruff mypy pytest \
  "$HERE/../packages/neoson-contracts" "$HERE/../packages/neoson-core"

if [ "$BROWSER" = "--browser" ]; then
  apt-get install -y --no-install-recommends chromium fonts-liberation
  [ -x /opt/neoson-sandbox/venv/bin/python ] || python3 -m venv /opt/neoson-sandbox/venv
  /opt/neoson-sandbox/venv/bin/pip install --quiet --upgrade 'playwright>=1.49,<2'
  install -m 0644 -o root -g root "$HERE/sandbox_browser.py" "$LIB/browser.py"
fi

# O gateway roda com NoNewPrivileges e não pode usar sudo: fala com o wrapper por um
# socket que só o grupo primário do dono abre.
GROUP="$(id -gn "$OWNER")"
sed "s/@GROUP@/$GROUP/" "$HERE/neoson-sandbox.socket" > /etc/systemd/system/neoson-sandbox.socket
install -m 0644 -o root -g root "$HERE/neoson-sandbox@.service" /etc/systemd/system/
chmod 0644 /etc/systemd/system/neoson-sandbox.socket
rm -f /etc/sudoers.d/neoson-sandbox  # regra da versão com sudo
systemctl daemon-reload
systemctl enable --now neoson-sandbox.socket
systemctl restart neoson-sandbox.socket
echo "sandbox instalado para $OWNER (socket /run/neoson-sandbox.sock, grupo $GROUP)"
