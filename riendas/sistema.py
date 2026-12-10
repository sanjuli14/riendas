"""Ajustes del sistema para PCs con poca RAM: proteger el escritorio y zram.

Proteger el escritorio: con poca RAM, lo típico es que se congele todo (hasta el ratón) antes de que
se cierre algo, porque el kernel le quita memoria también al escritorio. Con MemoryLow le decimos
que esa parte se la quite a otros primero. La protección se hereda de arriba hacia abajo, así que
hacen falta dos pasos:
  1. root, una vez: reservar RAM para user.slice (todas las sesiones de usuario).
  2. sin root: repartir esa reserva entre el escritorio (gnome-shell, kwin, plasmashell) y el audio.

zram: swap comprimida en la propia RAM (unas 3 veces). Mucho más rápida que la swap en disco.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import clean
from .config import CONFIG_DIR, human, total_ram

M = 1024 ** 2
USER_UNIT_DIR = CONFIG_DIR.parent / "systemd" / "user"
DROPIN = "50-riendas-proteger.conf"
SHELL_UNITS = ("org.gnome.Shell@wayland.service", "org.gnome.Shell@x11.service",
               "plasma-kwin_wayland.service", "plasma-kwin_x11.service", "plasma-plasmashell.service")
AUDIO_UNITS = ("pipewire.service", "pipewire-pulse.service", "wireplumber.service")
USER_SLICE_LOW = Path("/sys/fs/cgroup/user.slice/memory.low")


def _systemctl(*args: str, timeout: float = 15) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=timeout)


def shell_reserve() -> int:
    """Para el escritorio: 6 % de la RAM, entre 256 y 768 MB."""
    return int(min(max(total_ram() * 0.06, 256 * M), 768 * M))


AUDIO_RESERVE = 64 * M


def session_units() -> dict[str, int]:
    """Unidades de tu sesión que existen en este escritorio y cuánto reservar a cada una."""
    try:
        r = _systemctl("list-units", "--type=service", "--state=running", "--plain", "--no-legend",
                       "--no-pager", timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    running = {line.split()[0] for line in r.stdout.splitlines() if line.strip()}
    out = {u: shell_reserve() for u in SHELL_UNITS if u in running}
    out.update({u: AUDIO_RESERVE for u in AUDIO_UNITS if u in running})
    return out


def _cgroup_low(unit: str) -> int:
    try:
        cg = _systemctl("show", unit, "-p", "ControlGroup", "--value", timeout=5).stdout.strip()
        v = Path(f"/sys/fs/cgroup{cg}/memory.low").read_text().strip()
        return 0 if v == "max" else int(v)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0


def user_slice_low() -> int:
    try:
        v = USER_SLICE_LOW.read_text().strip()
        return 0 if v == "max" else int(v)
    except (OSError, ValueError):
        return 0


@dataclass
class ProtectStatus:
    system: int                 # reserva de user.slice (paso con root)
    units: dict[str, int]       # unidad -> reserva efectiva ahora

    @property
    def active(self) -> bool:
        return self.system > 0 and any(self.units.values())

    def text(self) -> str:
        if self.active:
            return (f"activa: {human(sum(self.units.values()))} reservados para el escritorio y el audio "
                    f"(de {human(self.system)} para tu sesión)")
        if any(self.units.values()):
            return "a medias: falta el paso de sistema (riendas proteger, pide contraseña)"
        return "desactivada"


def protect_status() -> ProtectStatus:
    units = session_units()
    return ProtectStatus(user_slice_low(), {u: _cgroup_low(u) for u in units})


def protect_user(on: bool) -> list[str]:
    """Paso sin root: reserva para cada unidad del escritorio. Persiste tras reiniciar."""
    done = []
    if on:
        units = session_units()
    else:  # quitar todas las que haya, también de escritorios que ya no usas
        units = {f.parent.name.removesuffix(".d"): 0 for f in user_leftovers()}
    for unit, size in units.items():
        d = USER_UNIT_DIR / f"{unit}.d"
        f = d / DROPIN
        if on:
            d.mkdir(parents=True, exist_ok=True)
            f.write_text(f"# Creado por riendas proteger\n[Service]\nMemoryLow={size}\n")
        elif f.exists():
            f.unlink()
        else:
            continue
        done.append(unit)
    _systemctl("daemon-reload")
    for unit in done:  # aplicarlo ya, sin esperar a reiniciar la sesión
        _systemctl("set-property", "--runtime", unit, f"MemoryLow={units[unit] if on else 0}")
    return done


def protect_system(on: bool) -> int:
    """Paso con root (pide contraseña): reserva para user.slice."""
    return clean.run_root(["proteger" if on else "desproteger"])


# ---------- zram ----------

@dataclass
class ZramStatus:
    devices: list[tuple[str, int, int]]   # (dispositivo, tamaño, usado)
    algorithm: str
    ratio: float | None                   # cuánto comprime (3.0 = ocupa la tercera parte)
    disk_swap: int                        # swap en disco/archivo

    @property
    def active(self) -> bool:
        return bool(self.devices)

    def text(self) -> str:
        if not self.active:
            return "desactivada"
        size = sum(d[1] for d in self.devices)
        used = sum(d[2] for d in self.devices)
        s = f"activa: {human(size)} ({self.algorithm}), usados {human(used)}"
        if self.ratio:
            s += f", comprime {self.ratio:.1f}×"
        return s


def zram_status() -> ZramStatus:
    devices, disk = [], 0
    try:
        for line in Path("/proc/swaps").read_text().splitlines()[1:]:
            f = line.split()
            size, used = int(f[2]) * 1024, int(f[3]) * 1024
            if "/zram" in f[0]:
                devices.append((f[0], size, used))
            else:
                disk += size
    except (OSError, ValueError, IndexError):
        pass
    algo, ratio = "", None
    if devices:
        name = Path(devices[0][0]).name
        try:
            txt = Path(f"/sys/block/{name}/comp_algorithm").read_text()
            algo = next((w.strip("[]") for w in txt.split() if w.startswith("[")), txt.strip())
            mm = Path(f"/sys/block/{name}/mm_stat").read_text().split()
            orig, compr = int(mm[0]), int(mm[1])
            ratio = orig / compr if compr else None
        except (OSError, ValueError, IndexError):
            pass
    return ZramStatus(devices, algo, ratio, disk)


def zram_is_ours() -> bool:
    """¿La zram la configuró Riendas? (si la configuraste a mano, Riendas no la quita)"""
    from .root_helper import _ours, ZRAM_CONF
    return _ours(ZRAM_CONF)


def zram_set(on: bool) -> int:
    return clean.run_root(["zram" if on else "zram-off"])


def system_leftovers() -> list[str]:
    """Lo que Riendas dejó configurado en el sistema (para deshacerlo antes de desinstalar)."""
    from .root_helper import MARK, PROTECT_DROPIN, ZRAM_CONF, ZRAM_SYSCTL
    out = []
    for path, what in ((PROTECT_DROPIN, "protección del escritorio"), (ZRAM_CONF, "zram"),
                       (ZRAM_SYSCTL, "ajustes de swap para zram")):
        try:
            if MARK in Path(path).read_text():
                out.append(what)
        except OSError:
            pass
    from .servicios import system_recorded
    if system_recorded():
        out.append(f"volver a encender los servicios que apagaste ({', '.join(sorted(system_recorded()))})")
    return out


def user_leftovers() -> list[Path]:
    """Reservas de memoria que Riendas puso en servicios de tu sesión."""
    return sorted(USER_UNIT_DIR.glob(f"*.d/{DROPIN}"))


def low_ram() -> bool:
    """¿Es una PC con poca RAM (8 GB o menos)? Para recomendar estos ajustes."""
    return total_ram() <= 8.5 * 1024 ** 3
