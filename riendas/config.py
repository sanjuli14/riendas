"""Configuración de Riendas (~/.config/riendas/config.toml)."""
from __future__ import annotations

import copy
import os
import re
import tomllib
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "riendas"
CONFIG_FILE = CONFIG_DIR / "config.toml"

DEFAULTS: dict = {
    # Límites por defecto para "riendas ia" / "riendas run"
    "ai": {
        "mem_max": "4G",     # al pasarse, el kernel mata solo ese grupo
        "mem_high": "3G",    # a partir de aquí el grupo se frena (throttling)
        "swap_max": "0",     # sin swap: evita que la PC entera se ponga lenta
        "cpu": 200,          # % de CPU (100 = un núcleo completo)
    },
    "watch": {
        "interval": 2.0,              # segundos entre revisiones
        "min_available_percent": 8,   # emergencia si la RAM disponible baja de esto
        "emergency_action": "kill_largest",  # kill_largest | notify
        "cooldown": 10,               # segundos de espera tras una acción de emergencia
        "notify": True,
    },
    "protected": {
        # Procesos que Riendas nunca mata (además de PID 1 y tu propia terminal)
        "names": [
            "systemd", "init", "Xorg", "Xwayland", "gnome-shell", "gnome-session-binary",
            "plasmashell", "kwin_x11", "kwin_wayland", "xfwm4", "xfce4-session", "xfce4-panel",
            "cinnamon", "mate-session", "lxsession", "openbox",
            "gdm", "gdm3", "sddm", "lightdm", "login", "sshd", "dbus-daemon", "dbus-broker",
            "pipewire", "pipewire-pulse", "wireplumber", "pulseaudio", "polkitd",
            "NetworkManager", "wpa_supplicant",
            "gnome-terminal-server", "konsole", "xfce4-terminal", "tilix", "alacritty",
            "kitty", "wezterm-gui", "terminator", "mate-terminal", "xterm", "tmux: server",
            "riendas",
        ],
    },
    "rules": [],
}

_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMGT]?)i?B?\s*$", re.IGNORECASE)
_MULT = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


def parse_size(value) -> int:
    """'4G' -> bytes. Acepta int, '512M', '1.5G', '0'."""
    if isinstance(value, (int, float)):
        return int(value)
    m = _SIZE_RE.match(str(value))
    if not m:
        raise ValueError(f"Tamaño no válido: {value!r} (usa por ejemplo 512M, 2G)")
    return int(float(m.group(1)) * _MULT[m.group(2).upper()])


def human(n: int | float | None) -> str:
    if n is None:
        return "-"
    n = float(n)
    for unit in ("B", "K", "M", "G", "T"):
        if abs(n) < 1024 or unit == "T":
            if unit in ("B", "K"):
                return f"{n:.0f}{unit}"
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}T"


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(path: Path | None = None) -> dict:
    path = path or CONFIG_FILE
    if path.exists():
        with open(path, "rb") as fh:
            user = tomllib.load(fh)
        cfg = _merge(DEFAULTS, user)
        # Los nombres protegidos del usuario se suman a los de fábrica
        extra = user.get("protected", {}).get("names", [])
        cfg["protected"]["names"] = sorted(set(DEFAULTS["protected"]["names"]) | set(extra))
        return cfg
    return copy.deepcopy(DEFAULTS)
