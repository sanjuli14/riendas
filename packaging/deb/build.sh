#!/usr/bin/env bash
# Construye dist/riendas_<versión>_all.deb sin dependencias raras (solo dpkg-deb).
# Uso: packaging/deb/build.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
HERE="$ROOT/packaging/deb"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/riendas/__init__.py")"
[[ -n "$VERSION" ]] || { echo "No pude leer la versión de riendas/__init__.py"; exit 1; }

PKG="riendas_${VERSION}_all"
STAGE="$ROOT/build/$PKG"
rm -rf "$STAGE"
mkdir -p "$STAGE/DEBIAN" \
         "$STAGE/usr/bin" \
         "$STAGE/usr/lib/python3/dist-packages" \
         "$STAGE/usr/lib/systemd/user" \
         "$STAGE/usr/lib/systemd/system/user@.service.d" \
         "$STAGE/usr/share/doc/riendas" \
         "$STAGE/usr/share/applications" \
         "$STAGE/usr/share/icons/hicolor/scalable/apps"

# Código (puro Python, sirve para cualquier python3 >= 3.11 del sistema)
cp -r "$ROOT/riendas" "$STAGE/usr/lib/python3/dist-packages/"
find "$STAGE" -name '__pycache__' -prune -exec rm -rf {} +

cat > "$STAGE/usr/bin/riendas" <<'PY'
#!/usr/bin/python3
import sys
from riendas.cli import main
sys.exit(main())
PY
chmod 755 "$STAGE/usr/bin/riendas"

# Servicio de usuario (apunta a /usr/bin en vez de ~/.local/bin)
sed 's#%h/.local/bin/riendas#/usr/bin/riendas#' "$ROOT/riendas-watch.service" \
  > "$STAGE/usr/lib/systemd/user/riendas-watch.service"

# Delegar memoria/CPU/IO a los usuarios (systemd >= 252 ya delega memory/cpu/pids;
# esto lo garantiza en todos y añade io). Al desinstalar, dpkg lo quita solo.
printf '[Service]\nDelegate=cpu memory pids io\n' \
  > "$STAGE/usr/lib/systemd/system/user@.service.d/riendas-delegate.conf"

cp "$ROOT/packaging/io.github.sanjuli14.Riendas.desktop" "$STAGE/usr/share/applications/"
cp "$ROOT/riendas/data/io.github.sanjuli14.Riendas.svg" "$STAGE/usr/share/icons/hicolor/scalable/apps/"
cp "$ROOT/README.md" "$STAGE/usr/share/doc/riendas/README.md"
cp "$HERE/copyright" "$STAGE/usr/share/doc/riendas/copyright"

sed "s/@VERSION@/$VERSION/" "$HERE/control" > "$STAGE/DEBIAN/control"
echo "Installed-Size: $(du -sk --exclude=DEBIAN "$STAGE" | cut -f1)" >> "$STAGE/DEBIAN/control"
install -m 755 "$HERE/postinst" "$HERE/prerm" "$HERE/postrm" "$STAGE/DEBIAN/"

# Permisos limpios
find "$STAGE" -type d -exec chmod 755 {} +
find "$STAGE/usr" -type f ! -path "$STAGE/usr/bin/*" -exec chmod 644 {} +

mkdir -p "$ROOT/dist"
dpkg-deb --root-owner-group -Zxz --build "$STAGE" "$ROOT/dist/$PKG.deb" >/dev/null
echo "$ROOT/dist/$PKG.deb"
