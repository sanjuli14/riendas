"""Procesos: listado, árboles, puertos, huérfanos y cómo matarlos bien."""
from __future__ import annotations

import os
import pwd
import re
import signal
import threading
import time
from dataclasses import dataclass, field

import psutil

try:
    MY_USER = psutil.Process().username()
except psutil.Error:
    MY_USER = str(os.getuid())

# Herramientas típicas que una IA deja corriendo
DEV_NAMES = {
    "node", "npm", "npx", "pnpm", "yarn", "bun", "deno", "tsx", "ts-node",
    "python", "python3", "uvicorn", "gunicorn", "flask", "celery",
    "java", "gradle", "mvn", "cargo", "rustc", "go", "ruby", "rails", "php",
    "dotnet", "esbuild", "vite", "webpack", "tsc", "next-server", "nodemon",
    "jest", "vitest", "playwright", "chrome", "chromium", "chrome-headless-shell",
    "headless_shell", "firefox",
}
DEV_KEYWORDS = ("vite", "next dev", "webpack", "esbuild", "nodemon", "uvicorn",
                "--headless", "jest", "vitest", "playwright", "runserver", "http.server")


@dataclass
class Proc:
    pid: int
    ppid: int
    name: str
    user: str
    rss: int
    cpu: float
    cmdline: str
    tree_rss: int = 0
    nchildren: int = 0


@dataclass
class KillResult:
    targeted: int
    ended: int
    survivors: list[int] = field(default_factory=list)
    denied: list[int] = field(default_factory=list)
    freed: int = 0


# ---------- foto de procesos (barata: el vigilante la hace cada pocos segundos) ----------
# Por proceso solo se lee /proc/PID/stat (padre, CPU, RAM). El nombre, el usuario y el comando
# no cambian, así que se guardan y solo se leen la primera vez que se ve ese proceso.
_CLK = os.sysconf("SC_CLK_TCK")
_PAGE = os.sysconf("SC_PAGE_SIZE")
_lock = threading.Lock()
_static: dict[int, tuple[int, str, str, str, str]] = {} # pid -> (inicio, comm, nombre, usuario, comando)
_cpu_prev: dict[int, tuple[int, int, float]] = {}       # pid -> (inicio, ticks de CPU, cuándo)
_users: dict[int, str] = {}


def _username(uid: int) -> str:
    if uid not in _users:
        try:
            _users[uid] = pwd.getpwuid(uid).pw_name
        except KeyError:
            _users[uid] = str(uid)
    return _users[uid]


def _read_stat(pid: int) -> tuple[str, int, int, int, int]:
    """(comm, ppid, ticks de CPU, inicio, rss en bytes) desde /proc/PID/stat."""
    with open(f"/proc/{pid}/stat", "rb") as fh:
        data = fh.read()
    r = data.rfind(b")")  # el nombre puede tener espacios y paréntesis
    comm = data[data.find(b"(") + 1:r].decode(errors="replace")
    f = data[r + 2:].split()
    return comm, int(f[1]), int(f[11]) + int(f[12]), int(f[19]), int(f[21]) * _PAGE


def _read_static(pid: int, comm: str) -> tuple[str, str, str]:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            argv = [a.decode(errors="replace") for a in fh.read().split(b"\0")]
    except OSError:
        argv = []
    while argv and not argv[-1]:
        argv.pop()
    name = comm
    if len(comm) >= 15 and argv:  # el kernel recorta el nombre a 15 caracteres
        base = os.path.basename(argv[0].split(" ")[0])
        if base.startswith(comm):
            name = base
    uid = os.stat(f"/proc/{pid}").st_uid
    try:  # el usuario real (en programas setuid el dueño de /proc/PID es otro)
        with open(f"/proc/{pid}/status", "rb") as fh:
            for line in fh:
                if line.startswith(b"Uid:"):
                    uid = int(line.split()[1])
                    break
    except (OSError, ValueError, IndexError):
        pass
    user = _username(uid)
    return name, user, " ".join(argv) or f"[{comm}]"


def snapshot() -> list[Proc]:
    """Foto de todos los procesos con RAM propia y RAM de su árbol."""
    now = time.monotonic()
    procs: dict[int, Proc] = {}
    with _lock:
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            pid = int(entry)
            try:
                comm, ppid, ticks, start, rss = _read_stat(pid)
                if rss == 0:  # hilos del kernel y zombis
                    continue
                st = _static.get(pid)
                # proceso nuevo, PID reutilizado, o hizo exec (mismo PID e inicio, pero otro programa:
                # el kernel cambia el comm en cada exec)
                if st is None or st[0] != start or st[1] != comm:
                    st = (start, comm, *_read_static(pid, comm))
                    _static[pid] = st
            except (OSError, ValueError, IndexError):
                continue  # terminó mientras lo leía
            prev = _cpu_prev.get(pid)
            cpu = 0.0
            if prev and prev[0] == start and now > prev[2]:
                cpu = (ticks - prev[1]) / _CLK / (now - prev[2]) * 100
            _cpu_prev[pid] = (start, ticks, now)
            procs[pid] = Proc(pid, ppid, st[2], st[3], rss, cpu, st[4])
        for cache in (_static, _cpu_prev):
            for pid in [k for k in cache if k not in procs]:
                del cache[pid]

    children: dict[int, list[int]] = {}
    for pr in procs.values():
        children.setdefault(pr.ppid, []).append(pr.pid)

    memo: dict[int, tuple[int, int]] = {}

    def tree(pid: int, depth: int = 0) -> tuple[int, int]:
        if pid in memo:
            return memo[pid]
        rss, n = procs[pid].rss, 0
        if depth < 200:
            for c in children.get(pid, []):
                if c in procs and c != pid:
                    r, k = tree(c, depth + 1)
                    rss += r
                    n += k + 1
        memo[pid] = (rss, n)
        return memo[pid]

    for pid, pr in procs.items():
        pr.tree_rss, pr.nchildren = tree(pid)
    return list(procs.values())


def my_ancestors() -> set[int]:
    """PIDs de Riendas y de todo lo que lo lanzó (tu shell, tu terminal)."""
    out = {os.getpid()}
    try:
        out |= {p.pid for p in psutil.Process().parents()}
    except psutil.Error:
        pass
    return out


def is_protected(proc: Proc, protected_names, ancestors: set[int] | None = None) -> bool:
    ancestors = ancestors if ancestors is not None else my_ancestors()
    if proc.pid in (0, 1) or proc.pid in ancestors:
        return True
    names = set(protected_names)
    return proc.name in names or (proc.cmdline.split(" ")[0].rsplit("/", 1)[-1] in names)


def find(pattern: str, procs: list[Proc]) -> list[Proc]:
    """Busca por PID, por nombre exacto o por texto dentro de la línea de comandos."""
    if pattern.isdigit():
        return [p for p in procs if p.pid == int(pattern)]
    anc = my_ancestors()
    pat = pattern.lower()
    if pat.startswith("re:"):
        rx = re.compile(pattern[3:], re.IGNORECASE)
        hits = [p for p in procs if rx.search(p.name) or rx.search(p.cmdline)]
    else:
        hits = [p for p in procs if p.name.lower() == pat or pat in p.cmdline.lower()]
    return [p for p in hits if p.pid not in anc]


def drop_descendants(targets: list[Proc], procs: list[Proc]) -> list[Proc]:
    """Si matas un padre, sus hijos caen con él: no hace falta apuntarles aparte."""
    parent = {p.pid: p.ppid for p in procs}
    ids = {t.pid for t in targets}
    out = []
    for t in targets:
        cur, seen, nested = parent.get(t.pid), set(), False
        while cur and cur not in seen:
            if cur in ids:
                nested = True
                break
            seen.add(cur)
            cur = parent.get(cur)
        if not nested:
            out.append(t)
    return out


def kill_tree(pid: int, force: bool = False, timeout: float = 3.0) -> KillResult:
    """Congela el árbol (para que no lance hijos nuevos), le manda la señal y espera.

    Sin force: SIGTERM (cierre limpio) y, si no responde en `timeout`, SIGKILL.
    """
    if pid in my_ancestors():
        raise ValueError("Ese proceso es Riendas o la terminal desde la que lo ejecutas")
    root = psutil.Process(pid)
    try:
        procs = [root] + root.children(recursive=True)
    except psutil.Error:
        procs = [root]

    freed = 0
    for p in procs:
        try:
            freed += p.memory_info().rss
        except psutil.Error:
            pass

    alive, denied = [], []
    for p in procs:
        try:
            p.suspend()
            alive.append(p)
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            denied.append(p.pid)

    sig = signal.SIGKILL if force else signal.SIGTERM
    for p in alive:
        try:
            p.send_signal(sig)
        except psutil.NoSuchProcess:
            pass
    if not force:
        for p in alive:
            try:
                p.resume()
            except psutil.NoSuchProcess:
                pass

    gone, still = psutil.wait_procs(alive, timeout=timeout)
    still = _not_zombies(still)
    if still:
        for p in still:
            try:
                p.kill()
            except psutil.NoSuchProcess:
                pass
        gone2, still = psutil.wait_procs(still, timeout=timeout)
        gone = list(gone) + list(gone2)
        still = _not_zombies(still)
    return KillResult(len(procs), len(procs) - len(still) - len(denied),
                      [p.pid for p in still], denied, freed)


def _not_zombies(procs):
    out = []
    for p in procs:
        try:
            if p.status() != psutil.STATUS_ZOMBIE:
                out.append(p)
        except psutil.NoSuchProcess:
            pass
    return out


def listening() -> dict[int, list[str]]:
    """PID -> puertos TCP en escucha (de otros usuarios solo se ven con root)."""
    res: dict[int, set[str]] = {}
    try:
        conns = psutil.net_connections(kind="inet")
    except psutil.Error:
        conns = []
    for c in conns:
        if c.status == psutil.CONN_LISTEN and c.pid and c.laddr:
            ip = c.laddr.ip
            host = "*" if ip in ("0.0.0.0", "::") else (f"[{ip}]" if ":" in ip else ip)
            res.setdefault(c.pid, set()).add(f"{host}:{c.laddr.port}")
    return {pid: sorted(v, key=lambda s: int(s.rsplit(":", 1)[1])) for pid, v in res.items()}


def pids_on_port(port: int) -> list[int]:
    return [pid for pid, ports in listening().items()
            if any(p.endswith(f":{port}") for p in ports)]


def is_dev(p: Proc) -> bool:
    exe = p.cmdline.split(" ")[0].rsplit("/", 1)[-1]
    if p.name in DEV_NAMES or exe in DEV_NAMES:
        return True
    low = p.cmdline.lower()
    return any(k in low for k in DEV_KEYWORDS)


def orphans(procs: list[Proc]) -> list[Proc]:
    """Procesos de desarrollo tuyos que quedaron sin su terminal/padre original."""
    by_pid = {p.pid: p for p in procs}
    out = []
    for p in procs:
        if p.user != MY_USER or not is_dev(p):
            continue
        parent = by_pid.get(p.ppid)
        adopted = p.ppid == 1 or (parent is not None and parent.name == "systemd")
        # Solo la raíz del árbol huérfano (no sus hijos)
        if adopted:
            out.append(p)
    return out


def mem_status():
    return psutil.virtual_memory(), psutil.swap_memory()


def _tree(pid: int) -> list[psutil.Process]:
    root = psutil.Process(pid)
    try:
        return [root] + root.children(recursive=True)
    except psutil.Error:
        return [root]


def suspend_tree(pid: int) -> int:
    """Congela (SIGSTOP) un proceso y todos sus hijos sin perder su trabajo. Devuelve cuántos."""
    if pid in my_ancestors():
        raise ValueError("Ese proceso es Riendas o la terminal desde la que lo ejecutas")
    n = 0
    for p in _tree(pid):
        try:
            p.suspend()
            n += 1
        except psutil.Error:
            pass
    return n


def resume_tree(pid: int) -> int:
    n = 0
    for p in _tree(pid):
        try:
            p.resume()
            n += 1
        except psutil.Error:
            pass
    return n


def stopped() -> list[int]:
    """PIDs tuyos que están congelados (SIGSTOP)."""
    out = []
    for p in psutil.process_iter(["pid", "username", "status"]):
        if p.info.get("username") == MY_USER and p.info.get("status") == psutil.STATUS_STOPPED:
            out.append(p.info["pid"])
    return out
