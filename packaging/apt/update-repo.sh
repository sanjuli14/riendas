#!/usr/bin/env bash
# Añade un .deb al repositorio APT y vuelve a generar y firmar sus índices.
#
#   packaging/apt/update-repo.sh <carpeta-del-repo> [paquete.deb ...]
#
# Necesita apt-ftparchive (apt-utils) y gpg con la clave de firma importada.
# La clave se elige con APT_SIGNING_KEY (huella o correo); si no, la primera clave secreta.
#
# Estructura que deja (la sirve GitHub Pages tal cual):
#   pool/main/r/riendas/riendas_X_all.deb       todas las versiones publicadas
#   dists/stable/main/binary-<arq>/Packages(.gz)
#   dists/stable/{Release,InRelease,Release.gpg}
#   riendas.gpg / riendas.asc                   clave pública para los usuarios
set -euo pipefail

REPO="${1:?Uso: update-repo.sh <carpeta-del-repo> [paquete.deb ...]}"
shift
HERE="$(cd "$(dirname "$0")" && pwd)"
SUITE=stable
COMPONENT=main
# El paquete es "all", pero apt busca el índice de su propia arquitectura: se publica en todas
ARCHES="all amd64 arm64 armhf i386"

mkdir -p "$REPO/pool/$COMPONENT/r/riendas"
for deb in "$@"; do
  name="$(dpkg-deb -f "$deb" Package)_$(dpkg-deb -f "$deb" Version)_$(dpkg-deb -f "$deb" Architecture).deb"
  cp "$deb" "$REPO/pool/$COMPONENT/r/riendas/$name"
  echo "añadido: $name"
done

KEY="${APT_SIGNING_KEY:-$(gpg --batch --list-secret-keys --with-colons | awk -F: '/^fpr:/ {print $10; exit}')}"
[[ -n "$KEY" ]] || { echo "No hay clave de firma en gpg (importa la secreta o define APT_SIGNING_KEY)" >&2; exit 1; }

cd "$REPO"
for arch in $ARCHES; do
  dir="dists/$SUITE/$COMPONENT/binary-$arch"
  mkdir -p "$dir"
  apt-ftparchive packages "pool/$COMPONENT" > "$dir/Packages"
  gzip -9nkf "$dir/Packages"
done

# Release con las sumas de los índices (se genera fuera y luego se mueve: si no, se incluiría a sí mismo)
tmp="$(mktemp)"
(cd "dists/$SUITE" && apt-ftparchive \
  -o APT::FTPArchive::Release::Origin="Riendas" \
  -o APT::FTPArchive::Release::Label="Riendas" \
  -o APT::FTPArchive::Release::Suite="$SUITE" \
  -o APT::FTPArchive::Release::Codename="$SUITE" \
  -o APT::FTPArchive::Release::Architectures="$ARCHES" \
  -o APT::FTPArchive::Release::Components="$COMPONENT" \
  -o APT::FTPArchive::Release::Description="Riendas: controla la RAM de tus programas" \
  release .) > "$tmp"
mv "$tmp" "dists/$SUITE/Release"
chmod 644 "dists/$SUITE/Release"

gpg --batch --yes --local-user "$KEY" --digest-algo SHA512 --clearsign \
    -o "dists/$SUITE/InRelease" "dists/$SUITE/Release"
gpg --batch --yes --local-user "$KEY" --digest-algo SHA512 --armor --detach-sign \
    -o "dists/$SUITE/Release.gpg" "dists/$SUITE/Release"
gpg --batch --yes --export "$KEY" > riendas.gpg
gpg --batch --yes --armor --export "$KEY" > riendas.asc

# Página con las instrucciones y archivo para GitHub Pages
cp "$HERE/index.html" index.html
cp "$HERE/riendas.sources" riendas.sources
touch .nojekyll
echo "Repositorio listo en $REPO ($(ls pool/$COMPONENT/r/riendas | wc -l) paquetes)"
