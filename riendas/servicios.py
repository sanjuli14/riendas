"""Servicios de systemd y radios (Wi-Fi, Bluetooth): ver cuánta RAM gastan y apagarlos.

Apagar un servicio es 'disable --now': se para ya y no vuelve a arrancar al reiniciar. Junto con él se
apagan su .socket y su .path, que si no lo vuelven a despertar en cuanto alguien lo llama (cups, por
ejemplo). Los servicios sin sección [Install] (los "static", que arranca otro) no se pueden desactivar:
para que sigan apagados al reiniciar se enmascaran ('mask'), y encenderlos los desenmascara.

Los del sistema piden contraseña (los cambia root_helper, que rechaza los imprescindibles);
los de tu sesión (systemctl --user) no.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import clean, history
from .root_helper import RADIOS as _RADIO_KINDS
from .root_helper import _sc, essential, recorded, set_units, unit_on, valid_name

# Para qué sirven los que suele valer la pena apagar en una PC con poca RAM
HINTS = {
    "bluetooth.service": "Bluetooth: apágalo si no usas auriculares, ratón o teclado Bluetooth",
    "cups.service": "Impresoras: apágalo si no imprimes",
    "cups-browsed.service": "Busca impresoras en la red: apágalo si no imprimes",
    "ModemManager.service": "Módems 3G/4G y SIM: casi nunca hace falta",
    "avahi-daemon.service": "Descubrir equipos e impresoras en la red local",
    "packagekit.service": "Actualizaciones en segundo plano (la tienda de software)",
    "fwupd.service": "Actualizar el firmware: basta con encenderlo de vez en cuando",
    "switcheroo-control.service": "Cambiar de tarjeta gráfica: solo sirve con dos GPU",
    "power-profiles-daemon.service": "Perfiles de energía (ahorro, equilibrado, rendimiento)",
    "colord.service": "Perfiles de color de pantallas e impresoras",
    "geoclue.service": "Ubicación (mapas, hora y tema automáticos)",
    "speech-dispatcher.service": "Lector de pantalla",
    "saned.service": "Escáneres",
    "kerneloops.service": "Envía informes de errores del kernel",
    "whoopsie.service": "Envía informes de errores (Ubuntu)",
    "apport.service": "Informes de errores (Ubuntu)",
    "smartmontools.service": "Vigila la salud de los discos",
    "cron.service": "Tareas programadas: muchas cosas dependen de él",
    "anacron.service": "Tareas programadas que se perdieron con la PC apagada",
    "unattended-upgrades.service": "Actualizaciones de seguridad automáticas",
    "NetworkManager.service": "La red (Wi-Fi y cable): sin él te quedas sin Internet",
    "wpa_supplicant.service": "El Wi-Fi: sin él no hay Wi-Fi",
    "snapd.service": "Snap: apágalo si no usas programas snap",
    "flatpak-system-helper.service": "Instalar programas Flatpak del sistema",
    "udisks2.service": "Montar USB y discos desde el escritorio",
    "upower.service": "Batería: el escritorio la necesita en portátiles",
    "thermald.service": "Evita que los Intel se calienten",
    "tracker-miner-fs-3.service": "Indexador de archivos de GNOME: gasta RAM y disco",
    "localsearch-3.service": "Indexador de archivos de GNOME: gasta RAM y disco",
    "evolution-data-server.service": "Calendario y contactos de GNOME",
    "evolution-source-registry.service": "Cuentas de calendario y contactos de GNOME",
    "evolution-calendar-factory.service": "Calendario de GNOME",
    "evolution-addressbook-factory.service": "Contactos de GNOME",
    "gnome-remote-desktop.service": "Escritorio remoto de GNOME",
    "baloo_file.service": "Indexador de archivos de KDE: gasta RAM y disco",
    "kdeconnectd.service": "KDE Connect (enlazar el móvil)",
    "gsd-sharing.service": "Compartir archivos y pantalla en la red (GNOME)",
    "obex.service": "Pasar archivos por Bluetooth",
}
# Apagarlos te deja sin algo que se nota: se pide confirmación
RISKY = {"NetworkManager.service", "wpa_supplicant.service", "udisks2.service", "upower.service",
         "cron.service", "unattended-upgrades.service"}


@dataclass
class Service:
    name: str
    desc: str
    active: str            # active, inactive, failed, activating…
    file_state: str        # enabled, disabled, static, masked, indirect, generated, alias…
    mem: int               # bytes ahora mismo (0 si no corre)
    user: bool

    @property
    def running(self) -> bool:
        return self.active in ("active", "activating", "reloading", "refreshing")

    @property
    def on(self) -> bool:
        """¿Encendido? Corre ahora o arranca solo al iniciar."""
        return self.running or self.file_state in ("enabled", "enabled-runtime")

    @property
    def can_toggle(self) -> bool:
        return (not essential(self.name, self.user) and valid_name(self.name)
                and self.file_state not in ("generated", "transient", "alias", "linked", "linked-runtime"))

    @property
    def hint(self) -> str:
        return HINTS.get(self.name, "")

    @property
    def risky(self) -> bool:
        return self.name in RISKY

    def state_text(self) -> str:
        if self.file_state == "masked":
            return "apagado (enmascarado)"
        boot = {"enabled": "arranca al iniciar", "enabled-runtime": "arranca al iniciar",
                "disabled": "no arranca solo", "static": "lo arranca otro", "indirect": "lo arranca otro"
                }.get(self.file_state, self.file_state)
        now = "corriendo" if self.running else ("falló" if self.active == "failed" else "parado")
        return f"{now} · {boot}"


def _run(cmd: list[str], timeout: float = 20) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _names(user: bool) -> list[str]:
    """Todos los servicios: los instalados (archivos) y los cargados ahora."""
    base = _sc(user)
    names: set[str] = set()
    r = _run(base + ["list-unit-files", "--type=service", "--no-legend", "--plain", "--no-pager"])
    for line in r.stdout.splitlines():
        parts = line.split()
        if parts and parts[0].endswith(".service") and "@." not in parts[0]:
            names.add(parts[0])
    r = _run(base + ["list-units", "--type=service", "--all", "--no-legend", "--plain", "--no-pager"])
    for line in r.stdout.splitlines():
        parts = line.split()
        if parts and parts[0].endswith(".service") and (len(parts) < 2 or parts[1] != "not-found"):
            names.add(parts[0])
    return sorted(names)


def _int(v: str) -> int:
    try:
        return int(v)
    except ValueError:      # "[not set]" o infinito
        return 0


def list_services(user: bool = False) -> list[Service]:
    """Todos los servicios, los que más RAM gastan primero."""
    names = _names(user)
    if not names:
        return []
    props = "Id,Description,ActiveState,UnitFileState,MemoryCurrent"
    out: list[Service] = []
    seen: set[str] = set()
    for i in range(0, len(names), 200):      # en tandas: una sola llamada, no una por servicio
        r = _run(_sc(user) + ["show", "-p", props, "--no-pager", "--", *names[i:i + 200]])
        for block in r.stdout.split("\n\n"):
            d = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
            # los alias (mysql.service → mariadb.service) salen repetidos; user@ es tu sesión entera
            if not d.get("Id") or d["Id"] in seen or d["Id"].startswith("user@"):
                continue
            seen.add(d["Id"])
            out.append(Service(name=d["Id"], desc=d.get("Description", ""), active=d.get("ActiveState", ""),
                               file_state=d.get("UnitFileState", "") or "-", mem=_int(d.get("MemoryCurrent", "")),
                               user=user))
    out.sort(key=lambda s: (-s.mem, not s.on, s.name.lower()))
    return out


def services_by_name(user: bool | None = None) -> dict[str, Service]:
    """Todos los servicios por nombre, leídos una sola vez. Con user=None, los del sistema y los de tu
    sesión (si un nombre está en los dos, gana el del sistema)."""
    out: dict[str, Service] = {}
    for u in ((True, False) if user is None else (user,)):
        out.update({sv.name: sv for sv in list_services(u)})
    return out


# ---------- encender y apagar ----------

USER_OFF = history.STATE_DIR / "servicios-apagados"   # los de tu sesión que apagó Riendas


def user_recorded() -> set[str]:
    try:
        return {ln.strip() for ln in USER_OFF.read_text().splitlines() if ln.strip()}
    except OSError:
        return set()


def system_recorded() -> set[str]:
    return recorded()


def user_set(name: str, on: bool) -> int:
    """Encender o apagar un servicio de tu sesión (sin contraseña), con las mismas reglas que root_helper."""
    if not valid_name(name) or essential(name, True):
        raise ValueError(f"{name}: no se puede tocar (es imprescindible para tu sesión)")
    rc = set_units(name, on, user=True)
    if unit_on(name, user=True) == on:       # según cómo quedó: puede fallar a medias (el .socket)
        names = user_recorded() - {name} if on else user_recorded() | {name}
        try:
            USER_OFF.parent.mkdir(parents=True, exist_ok=True)
            USER_OFF.write_text("".join(f"{n}\n" for n in sorted(names)))
        except OSError:
            pass
        history.record("servicio_on" if on else "servicio_off", name, source="sesión")
    return rc


def apply(changes: dict[tuple[str, bool], bool]) -> set[str]:
    """Aplica {(nombre, de_tu_sesión): encender}. Los del sistema, con una sola contraseña.
    Devuelve los nombres que NO quedaron como se pidió (vacío si todo fue bien). Se mira cómo quedó
    cada uno, no el código de salida: si cancelas la contraseña o uno falla a medias, se sabe cuál."""
    failed: set[str] = set()
    for (name, user), on in changes.items():
        if user:
            try:
                user_set(name, on)
            except ValueError:
                pass
            if unit_on(name, user=True) != on:
                failed.add(name)
    system = {name: on for (name, user), on in changes.items() if not user}
    if system:
        system_set(system)
        for name, on in system.items():
            if unit_on(name) == on:
                history.record("servicio_on" if on else "servicio_off", name, source="sistema")
            else:
                failed.add(name)
    return failed


def system_set(changes: dict[str, bool]) -> int:
    """Servicios del sistema: una sola contraseña para todos los cambios."""
    keys = []
    for name, on in changes.items():
        if not valid_name(name) or essential(name):
            raise ValueError(f"{name}: no se puede tocar (es imprescindible para el sistema)")
        keys.append(f"svc-{'on' if on else 'off'}:{name}")
    return clean.run_root(keys)


# ---------- radios ----------

RFKILL = shutil.which("rfkill") or "/usr/sbin/rfkill"
RADIOS = {k: (kind, {"wifi": "Wi-Fi", "bluetooth": "Bluetooth"}[k]) for k, kind in _RADIO_KINDS.items()}


@dataclass
class Radio:
    key: str          # wifi, bluetooth
    label: str
    present: bool
    on: bool          # ningún bloqueo
    hard: bool        # apagado por un interruptor físico o tecla de la BIOS


def radios() -> list[Radio]:
    out = []
    for key, (kind, label) in RADIOS.items():
        devs = [d for d in Path("/sys/class/rfkill").glob("rfkill*") if _read(d / "type") == kind]
        soft = any(_read(d / "soft") == "1" for d in devs)
        hard = any(_read(d / "hard") == "1" for d in devs)
        out.append(Radio(key, label, bool(devs), bool(devs) and not soft and not hard, hard))
    return out


def _read(p: Path) -> str:
    try:
        return p.read_text().strip()
    except OSError:
        return ""


def radio_set(key: str, on: bool) -> int:
    """rfkill sin contraseña (el escritorio da acceso a /dev/rfkill); si no deja, con root_helper.
    systemd-rfkill guarda el estado, así que sigue igual al reiniciar."""
    kind, label = RADIOS[key]
    if Path(RFKILL).exists():
        try:
            rc = _run([RFKILL, "unblock" if on else "block", kind], timeout=10).returncode
        except (OSError, subprocess.TimeoutExpired):
            rc = 1
    else:
        rc = 1
    if rc != 0:
        rc = clean.run_root([f"radio-{'on' if on else 'off'}:{key}"])
    if rc == 0:
        history.record("radio_on" if on else "radio_off", label)
    return rc
