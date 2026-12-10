#!/usr/bin/env python3
"""Ayudante con privilegios de Riendas.

Se ejecuta con pkexec/sudo y SOLO acepta acciones de una lista fija (más encender/apagar un
servicio con nombre válido que no sea imprescindible, o una radio), así que nunca corre comandos
arbitrarios como root. Solo usa la librería estándar.
"""
import fnmatch
import os
import re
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


# ---------- servicios (los usa también servicios.py, sin root, para los de tu sesión) ----------

# Sin esto la PC no arranca, no deja entrar o se queda sin escritorio: nunca se apagan.
ESSENTIAL = (
    "systemd-*", "dbus*", "getty@*", "serial-getty@*", "autovt@*", "console-*", "user@*",
    "user-runtime-dir@*", "polkit*", "display-manager*", "gdm*", "sddm*", "lightdm*", "lxdm*",
    "greetd*", "ly.service", "seatd*",
    "emergency*", "rescue*", "initrd-*", "kmod-*", "udev*", "plymouth*", "elogind*", "accounts-daemon*",
    "riendas*", "apparmor*", "cryptsetup*", "lvm2-*", "blk-availability*", "keyboard-setup*",
    "console-setup*", "setvtrgb*", "ifupdown-pre*", "networking*", "auditd*", "rtkit-daemon*",
)
# Los de tu sesión sin los que el escritorio se rompe
ESSENTIAL_USER = (
    "dbus*", "systemd-*", "org.gnome.Shell*", "gnome-session*", "org.gnome.SettingsDaemon*",
    "plasma-kwin*", "plasma-plasmashell*", "plasma-workspace*", "plasma-ksmserver*", "xdg-desktop-portal*",
    "xdg-document-portal*", "xdg-permission-store*", "at-spi-dbus-bus*", "pipewire*", "wireplumber*",
    "gvfs-*", "dconf*", "riendas*", "app-*", "session-*", "gnome-keyring*", "gnome-terminal-server*",
    "org.gnome.Ptyxis*", "org.gnome.Console*", "konsole*", "xdg-*",
)
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._:\\-]{0,200}\.service$")
SERVICES_OFF = "/var/lib/riendas/servicios-apagados"   # lo que apagó Riendas, para 'deshacer'
RADIOS = {"wifi": "wlan", "bluetooth": "bluetooth"}


def essential(name: str, user: bool = False) -> bool:
    return any(fnmatch.fnmatchcase(name, p) for p in (ESSENTIAL_USER if user else ESSENTIAL))


def valid_name(name: str) -> bool:
    return bool(NAME_RE.match(name))


def _sc(user: bool) -> list[str]:
    return ["systemctl", "--user"] if user else ["systemctl"]


def _show(unit: str, user: bool, *props: str) -> dict[str, str]:
    r = subprocess.run(_sc(user) + ["show", "-p", ",".join(props), "--", unit],
                       capture_output=True, text=True, timeout=20)
    return dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)


def _file_state(unit: str, user: bool) -> str:
    return _show(unit, user, "UnitFileState").get("UnitFileState", "")


def unit_on(name: str, user: bool = False) -> bool:
    """¿Encendido? Corre ahora o arranca solo al iniciar (lo mismo que Service.on en servicios.py)."""
    d = _show(name, user, "ActiveState", "UnitFileState")
    return (d.get("ActiveState") in ("active", "activating", "reloading", "refreshing")
            or d.get("UnitFileState") in ("enabled", "enabled-runtime"))


def _companions(name: str, user: bool) -> list[str]:
    """El .socket y el .path del servicio, si existen: si no, lo vuelven a despertar (cups, por ejemplo)."""
    stem = name[:-len(".service")]
    cands = [f"{stem}.socket", f"{stem}.path"]
    r = subprocess.run(_sc(user) + ["list-unit-files", "--no-legend", "--plain", "--no-pager", "--", *cands],
                       capture_output=True, text=True, timeout=20)
    found = {line.split()[0] for line in r.stdout.splitlines() if line.strip()}
    return [c for c in cands if c in found]


def set_units(name: str, on: bool, user: bool = False) -> int:
    """Apagar: 'disable --now' (o 'mask --now' si es static/indirect, que no se pueden desactivar),
    con su socket y su path, así no vuelve al reiniciar. Encender: 'unmask' + 'enable --now' (o 'start')."""
    # un alias (dbus-org.freedesktop.login1.service → systemd-logind) se comprueba por su nombre real
    real = _show(name, user, "Id").get("Id") or name
    if not valid_name(name) or essential(name, user) or essential(real, user):
        print(f"{name}: no se puede tocar (es imprescindible)", file=sys.stderr)
        return 2
    rc = 0
    units = [name] + _companions(name, user)
    if on:
        subprocess.call(_sc(user) + ["unmask", "--", *units], stdout=subprocess.DEVNULL)
    for u in units:
        st = _file_state(u, user)
        if on:
            cmd = ["enable", "--now"] if st in ("disabled", "enabled") else ["start"]
        else:
            cmd = ["mask", "--now"] if st in ("static", "indirect") else ["disable", "--now"]
        r = subprocess.call(_sc(user) + cmd + ["--", u])
        if r != 0 and cmd[0] == "mask":
            # el archivo está justo donde iría la máscara (servicio hecho a mano en /etc): solo pararlo
            r = subprocess.call(_sc(user) + ["stop", "--", u])
            print(f"{u}: parado, pero no se puede enmascarar y puede volver al reiniciar", file=sys.stderr)
        rc = rc or r
    return rc


def _record(name: str, off: bool) -> None:
    names = recorded()
    names = (names | {name}) if off else (names - {name})
    os.makedirs(os.path.dirname(SERVICES_OFF), exist_ok=True)
    with open(SERVICES_OFF, "w") as fh:
        fh.write(f"{MARK}\n" + "".join(f"{n}\n" for n in sorted(names)))


def recorded() -> set[str]:
    """Los servicios del sistema que apagó Riendas."""
    try:
        with open(SERVICES_OFF) as fh:
            return {ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")}
    except OSError:
        return set()


def _arg_ok(a: str) -> bool:
    if a in ACTIONS:
        return True
    kind, _, val = a.partition(":")
    if kind in ("svc-on", "svc-off"):
        return valid_name(val) and not essential(val)
    if kind in ("radio-on", "radio-off"):
        return val in RADIOS
    return False


def main(argv: list[str]) -> int:
    if os.geteuid() != 0:
        print("root_helper: hace falta ser root", file=sys.stderr)
        return 1
    bad = [a for a in argv if not _arg_ok(a)]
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
        elif a.startswith(("svc-on:", "svc-off:")):
            kind, _, name = a.partition(":")
            on = kind == "svc-on"
            r = set_units(name, on)
            # se apunta según cómo quedó, no según el código: si falló a medias (el .socket, por
            # ejemplo) pero el servicio sí se apagó, 'deshacer' tiene que saber que lo apagamos
            if r != 2 and unit_on(name) == on:
                _record(name, not on)
            rc = rc or r
        elif a.startswith(("radio-on:", "radio-off:")):
            kind, _, key = a.partition(":")
            try:
                r = subprocess.call(["rfkill", "unblock" if kind == "radio-on" else "block", RADIOS[key]])
            except FileNotFoundError:
                print("Falta rfkill (paquete util-linux / rfkill)", file=sys.stderr)
                r = 1
            rc = rc or r
        elif a == "deshacer":
            proteger(False)
            for name in sorted(recorded()):      # volver a encender lo que apagó Riendas
                set_units(name, True)
                if unit_on(name):
                    _record(name, False)
            if os.path.exists(SERVICES_OFF) and not recorded():
                os.remove(SERVICES_OFF)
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
