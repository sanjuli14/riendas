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
        # Tamaños en % de la RAM total: así sirven igual en una PC de 4 GB que en una de 32 GB
        "mem_max": "35%",    # al pasarse, el kernel mata solo ese grupo
        "mem_high": "30%",   # a partir de aquí el grupo se frena (throttling)
        "swap_max": "0",     # sin swap: evita que la PC entera se ponga lenta
        "cpu": "auto",       # auto = según tus núcleos; o un % fijo (100 = un núcleo); 0 = sin tope
        "tasks": 4096,       # máximo de procesos/hilos: frena scripts desbocados y fork bombs
    },
    # Perfiles para "riendas ia --perfil X" / "riendas run --perfil X" (se suman a [ai])
    "perfiles": {
        "ligero": {"mem_max": "20%", "mem_high": "17%", "swap_max": "0", "tasks": 1024},
        "normal": {},  # = los valores de [ai]
        "pesado": {"mem_max": "55%", "mem_high": "47%", "swap_max": "1G", "tasks": 8192},
    },
    "watch": {
        "interval": 2.0,              # segundos entre revisiones cuando la RAM escasea
        "interval_idle": 6.0,         # ...y cuando sobra (gasta menos CPU en PCs lentas)
        "busy_below_percent": 30,     # por debajo de este % de RAM disponible, revisa cada 'interval'
        "min_available_percent": 8,   # emergencia si la RAM disponible baja de esto
        "emergency_action": "kill_largest",  # kill_largest | notify
        "cooldown": 10,               # segundos de espera tras una acción de emergencia
        "notify": True,
        "ask_timeout": 60,            # segundos que espera la notificación con botones (acción "ask")
        "leak_minutes": 10,           # avisar si un proceso crece sin parar estos minutos (0 = no)
        "leak_growth": "10%",         # ...y en ese tiempo creció al menos esto (% de la RAM total)
        "leak_min_rss": "5%",         # no vigilar fugas en procesos más pequeños
        "orphan_minutes": 0,          # cerrar servidores de desarrollo huérfanos tras X minutos (0 = no)
        "group_interval": 10,         # cada cuánto meter en su grupo los procesos nuevos (grupos con auto)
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
    # Grupos de trabajo: varios programas que comparten un límite conjunto (un slice de systemd)
    # [grupos.trabajo]
    # procesos = ["code", "re:android-studio", "claude", "firefox-esr"]
    # abrir = ["android-studio", "code"]     # (opcional) qué lanzar con "riendas grupo abrir"
    # mem_max = "70%"   mem_high = "60%"   tasks = 0   auto = true   (sin cpu: un tope da tirones)
    "grupos": {},
    # Comandos de IA que arrancan siempre limitados (riendas envolver)
    "wrap": {"commands": ["claude", "aider", "codex", "gemini"], "profile": "normal"},
}

_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMGT]?)i?B?\s*$", re.IGNORECASE)
_PCT_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*%\s*$")
_MULT = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


def total_ram() -> int:
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 8 * 1024**3


def is_pct(value) -> bool:
    return isinstance(value, str) and bool(_PCT_RE.match(value))


def parse_size(value) -> int:
    """'4G' -> bytes. Acepta int, '512M', '1.5G', '0', y '35%' (de la RAM total de esta PC)."""
    if isinstance(value, (int, float)):
        return int(value)
    p = _PCT_RE.match(str(value))
    if p:
        pct = float(p.group(1))
        if pct > 100:
            raise ValueError(f"Porcentaje no válido: {value!r} (como mucho 100%)")
        return int(total_ram() * pct / 100)
    m = _SIZE_RE.match(str(value))
    if not m:
        raise ValueError(f"Tamaño no válido: {value!r} (usa por ejemplo 512M, 2G o 35%)")
    return int(float(m.group(1)) * _MULT[m.group(2).upper()])


def size_text(value) -> str:
    """Para mostrar: '35%' -> '35% (5.4G)'; '2G' -> '2G'."""
    if value in (None, ""):
        return "-"
    if isinstance(value, int):
        return human(value)
    return f"{value} ({human(parse_size(value))})" if is_pct(value) else str(value)


def scaled(value, factor: float) -> str:
    """Una fracción de un tamaño, en la misma forma: ('70%', .85) -> '59.5%'; ('12G', .85) -> '10.2G'."""
    if is_pct(value):
        return f"{round(float(str(value).strip().rstrip('%')) * factor, 1):g}%"
    return human(int(parse_size(value) * factor)).replace(".0", "")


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


LIMIT_KEYS = ("mem_max", "mem_high", "swap_max", "cpu", "tasks")


def profile(cfg: dict, name: str | None) -> dict:
    """Límites de [ai] con el perfil indicado encima."""
    base = {k: cfg["ai"].get(k) for k in LIMIT_KEYS}
    if not name:
        return base
    profs = cfg.get("perfiles", {})
    if name not in profs:
        raise ValueError(f"No existe el perfil '{name}'. Disponibles: {', '.join(profs) or 'ninguno'}")
    return {**base, **{k: v for k, v in profs[name].items() if k in LIMIT_KEYS}}
