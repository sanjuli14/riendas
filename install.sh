#!/usr/bin/env bash
# Instalador de Riendas desde el código, para Debian 12+ (y derivadas). Alternativa: el .deb de los releases
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="$HOME/.local/share/riendas"
VENV="$PREFIX/venv"
BIN="$HOME/.local/bin"
CFG="${XDG_CONFIG_HOME:-$HOME/.config}/riendas"
UNITDIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

say()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m  %s\n' "$*"; }
ask()  { local r; read -rp "$1 [s/N] " r; [[ "$r" =~ ^[sSyY] ]]; }

if [[ $EUID -eq 0 ]]; then
  echo "Ejecútalo como tu usuario normal (pedirá sudo cuando haga falta)."; exit 1
fi

# 1) Paquetes del sistema
say "Instalando dependencias del sistema (pide sudo)"
PK=pkexec
apt-cache show pkexec >/dev/null 2>&1 || PK=policykit-1
sudo apt-get update -qq || warn "apt-get update falló; sigo con lo que haya"
sudo apt-get install -y python3 python3-venv python3-pip python3-psutil python3-setuptools libnotify-bin "$PK"
# Interfaz gráfica y bandeja (opcionales: si fallan, sigue funcionando la terminal)
sudo apt-get install -y python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 \
  || warn "No pude instalar GTK/libadwaita; la ventana y la bandeja quedarán desactivadas"

PYV=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)' || {
  echo "Hace falta Python 3.11+ (tienes $PYV). Usa Debian 12 o superior."; exit 1; }

# 2) Entorno virtual (usa el psutil de apt si pip no tiene internet)
say "Creando entorno en $VENV"
mkdir -p "$PREFIX" "$BIN"
python3 -m venv --system-site-packages "$VENV"
"$VENV/bin/pip" install -q --upgrade pip 2>/dev/null || true
if "$VENV/bin/pip" install -q "$SRC[tui]"; then
  say "Riendas instalado con interfaz interactiva"
else
  warn "No se pudo descargar 'textual' (¿sin internet / PyPI bloqueado?)."
  warn "Instalo solo la versión de comandos; la interfaz quedará desactivada."
  "$VENV/bin/pip" install -q --no-deps --no-build-isolation "$SRC" || {
    echo "Falló la instalación."; exit 1; }
fi
ln -sf "$VENV/bin/riendas" "$BIN/riendas"

# Entrada en el menú de aplicaciones e ícono
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICONS="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
mkdir -p "$APPS" "$ICONS"
sed "s#^Exec=riendas#Exec=$BIN/riendas#" \
  "$SRC/packaging/io.github.sanjuli14.Riendas.desktop" > "$APPS/io.github.sanjuli14.Riendas.desktop"
cp "$SRC/riendas/data/io.github.sanjuli14.Riendas.svg" "$ICONS/"
update-desktop-database -q "$APPS" 2>/dev/null || true

# 3) Configuración
mkdir -p "$CFG"
if [[ ! -f "$CFG/config.toml" ]]; then
  cp "$SRC/riendas/config.example.toml" "$CFG/config.toml"
  say "Configuración creada en $CFG/config.toml"
else
  say "Mantengo tu configuración existente ($CFG/config.toml)"
fi

# 4) Delegar memoria/CPU a tu usuario (necesario para limitar RAM sin root)
CTRL="/sys/fs/cgroup/user.slice/user-$(id -u).slice/user@$(id -u).service/cgroup.controllers"
if [[ -r "$CTRL" ]] && grep -qw memory "$CTRL" && grep -qw cpu "$CTRL"; then
  say "Límites de memoria y CPU disponibles para tu usuario"
else
  warn "Tu usuario no puede limitar memoria/CPU todavía."
  if ask "¿Activo la delegación de cgroups (crea un archivo en /etc/systemd)?"; then
    sudo mkdir -p /etc/systemd/system/user@.service.d
    printf '[Service]\nDelegate=cpu memory pids io\n' | \
      sudo tee /etc/systemd/system/user@.service.d/delegate.conf >/dev/null
    sudo systemctl daemon-reload
    warn "Hecho. CIERRA SESIÓN y vuelve a entrar para que tenga efecto."
  fi
fi

# 5) Vigilante como servicio de usuario
mkdir -p "$UNITDIR"
cp "$SRC/riendas-watch.service" "$UNITDIR/"
systemctl --user daemon-reload 2>/dev/null || true
if ask "¿Activar el vigilante automático al iniciar sesión (recomendado)?"; then
  systemctl --user enable --now riendas-watch.service && \
    say "Vigilante activo. Ver registro: journalctl --user -u riendas-watch -f"
else
  say "Puedes activarlo luego: systemctl --user enable --now riendas-watch"
fi

case ":$PATH:" in
  *":$BIN:"*) ;;
  *) warn "$BIN no está en tu PATH. Añade a ~/.bashrc:  export PATH=\"\$HOME/.local/bin:\$PATH\"";;
esac

echo
say "Listo. Prueba:  riendas doctor    y luego    riendas gui   (o Riendas en el menú)"
