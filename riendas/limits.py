"""Límites de RAM/CPU con cgroups v2 a través de systemd (modo usuario, sin root)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .config import human, parse_size

PREFIX = "riendas-"
INFINITY = 18446744073709551615


@dataclass
class Scope:
    unit: str
    description: str
    active: str
    mem_current: int | None
    mem_high: int | None
    mem_max: int | None
    nprocs: int


def _run(cmd: list[str], timeout: float = 10) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def systemd_user_ok() -> tuple[bool, str]:
    if not shutil.which("systemd-run"):
        return False, "No se encontró systemd-run"
    if not Path("/sys/fs/cgroup/cgroup.controllers").exists():
        return False, "El sistema no usa cgroups v2"
    try:
        r = _run(["systemctl", "--user", "show-environment"], timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False, "No se pudo hablar con systemd de usuario"
    if r.returncode != 0:
        return False, "No hay sesión de systemd de usuario (¿estás por SSH sin lingering?)"
    return True, "ok"


def delegated_controllers() -> set[str]:
    uid = os.getuid()
    p = Path(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/cgroup.controllers")
    try:
        return set(p.read_text().split())
    except OSError:
        return set()


def _label(text: str) -> str:
    base = os.path.basename(text) or "proc"
    return re.sub(r"[^A-Za-z0-9_.-]", "_", base)[:30]


def _props(mem_max=None, mem_high=None, swap_max=None, cpu=None) -> list[str]:
    out = []
    if mem_max:
        out += ["-p", f"MemoryMax={parse_size(mem_max)}"]
    if mem_high:
        out += ["-p", f"MemoryHigh={parse_size(mem_high)}"]
    if swap_max is not None and str(swap_max) != "":
        out += ["-p", f"MemorySwapMax={parse_size(swap_max)}"]
    if cpu:
        out += ["-p", f"CPUQuota={int(cpu)}%"]
    return out


def exec_limited(cmd: list[str], mem_max=None, mem_high=None, swap_max=None, cpu=None,
                 label: str | None = None, env_extra: dict | None = None) -> None:
    """Reemplaza este proceso por `cmd` dentro de un scope limitado (no regresa)."""
    unit = f"{PREFIX}{_label(label or cmd[0])}-{int(time.time())}"
    args = ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--unit={unit}",
            f"--description=Riendas: {' '.join(cmd)[:80]}"]
    args += _props(mem_max, mem_high, swap_max, cpu)
    args += ["--"] + cmd
    env = dict(os.environ, RIENDAS_SCOPE=unit, **(env_extra or {}))
    os.execvpe("systemd-run", args, env)


def adopt(pids: list[int], mem_max=None, mem_high=None, swap_max=None, cpu=None,
          label: str = "proc") -> str:
    """Mete procesos que YA están corriendo en un scope nuevo con límites.

    Usa la API D-Bus de systemd (StartTransientUnit con la propiedad PIDs).
    Funciona con procesos lanzados desde el escritorio o una terminal gráfica.
    Suele fallar con procesos lanzados desde una TTY o SSH (están en el
    scope de la sesión, que pertenece al systemd del sistema).
    """
    unit = f"{PREFIX}{_label(label)}-{int(time.time())}.scope"
    props: list[tuple[str, str, list]] = [
        ("PIDs", "au", [len(pids), *pids]),
        ("Description", "s", [f"Riendas: {label} (adoptado)"]),
        ("CollectMode", "s", ["inactive-or-failed"]),
    ]
    if mem_max:
        props.append(("MemoryMax", "t", [parse_size(mem_max)]))
    if mem_high:
        props.append(("MemoryHigh", "t", [parse_size(mem_high)]))
    if swap_max is not None and str(swap_max) != "":
        props.append(("MemorySwapMax", "t", [parse_size(swap_max)]))
    if cpu:
        props.append(("CPUQuotaPerSecUSec", "t", [int(cpu) * 10000]))

    cmd = ["busctl", "--user", "call", "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
           "org.freedesktop.systemd1.Manager", "StartTransientUnit", "ssa(sv)a(sa(sv))",
           unit, "fail", str(len(props))]
    for name, sig, vals in props:
        cmd += [name, sig] + [str(v) for v in vals]
    cmd += ["0"]
    r = _run(cmd)
    if r.returncode != 0:
        msg = r.stderr.strip() or r.stdout.strip()
        raise RuntimeError(
            f"systemd no aceptó mover los procesos: {msg}\n"
            "Si el proceso se lanzó desde una TTY/SSH, relánzalo con 'riendas run' "
            "o usa una regla del vigilante.")
    return unit


def set_limit(unit: str, mem_max=None, mem_high=None, swap_max=None, cpu=None) -> None:
    props = []
    if mem_max:
        props.append(f"MemoryMax={parse_size(mem_max)}")
    if mem_high:
        props.append(f"MemoryHigh={parse_size(mem_high)}")
    if swap_max is not None and str(swap_max) != "":
        props.append(f"MemorySwapMax={parse_size(swap_max)}")
    if cpu:
        props.append(f"CPUQuota={int(cpu)}%")
    if not props:
        return
    r = _run(["systemctl", "--user", "set-property", "--runtime", unit, *props])
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip())


def unit_of_pid(pid: int) -> str | None:
    """Si el proceso ya está dentro de un scope de Riendas, devuelve su nombre."""
    try:
        text = Path(f"/proc/{pid}/cgroup").read_text()
    except OSError:
        return None
    for part in text.strip().split("/"):
        if part.startswith(PREFIX) and part.endswith(".scope"):
            return part
    return None


def _num(v: str) -> int | None:
    if not v or not v.isdigit():
        return None
    n = int(v)
    return None if n >= INFINITY else n


def list_scopes() -> list[Scope]:
    try:
        r = _run(["systemctl", "--user", "list-units", "--type=scope", "--all", "--plain",
                  "--no-legend", "--no-pager", f"{PREFIX}*"], timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    units = [line.split()[0] for line in r.stdout.splitlines() if line.strip()]
    out = []
    for u in units:
        s = _run(["systemctl", "--user", "show", u, "-p", "Description", "-p", "ActiveState",
                  "-p", "MemoryCurrent", "-p", "MemoryHigh", "-p", "MemoryMax",
                  "-p", "ControlGroup"], timeout=5)
        kv = dict(line.split("=", 1) for line in s.stdout.splitlines() if "=" in line)
        nprocs = 0
        cg = kv.get("ControlGroup", "")
        if cg:
            try:
                nprocs = len(Path(f"/sys/fs/cgroup{cg}/cgroup.procs").read_text().split())
            except OSError:
                pass
        out.append(Scope(u, kv.get("Description", ""), kv.get("ActiveState", "?"),
                         _num(kv.get("MemoryCurrent", "")), _num(kv.get("MemoryHigh", "")),
                         _num(kv.get("MemoryMax", "")), nprocs))
    return out


def stop_scope(unit: str) -> None:
    """Para el scope: systemd mata TODOS sus procesos, incluidos los nietos escondidos."""
    r = _run(["systemctl", "--user", "stop", unit], timeout=30)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip())


def describe(s: Scope) -> str:
    return (f"{s.unit}  {s.nprocs} procesos  usa {human(s.mem_current)}  "
            f"freno {human(s.mem_high)}  máx {human(s.mem_max)}")
