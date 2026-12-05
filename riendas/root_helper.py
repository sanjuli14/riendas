#!/usr/bin/env python3
"""Ayudante con privilegios de Riendas.

Se ejecuta con pkexec/sudo y SOLO acepta acciones de una lista fija,
así que nunca corre comandos arbitrarios como root. Solo usa la librería estándar.
"""
import os
import subprocess
import sys

ACTIONS = {
    "apt": [["apt-get", "clean"]],
    "journal": [["journalctl", "--vacuum-size=200M"]],
    "swap": "swap",
    "drop": "drop",
    "proteger": "proteger",          # reservar RAM para tu sesión (user.slice)
    "desproteger": "desproteger",
    "zram": "zram",                  # swap comprimida en RAM
    "zram-off": "zram-off",
    "deshacer": "deshacer",          # quitar todo lo de sistema que creó Riendas (antes de desinstalar)
}

MARK = "# Creado por riendas"
ZRAM_CONF = "/etc/systemd/zram-generator.conf"
ZRAM_SYSCTL = "/etc/sysctl.d/90-riendas-zram.conf"
ZRAM_GENERATOR = "/usr/lib/systemd/system-generators/zram-generator"
PROTECT_DROPIN = "/etc/systemd/system/user.slice.d/50-riendas-proteger.conf"
M = 1024 ** 2


def _ours(path: str) -> bool:
    """¿Lo creó Riendas? (los archivos configurados a mano no se tocan)"""
    try:
        with open(path) as fh:
            return MARK in fh.read()
    except OSError:
        return False


def total_ram() -> int:
    with open("/proc/meminfo") as fh:
        for line in fh:
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    return 4096 * M


def session_reserve() -> int:
    """RAM que el kernel no le quita a tu sesión (escritorio, audio) mientras haya otra cosa que quitar:
    15 % de la RAM, entre 768 MB y 2 GB."""
    return int(min(max(total_ram() * 0.15, 768 * M), 2048 * M))


def proteger(on: bool) -> int:
    """Un archivo propio y marcado (no 'set-property', que deja archivos sin dueño): así desinstalar
    puede borrarlo sabiendo que es nuestro."""
    if on:
        os.makedirs(os.path.dirname(PROTECT_DROPIN), exist_ok=True)
        with open(PROTECT_DROPIN, "w") as fh:
            fh.write(f"{MARK}. Para quitarlo: riendas proteger --quitar\n[Slice]\nMemoryLow={session_reserve()}\n")
    elif os.path.exists(PROTECT_DROPIN):
        os.remove(PROTECT_DROPIN)
    subprocess.call(["systemctl", "daemon-reload"])
    # aplicarlo ya (el archivo vale desde el próximo arranque)
    value = str(session_reserve()) if on else "0"
    return subprocess.call(["systemctl", "set-property", "--runtime", "user.slice", f"MemoryLow={value}"])


def zram_on() -> int:
    if not os.path.exists(ZRAM_GENERATOR):
        rc = subprocess.call(["apt-get", "install", "-y", "systemd-zram-generator"],
                             env=dict(os.environ, DEBIAN_FRONTEND="noninteractive"))
        if rc != 0:
            print("No se pudo instalar systemd-zram-generator (¿sin internet?)", file=sys.stderr)
            return rc
        # instalado por Riendas: que 'apt autoremove' lo quite si ya nadie lo necesita
        subprocess.call(["apt-mark", "auto", "systemd-zram-generator"], stdout=subprocess.DEVNULL)
    if os.path.exists(ZRAM_CONF) and not _ours(ZRAM_CONF):
        print(f"Ya tienes {ZRAM_CONF} configurado a mano: no lo toco.")
    else:
        with open(ZRAM_CONF, "w") as fh:
            fh.write(f"{MARK}. Para quitarlo: riendas zram --quitar\n"
                     "[zram0]\nzram-size = min(ram / 2, 8192)\ncompression-algorithm = zstd\n"
                     "swap-priority = 100\n")
    with open(ZRAM_SYSCTL, "w") as fh:
        # con swap en RAM conviene usarla antes y leerla de a una página
        fh.write(f"{MARK}\nvm.swappiness = 100\nvm.page-cluster = 0\n")
    subprocess.call(["sysctl", "-q", "-p", ZRAM_SYSCTL])
    subprocess.call(["systemctl", "daemon-reload"])
    return subprocess.call(["systemctl", "restart", "systemd-zram-setup@zram0.service"])


def zram_off() -> int:
    rc = 0
    if _ours(ZRAM_CONF):
        # devolver lo que haya en zram a la RAM puede fallar si no cabe: entonces no se borra nada
        rc = subprocess.call(["systemctl", "stop", "systemd-zram-setup@zram0.service"])
        if rc != 0:
            print("No se pudo apagar zram (¿no cabe su contenido en la RAM libre?). Cierra algo y repite.",
                  file=sys.stderr)
            return rc
        os.remove(ZRAM_CONF)
        subprocess.call(["systemctl", "daemon-reload"])
    if os.path.exists(ZRAM_SYSCTL):
        os.remove(ZRAM_SYSCTL)
        subprocess.call(["sysctl", "-q", "vm.swappiness=60", "vm.page-cluster=3"])
    return rc


def main(argv: list[str]) -> int:
    if os.geteuid() != 0:
        print("root_helper: hace falta ser root", file=sys.stderr)
        return 1
    bad = [a for a in argv if a not in ACTIONS]
    if bad or not argv:
        print(f"root_helper: acción no permitida: {bad or '(ninguna)'}", file=sys.stderr)
        return 2
    rc = 0
    for a in argv:
        print(f"==> {a}", flush=True)
        if a == "drop":
            os.sync()
            with open("/proc/sys/vm/drop_caches", "w") as fh:
                fh.write("3\n")
        elif a in ("proteger", "desproteger"):
            rc = rc or proteger(a == "proteger")
        elif a == "zram":
            rc = rc or zram_on()
        elif a == "zram-off":
            rc = rc or zram_off()
        elif a == "deshacer":
            proteger(False)
            rc = rc or zram_off()
        elif a == "swap":
            r = subprocess.call(["swapoff", "-a"])
            subprocess.call(["swapon", "-a"])  # siempre se vuelve a activar
            rc = rc or r
        else:
            for cmd in ACTIONS[a]:
                rc = rc or subprocess.call(cmd)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
