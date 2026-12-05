"""Acciones compartidas por la CLI, la ventana y la bandeja."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import psutil

from . import history, limits
from .config import human
from .procs import MY_USER, is_protected, kill_tree, my_ancestors, orphans, snapshot

SERVICE = "riendas-watch.service"
AUTOSTART = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "autostart" / "riendas-tray.desktop"


def panic(cfg: dict, hard: bool = False, source: str = "") -> tuple[str, list[str]]:
    """Para todos los grupos con límite. Con hard, además cierra huérfanos y el proceso más pesado."""
    stopped = []
    for s in limits.list_scopes():
        try:
            limits.stop_scope(s.unit)
            stopped.append(f"{s.unit} ({human(s.mem_current)})")
            history.record("panico", s.unit, "pánico: parado el grupo", source, freed=s.mem_current)
        except RuntimeError:
            pass
    msg = f"Parados {len(stopped)} grupos de IA" if stopped else "No había grupos de IA activos"
    if hard:
        procs = snapshot()
        anc = my_ancestors()
        cands = [p for p in procs if p.user == MY_USER
                 and not is_protected(p, cfg["protected"]["names"], anc)]
        if cands:
            v = max(cands, key=lambda p: p.rss)
            try:
                res = kill_tree(v.pid, timeout=1)
                msg += f"; cerrado {v.name} ({human(v.rss)})"
                history.record("panico", f"{v.name} ({v.pid})", "pánico fuerte: el más pesado", source,
                               freed=res.freed)
            except (psutil.Error, ValueError):
                pass
        for o in orphans(procs):
            try:
                res = kill_tree(o.pid, timeout=1)
                history.record("panico", f"{o.name} ({o.pid})", "pánico fuerte: huérfano", source,
                               freed=res.freed)
            except (psutil.Error, ValueError):
                pass
    return msg, stopped


def riendas_cmd() -> list[str]:
    """Cómo volver a invocar a Riendas (comando instalado o el módulo actual)."""
    exe = shutil.which("riendas")
    return [exe] if exe else [sys.executable, "-m", "riendas"]


# Terminales conocidas y cómo pasarles un comando
_TERMINALS = [
    ("x-terminal-emulator", ["-e"]),
    ("gnome-terminal", ["--"]),
    ("ptyxis", ["--"]),
    ("kgx", ["--"]),
    ("konsole", ["-e"]),
    ("xfce4-terminal", ["-x"]),
    ("mate-terminal", ["-x"]),
    ("tilix", ["-e"]),
    ("alacritty", ["-e"]),
    ("kitty", []),
    ("wezterm", ["start", "--"]),
    ("xterm", ["-e"]),
]


def open_ai_terminal() -> str:
    """Abre una terminal gráfica que ejecuta 'riendas ia'. Devuelve el nombre de la terminal."""
    cmd = riendas_cmd() + ["ia"]
    for name, flag in _TERMINALS:
        exe = shutil.which(name)
        if exe:
            subprocess.Popen([exe, *flag, *cmd], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return name
    raise RuntimeError("No encontré ninguna terminal gráfica instalada")


def spawn(args: list[str]) -> None:
    subprocess.Popen(riendas_cmd() + args, start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------- vigilante (servicio de usuario) ----------

def _systemctl(*args: str, timeout: float = 15) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=timeout)


def watch_installed() -> bool:
    try:
        r = _systemctl("cat", SERVICE, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def watch_active() -> bool:
    try:
        return _systemctl("is-active", SERVICE, timeout=5).stdout.strip() == "active"
    except (OSError, subprocess.TimeoutExpired):
        return False


def set_watch(on: bool) -> None:
    r = _systemctl("enable" if on else "disable", "--now", SERVICE)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "systemctl falló")


def restart_watch_if_active() -> bool:
    if watch_active():
        _systemctl("restart", SERVICE)
        return True
    return False


# ---------- bandeja al iniciar sesión ----------

def tray_autostart() -> bool:
    return AUTOSTART.exists()


def set_tray_autostart(on: bool) -> None:
    if not on:
        AUTOSTART.unlink(missing_ok=True)
        return
    AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
    exe = " ".join(riendas_cmd())
    AUTOSTART.write_text(
        "[Desktop Entry]\nType=Application\nName=Riendas (bandeja)\n"
        f"Exec={exe} tray\nIcon=io.github.sanjuli14.Riendas\n"
        "X-GNOME-Autostart-enabled=true\nNoDisplay=true\n")
