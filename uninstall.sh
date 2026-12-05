#!/usr/bin/env bash
# Desinstala Riendas (deja tu configuración salvo que pases --todo)
set -u
# Primero deshacer lo que Riendas configuró (envoltorio, protección, zram...), mientras sigue instalado
if [[ -x "$HOME/.local/bin/riendas" ]]; then
  if [[ "${1:-}" == "--todo" ]]; then "$HOME/.local/bin/riendas" desinstalar -y --todo
  else "$HOME/.local/bin/riendas" desinstalar -y; fi
fi
systemctl --user disable --now riendas-watch.service 2>/dev/null
rm -f "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/riendas-watch.service"
systemctl --user daemon-reload 2>/dev/null
rm -f "$HOME/.local/bin/riendas"
rm -rf "$HOME/.local/share/riendas"
rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/applications/io.github.sanjuli14.Riendas.desktop"
rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps/io.github.sanjuli14.Riendas.svg"
rm -f "${XDG_CONFIG_HOME:-$HOME/.config}/autostart/riendas-tray.desktop"
if [[ "${1:-}" == "--todo" ]]; then
  rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/riendas"
fi
echo "Riendas desinstalado."
echo "La delegación de cgroups (/etc/systemd/system/user@.service.d/delegate.conf) se deja;"
echo "bórrala con sudo si ya no la quieres."
