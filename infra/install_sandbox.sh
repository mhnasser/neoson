#!/usr/bin/env bash
# Instala o sandbox da ADR-026 na Pi. Rode uma vez, com sudo, a partir do checkout:
#   sudo infra/install_sandbox.sh <usuario-do-gateway> [--browser]
# Cria o usuário sem login, as pastas, o resolv.conf próprio (o da Pi aponta para o
# roteador, que fica bloqueado), o wrapper e a única regra do sudoers. Com --browser,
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

if [ "$BROWSER" = "--browser" ]; then
  apt-get install -y --no-install-recommends chromium fonts-liberation python3-venv
  [ -x /opt/neoson-sandbox/venv/bin/python ] || python3 -m venv /opt/neoson-sandbox/venv
  /opt/neoson-sandbox/venv/bin/pip install --quiet --upgrade 'playwright>=1.49,<2'
  install -d -m 0755 -o root -g root /usr/local/lib/neoson-sandbox
  install -m 0644 -o root -g root "$HERE/sandbox_browser.py" \
    /usr/local/lib/neoson-sandbox/browser.py
fi

RULE="$(mktemp)"
trap 'rm -f "$RULE"' EXIT
BIN=/usr/local/bin/neoson-sandbox-run
printf '%s ALL=(root) NOPASSWD: %s run, %s freeze, %s thaw, %s clean\n' \
  "$OWNER" "$BIN" "$BIN" "$BIN" "$BIN" > "$RULE"
visudo -cf "$RULE"
install -m 0440 -o root -g root "$RULE" /etc/sudoers.d/neoson-sandbox
echo "sandbox instalado para $OWNER"
