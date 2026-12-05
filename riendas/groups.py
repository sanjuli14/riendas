"""Grupos de trabajo: varios programas (p. ej. Android Studio, VS Code, Claude y el navegador)
que comparten un límite conjunto de RAM/CPU y se congelan, reanudan o paran juntos.

Cada grupo es un slice de systemd (riendas-<nombre>.slice). Los programas que ya están abiertos
se meten en él con un scope nuevo; todo lo que lancen después (gradle, emuladores, pestañas,
terminales...) hereda el grupo solo, porque el cgroup se hereda al crear procesos.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field

import psutil

from . import history, limits
from .config import human, parse_size
from .procs import MY_USER, Proc, drop_descendants, snapshot

GROUP_KEYS = ("procesos", "abrir", "mem_max", "mem_high", "swap_max", "cpu", "tasks", "auto")

# Navegadores conocidos (nombre del proceso principal; las pestañas son hijos y entran con él)
BROWSERS = ("brave", "chrome", "chromium", "chromium-browser", "google-chrome", "msedge", "vivaldi-bin",
            "opera", "firefox", "firefox-esr", "firefox-bin", "librewolf", "floorp", "epiphany")

# Grupos listos para usar. En una PC con poca RAM el navegador suele ser lo que más gasta: con
# límite, cuando se pasa el kernel cierra una pestaña (la que más gasta) en vez de congelar la PC.
PRESETS = {
    "navegador": {
        "procesos": ["re:^(" + "|".join(re.escape(b) for b in BROWSERS) + ")$"],
        "mem_max": "40%", "mem_high": "34%", "auto": True,
    },
}


def preset(kind: str) -> dict:
    if kind not in PRESETS:
        raise ValueError(f"No hay plantilla '{kind}'. Disponibles: {', '.join(PRESETS)}")
    return dict(PRESETS[kind])


def browsers_running(procs: list[Proc] | None = None) -> list[str]:
    procs = procs if procs is not None else snapshot()
    return sorted({p.name for p in procs if p.user == MY_USER and p.name in BROWSERS})
_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,40}$")


@dataclass
class GroupStatus:
    name: str
    slice: str
    active: bool
    mem_current: int | None
    mem_high: int | None
    mem_max: int | None
    nprocs: int
    frozen: bool
    outside: list[Proc] = field(default_factory=list)  # miembros abiertos que aún no están dentro
    brakes: str = ""                                   # si el kernel lo está frenando (CPU o RAM)

    def line(self) -> str:
        state = "CONGELADO" if self.frozen else ("activo" if self.active else "vacío")
        s = (f"{self.name:<12} {state:<10} {self.nprocs:>4} procs  usa {human(self.mem_current):>7}  "
             f"freno {human(self.mem_high):>7}  máx {human(self.mem_max):>7}")
        if self.outside:
            s += f"  ({len(self.outside)} fuera: {', '.join(sorted({p.name for p in self.outside}))})"
        if self.brakes:
            s += f"  ⚠ {self.brakes}"
        return s


def check_name(name: str) -> str:
    if not _NAME_RE.match(name):
        raise ValueError("El nombre del grupo solo puede tener letras, números y _ (sin espacios ni guiones)")
    return name


def get(cfg: dict, name: str) -> dict:
    groups = cfg.get("grupos", {})
    if name not in groups:
        raise ValueError(f"No existe el grupo '{name}'. Grupos: {', '.join(groups) or 'ninguno'} "
                         "(créalo con 'riendas grupo crear')")
    return groups[name]


def validate(name: str, g: dict) -> None:
    check_name(name)
    pats = g.get("procesos", [])
    if not isinstance(pats, list) or not all(isinstance(x, str) and x.strip() for x in pats):
        raise ValueError(f"Grupo '{name}': 'procesos' debe ser una lista de nombres")
    for pat in pats:
        if pat.startswith("re:"):
            try:
                re.compile(pat[3:])
            except re.error as e:
                raise ValueError(f"Grupo '{name}': expresión no válida {pat!r}: {e}") from None
    for k in ("mem_max", "mem_high", "swap_max"):
        if g.get(k) not in (None, ""):
            parse_size(g[k])
    if g.get("mem_max") and g.get("mem_high") and parse_size(g["mem_high"]) > parse_size(g["mem_max"]):
        raise ValueError(f"Grupo '{name}': el freno no puede ser mayor que el máximo")
    if g.get("cpu") not in (None, ""):
        limits.cpu_quota(g["cpu"])
    for cmd in g.get("abrir", []):
        shlex.split(cmd)


# ---------- quién pertenece al grupo ----------

def _compile(pats: list[str]):
    out = []
    for pat in pats:
        if pat.startswith("re:"):
            out.append(("re", re.compile(pat[3:], re.IGNORECASE)))
        else:
            out.append(("name", pat.lower()))
    return out


# Shells e intérpretes de comandos: su línea de comandos suele contener texto arbitrario
# (bash -c "...android-studio..."), así que con re: solo cuentan si coincide su nombre.
_SHELLS = {"bash", "sh", "dash", "zsh", "fish", "ksh", "tcsh", "csh", "sudo", "pkexec", "env",
           "timeout", "nohup", "watch", "riendas", "systemd-run", "grep", "rg", "pgrep", "less"}


_RIENDAS_RE = re.compile(r"(?:^|[\s/])riendas(?:\s|$)")


def _matches(p: Proc, compiled) -> bool:
    exe = p.cmdline.split(" ")[0].rsplit("/", 1)[-1].lower()
    name = p.name.lower()
    shell = name in _SHELLS or exe in _SHELLS or bool(_RIENDAS_RE.search(p.cmdline))
    for kind, pat in compiled:
        if kind == "name":
            if name == pat or exe == pat:
                return True
        elif pat.search(p.name) or (not shell and pat.search(p.cmdline)):
            return True
    return False


def members(g: dict, procs: list[Proc]) -> list[Proc]:
    """Procesos tuyos que coinciden con el grupo (solo las raíces: los hijos van con ellos)."""
    compiled = _compile(g.get("procesos", []))
    if not compiled:
        return []
    hits = [p for p in procs if p.user == MY_USER and p.pid > 1 and _matches(p, compiled)]
    return drop_descendants(hits, procs)


def _outside(slice_: str, roots: list[Proc]) -> list[Proc]:
    """Miembros que no están en el slice. Los que están en otro grupo de Riendas no se tocan
    (por ejemplo, un claude lanzado dentro de 'riendas ia' conserva su propio límite)."""
    return [p for p in roots if not limits.in_slice(p.pid, slice_) and not limits.in_riendas(p.pid)]


# ---------- acciones ----------

def apply_limits(name: str, g: dict) -> None:
    lim = {k: g.get(k) for k in ("mem_max", "mem_high", "swap_max", "cpu", "tasks")}
    if g.get("mem_max") and not g.get("mem_high"):
        lim["mem_high"] = int(parse_size(g["mem_max"]) * 0.85)
    lim = {k: v for k, v in lim.items() if v not in (None, "")}
    if lim:
        limits.set_limit(limits.slice_name(name), **lim)


def arm(name: str, g: dict, procs: list[Proc] | None = None, source: str = "",
        set_limits: bool = True) -> tuple[list[str], list[str]]:
    """Pone los límites del grupo y mete dentro los miembros que estén abiertos.

    Devuelve (movidos, errores) como textos legibles.
    """
    slice_ = limits.slice_name(name)
    if set_limits:
        apply_limits(name, g)
    procs = procs if procs is not None else snapshot()
    moved, errors = [], []
    for p in _outside(slice_, members(g, procs)):
        cg = limits.cgroup_of_pid(p.pid)
        pids = [p.pid]
        try:
            for c in psutil.Process(p.pid).children(recursive=True):
                # solo los hijos que comparten cgroup con el padre: los que viven en otro scope
                # (otra terminal IA, otro grupo) se quedan donde están
                if limits.cgroup_of_pid(c.pid) == cg:
                    pids.append(c.pid)
        except psutil.Error:
            continue
        try:
            limits.adopt(pids, label=f"{name}_{p.name}", slice_=slice_)
        except RuntimeError as e:
            errors.append(f"{p.name} ({p.pid}): {str(e).splitlines()[0]}")
            continue
        moved.append(f"{p.name} ({p.pid}, {len(pids)} procesos, {human(p.tree_rss)})")
        history.record("agrupado", f"{p.name} ({p.pid})", f"grupo {name}", source)
    return moved, errors


def open_apps(name: str, g: dict) -> list[str]:
    slice_ = limits.slice_name(name)
    apply_limits(name, g)
    started = []
    for cmd in g.get("abrir", []):
        argv = shlex.split(cmd)
        if argv:
            limits.launch_in_slice(argv, slice_, f"{name}_{argv[0]}")
            started.append(cmd)
    return started


def status(name: str, g: dict, procs: list[Proc] | None = None, with_outside: bool = True) -> GroupStatus:
    slice_ = limits.slice_name(name)
    sc = limits.slice_status(slice_)
    out = []
    if with_outside:
        procs = procs if procs is not None else snapshot()
        out = _outside(slice_, members(g, procs))
    return GroupStatus(name, slice_, sc.active == "active", sc.mem_current, sc.mem_high, sc.mem_max,
                       sc.nprocs, sc.frozen, out, sc.brakes())


def all_status(cfg: dict, with_outside: bool = True) -> list[GroupStatus]:
    groups = cfg.get("grupos", {})
    if not groups:
        return []
    procs = snapshot() if with_outside else []
    return [status(n, g, procs, with_outside) for n, g in groups.items()]


def freeze(name: str, source: str = "") -> None:
    limits.freeze(limits.slice_name(name))
    history.record("congelado", f"grupo {name}", "", source)


def thaw(name: str, source: str = "") -> None:
    limits.thaw(limits.slice_name(name))
    history.record("reanudado", f"grupo {name}", "", source)


def stop(name: str, source: str = "") -> None:
    """Cierra todos los programas del grupo (systemd los mata a todos, nietos incluidos)."""
    sl = limits.slice_name(name)
    try:
        limits.thaw(sl)  # un grupo congelado no puede cerrarse limpio
    except RuntimeError:
        pass
    limits.stop_scope(sl)
    history.record("parado", f"grupo {name}", "", source)
