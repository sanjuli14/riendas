"""Limpieza: cachés de desarrollo, papelera, apt, journal, swap y caché del kernel."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import psutil

HELPER = Path(__file__).with_name("root_helper.py")


@dataclass
class Task:
    key: str
    desc: str
    root: bool
    paths: tuple[str, ...] = ()


TASKS: dict[str, Task] = {
    "dev": Task("dev", "Cachés de pip, npm, yarn, uv, poetry, go y miniaturas", False, (
        "~/.cache/pip", "~/.npm/_cacache", "~/.cache/yarn", "~/.cache/uv",
        "~/.cache/pypoetry/cache", "~/.cache/go-build", "~/.cache/node-gyp",
        "~/.cache/thumbnails")),
    "trash": Task("trash", "Vaciar la papelera", False, (
        "~/.local/share/Trash/files", "~/.local/share/Trash/info")),
    "apt": Task("apt", "Paquetes .deb descargados (apt-get clean)", True),
    "journal": Task("journal", "Recortar los logs del sistema a 200 MB", True),
    "swap": Task("swap", "Vaciar la swap a la RAM (solo si cabe)", True),
    "drop": Task("drop", "Soltar la caché de disco del kernel (casi nunca hace falta)", True),
}
USER_TASKS = [k for k, t in TASKS.items() if not t.root]


def dir_size(path: Path) -> int:
    total = 0
    stack = [path]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_symlink():
                            continue
                        if e.is_dir():
                            stack.append(Path(e.path))
                        else:
                            total += e.stat().st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def estimate(key: str) -> int | None:
    t = TASKS[key]
    if t.paths:
        return sum(dir_size(Path(p).expanduser()) for p in t.paths)
    if key == "apt":
        return dir_size(Path("/var/cache/apt/archives"))
    if key == "swap":
        return psutil.swap_memory().used
    return None


def _empty_dir(path: Path) -> None:
    if not path.is_dir():
        return
    for e in path.iterdir():
        try:
            if e.is_dir() and not e.is_symlink():
                shutil.rmtree(e, ignore_errors=True)
            else:
                e.unlink(missing_ok=True)
        except OSError:
            pass


def run_user(key: str, dry_run: bool = False) -> int:
    t = TASKS[key]
    freed = estimate(key) or 0
    if not dry_run:
        for p in t.paths:
            _empty_dir(Path(p).expanduser())
    return freed


def swap_safe() -> tuple[bool, str]:
    vm, sw = psutil.virtual_memory(), psutil.swap_memory()
    if sw.total == 0:
        return False, "No hay swap configurada"
    if sw.used == 0:
        return False, "La swap ya está vacía"
    margin = 512 * 1024**2
    if sw.used + margin > vm.available:
        return False, "No hay RAM libre suficiente para absorber la swap (se podría colgar)"
    return True, "ok"


def elevate_prefix() -> list[str]:
    if os.geteuid() == 0:
        return []
    graphical = os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    if graphical and shutil.which("pkexec"):
        return ["pkexec"]
    if shutil.which("sudo"):
        return ["sudo"]
    raise RuntimeError("Hace falta pkexec o sudo para las tareas de sistema")


def run_root(keys: list[str], dry_run: bool = False) -> int:
    if not keys:
        return 0
    cmd = elevate_prefix() + [sys.executable, "-I", str(HELPER), *keys]
    if dry_run:
        print("  (simulación) ejecutaría:", " ".join(cmd))
        return 0
    return subprocess.call(cmd)
