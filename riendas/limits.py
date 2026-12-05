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
    slice: str = ""
    freezer: str = "running"
    cpu_quota: int | None = None       # % de CPU (100 = un núcleo); None = sin límite
    cpu_throttled_pct: float = 0.0     # % de periodos en que el kernel frenó el grupo por CPU
    mem_high_events: int = 0           # veces que el grupo pasó el freno de RAM (y se ralentizó)

    def brakes(self) -> str:
        """Texto corto si el kernel está frenando el grupo (causa típica de tirones)."""
        out = []
        if self.cpu_throttled_pct >= 1:
            out.append(f"CPU frenada {self.cpu_throttled_pct:.0f}%")
        if self.mem_high_events:
            out.append(f"RAM frenada {self.mem_high_events} veces")
        return " · ".join(out)

    @property
    def frozen(self) -> bool:
        return self.freezer.startswith("frozen")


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


def _tasks(v) -> int | None:
    """0, None o '' = sin límite de procesos."""
    try:
        n = int(v or 0)
    except (TypeError, ValueError):
        raise ValueError(f"Número de procesos no válido: {v!r}") from None
    return n if n > 0 else None


# ---------- CPU ----------
# Dos formas de controlar la CPU con cgroups:
#  - CPUQuota (tope): aunque la PC esté libre, el grupo no pasa de X %. Cuando gasta su cuota, TODOS
#    sus hilos esperan al siguiente periodo de 100 ms -> tirones. Útil solo para trabajo de fondo.
#  - CPUWeight (prioridad): no frena nunca si hay CPU libre; solo decide quién gana cuando falta.
# "auto": la IA tiene un tope amplio (deja libres núcleos para el escritorio) y prioridad baja.
# Los programas que usas (navegador, IDE, grupos de trabajo) no llevan tope salvo que lo pidas.
BACKGROUND_WEIGHT = 50   # la mitad de lo normal (100): ante falta de CPU, ganan tus programas


def cpu_reserve(ncpu: int | None = None) -> int:
    """Núcleos que 'auto' deja siempre libres para el escritorio: 1 de cada 4, al menos 1."""
    n = ncpu or os.cpu_count() or 1
    return max(1, n // 4) if n > 1 else 0


def auto_cpu_quota(ncpu: int | None = None) -> int:
    """Tope de CPU para la IA en %: todos los núcleos menos la reserva (8 núcleos -> 600 %)."""
    n = ncpu or os.cpu_count() or 1
    return max(100, (n - cpu_reserve(n)) * 100)


def is_auto(cpu) -> bool:
    return isinstance(cpu, str) and cpu.strip().lower() == "auto"


def cpu_quota(cpu) -> int | None:
    """'auto' -> calculado según tus núcleos; número -> ese %; 0, None o '' -> sin tope."""
    if cpu is None or str(cpu).strip() == "":
        return None
    if is_auto(cpu):
        return auto_cpu_quota()
    try:
        n = int(cpu)
    except (TypeError, ValueError):
        raise ValueError(f"CPU no válida: {cpu!r} (usa auto, 0 o un %% como 200)") from None
    if n < 0:
        raise ValueError("La CPU no puede ser negativa")
    return n or None


def cpu_text(cpu) -> str:
    q = cpu_quota(cpu)
    if is_auto(cpu):
        return f"auto ({q} % de {(os.cpu_count() or 1) * 100} %)"
    return f"{q} %" if q else "sin tope"


def _props(mem_max=None, mem_high=None, swap_max=None, cpu=None, tasks=None) -> list[str]:
    out = []
    if mem_max:
        out += ["-p", f"MemoryMax={parse_size(mem_max)}"]
    if mem_high:
        out += ["-p", f"MemoryHigh={parse_size(mem_high)}"]
    if swap_max is not None and str(swap_max) != "":
        out += ["-p", f"MemorySwapMax={parse_size(swap_max)}"]
    if cpu_quota(cpu):  # 0 / None = sin tope de CPU
        out += ["-p", f"CPUQuota={cpu_quota(cpu)}%"]
    if _tasks(tasks):
        out += ["-p", f"TasksMax={_tasks(tasks)}"]
    return out


def exec_limited(cmd: list[str], mem_max=None, mem_high=None, swap_max=None, cpu=None, tasks=None,
                 label: str | None = None, env_extra: dict | None = None) -> None:
    """Reemplaza este proceso por `cmd` dentro de un scope limitado (no regresa)."""
    unit = f"{PREFIX}{_label(label or cmd[0])}-{int(time.time())}"
    args = ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--unit={unit}",
            f"--description=Riendas: {' '.join(cmd)[:80]}"]
    args += _props(mem_max, mem_high, swap_max, cpu, tasks)
    # lo que corre con 'riendas ia/run' es trabajo de fondo: cede la CPU a tus programas
    args += ["-p", f"CPUWeight={BACKGROUND_WEIGHT}"]
    args += ["--"] + cmd
    env = dict(os.environ, RIENDAS_SCOPE=unit, **(env_extra or {}))
    os.execvpe("systemd-run", args, env)


def adopt(pids: list[int], mem_max=None, mem_high=None, swap_max=None, cpu=None, tasks=None,
          label: str = "proc", slice_: str | None = None) -> str:
    """Mete procesos que YA están corriendo en un scope nuevo con límites.

    Usa la API D-Bus de systemd (StartTransientUnit con la propiedad PIDs).
    Funciona con procesos lanzados desde el escritorio o una terminal gráfica.
    Suele fallar con procesos lanzados desde una TTY o SSH (están en el
    scope de la sesión, que pertenece al systemd del sistema).
    Con slice_, el scope queda dentro de ese slice (un grupo de trabajo).
    """
    unit = f"{PREFIX}{_label(label)}-{time.time_ns() // 1000000}.scope"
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
    if cpu_quota(cpu):
        props.append(("CPUQuotaPerSecUSec", "t", [cpu_quota(cpu) * 10000]))
    if _tasks(tasks):
        props.append(("TasksMax", "t", [_tasks(tasks)]))
    if slice_:
        props.append(("Slice", "s", [slice_]))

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


def set_limit(unit: str, mem_max=None, mem_high=None, swap_max=None, cpu=None, tasks=None) -> None:
    props = []
    if mem_max:
        props.append(f"MemoryMax={parse_size(mem_max)}")
    if mem_high:
        props.append(f"MemoryHigh={parse_size(mem_high)}")
    if swap_max is not None and str(swap_max) != "":
        props.append(f"MemorySwapMax={parse_size(swap_max)}")
    if cpu is not None and str(cpu) != "":
        # 0 quita el tope (ver la explicación de CPU más arriba)
        q = cpu_quota(cpu)
        props.append(f"CPUQuota={q}%" if q else "CPUQuota=")
    if tasks is not None and str(tasks) != "":
        props.append(f"TasksMax={_tasks(tasks) or 'infinity'}")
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


def _procs_in(cg: str, recursive: bool = False) -> int:
    if not cg:
        return 0
    base = Path(f"/sys/fs/cgroup{cg}")
    files = base.rglob("cgroup.procs") if recursive else [base / "cgroup.procs"]
    n = 0
    for f in files:
        try:
            n += len(f.read_text().split())
        except OSError:
            pass
    return n


_SHOW = ["-p", "Description", "-p", "ActiveState", "-p", "MemoryCurrent", "-p", "MemoryHigh",
         "-p", "MemoryMax", "-p", "ControlGroup", "-p", "Slice", "-p", "FreezerState",
         "-p", "CPUQuotaPerSecUSec"]


def _kv_file(path: Path) -> dict[str, int]:
    try:
        return {k: int(v) for k, v in (line.split() for line in path.read_text().splitlines())}
    except (OSError, ValueError):
        return {}


def _quota_pct(v: str) -> int | None:
    """'2s' -> 200, '500ms' -> 50, 'infinity' -> None."""
    m = re.match(r"^([\d.]+)(us|ms|s)$", v or "")
    if not m:
        return None
    usec = float(m.group(1)) * {"us": 1, "ms": 1000, "s": 1_000_000}[m.group(2)]
    return round(usec / 10_000)


def _show(unit: str, recursive: bool = False) -> Scope:
    s = _run(["systemctl", "--user", "show", unit, *_SHOW], timeout=5)
    kv = dict(line.split("=", 1) for line in s.stdout.splitlines() if "=" in line)
    cg = kv.get("ControlGroup", "")
    cpu = _kv_file(Path(f"/sys/fs/cgroup{cg}/cpu.stat")) if cg else {}
    mev = _kv_file(Path(f"/sys/fs/cgroup{cg}/memory.events")) if cg else {}
    periods = cpu.get("nr_periods", 0)
    return Scope(unit, kv.get("Description", ""), kv.get("ActiveState", "?"),
                 _num(kv.get("MemoryCurrent", "")), _num(kv.get("MemoryHigh", "")),
                 _num(kv.get("MemoryMax", "")), _procs_in(cg, recursive),
                 kv.get("Slice", ""), kv.get("FreezerState", "") or "running",
                 _quota_pct(kv.get("CPUQuotaPerSecUSec", "")),
                 cpu.get("nr_throttled", 0) * 100 / periods if periods else 0.0,
                 mev.get("high", 0))


def list_scopes(include_groups: bool = False) -> list[Scope]:
    """Grupos con límite (scopes de Riendas). Sin include_groups, omite los que están dentro de
    un grupo de trabajo: esos se manejan como grupo, y el pánico no debe tocarlos."""
    try:
        r = _run(["systemctl", "--user", "list-units", "--type=scope", "--all", "--plain",
                  "--no-legend", "--no-pager", f"{PREFIX}*"], timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    units = [line.split()[0] for line in r.stdout.splitlines() if line.strip()]
    out = []
    for u in units:
        sc = _show(u)
        if not include_groups and sc.slice.startswith(PREFIX):
            continue
        out.append(sc)
    return out


def stop_scope(unit: str) -> None:
    """Para el scope: systemd mata TODOS sus procesos, incluidos los nietos escondidos."""
    r = _run(["systemctl", "--user", "stop", unit], timeout=30)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip())


def freeze(unit: str) -> None:
    """Pausa todos los procesos del grupo (sin perder su trabajo). Se reanudan con thaw()."""
    if f"/{unit}/" in cgroup_of_pid(os.getpid()) + "/":
        raise RuntimeError(
            f"Riendas se está ejecutando dentro de {unit}: congelarlo te congelaría a ti también "
            "(y a esta terminal). Hazlo desde la bandeja, la ventana o una terminal que no esté en el grupo.")
    r = _run(["systemctl", "--user", "freeze", unit], timeout=30)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "systemctl freeze falló")


def thaw(unit: str) -> None:
    r = _run(["systemctl", "--user", "thaw", unit], timeout=30)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "systemctl thaw falló")


# ---------- grupos de trabajo (slices) ----------

def slice_name(group: str) -> str:
    """'trabajo' -> 'riendas-trabajo.slice' (dentro de riendas.slice). Sin guiones: en los
    nombres de slice el guion indica jerarquía."""
    clean = re.sub(r"[^A-Za-z0-9_]", "_", group)[:40]
    if not clean:
        raise ValueError("Nombre de grupo vacío")
    return f"{PREFIX}{clean}.slice"


def slice_status(slice_: str) -> Scope:
    return _show(slice_, recursive=True)


def cgroup_of_pid(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/cgroup").read_text().strip().split("::", 1)[-1]
    except OSError:
        return ""


def in_slice(pid: int, slice_: str) -> bool:
    return f"/{slice_}/" in cgroup_of_pid(pid) + "/"


def in_riendas(pid: int) -> bool:
    """¿Está ya dentro de algún scope o grupo de Riendas?"""
    return f"/{PREFIX}" in cgroup_of_pid(pid)


def launch_in_slice(cmd: list[str], slice_: str, label: str) -> str:
    """Lanza un programa (normalmente gráfico) dentro del slice, sin esperar a que termine."""
    unit = f"{PREFIX}{_label(label)}-{time.time_ns() // 1000000}"
    subprocess.Popen(["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--unit={unit}",
                      f"--slice={slice_}", f"--description=Riendas: {' '.join(cmd)[:80]}", "--", *cmd],
                     start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return unit + ".scope"


def describe(s: Scope) -> str:
    return (f"{s.unit}  {s.nprocs} procesos  usa {human(s.mem_current)}  "
            f"freno {human(s.mem_high)}  máx {human(s.mem_max)}" + ("  CONGELADO" if s.frozen else "")
            + (f"  ⚠ {s.brakes()}" if s.brakes() else ""))
