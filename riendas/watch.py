"""Vigilante: aplica reglas por proceso y actúa si la RAM del sistema se agota."""
from __future__ import annotations

import queue
import re
import shutil
import subprocess
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime

import psutil

from . import groups, history, limits
from .config import human, parse_size
from .procs import (DEV_KEYWORDS, MY_USER, Proc, is_protected, kill_tree, my_ancestors, orphans,
                    snapshot, suspend_tree)

SRC = "vigilante"
ONE_G = 1024 ** 3
LEAK_SAMPLE = 30      # segundos entre muestras del detector de fugas
SNOOZE = 300          # si no contestas una notificación, no vuelve a preguntar en 5 min


def log(msg: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {msg}", flush=True)


def notify(title: str, body: str, urgency: str = "normal") -> None:
    if not shutil.which("notify-send"):
        return
    try:
        subprocess.run(["notify-send", "-a", "Riendas", "-u", urgency, title, body],
                       timeout=3, capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        pass


def ask(title: str, body: str, options: list[tuple[str, str]], timeout: float = 60,
        urgency: str = "normal") -> str | None:
    """Notificación con botones. Bloquea hasta que eliges (devuelve la clave) o se cierra (None).

    Llámala desde un hilo. Necesita libnotify 0.7.10+ (Debian 12 trae 0.8).
    Urgencia normal a propósito: GNOME deja fijas las críticas e ignora el tiempo de espera, así que
    la notificación seguiría en pantalla cuando ya nadie espera la respuesta."""
    if not shutil.which("notify-send"):
        return None
    cmd = ["notify-send", "-a", "Riendas", "-u", urgency, "-t", str(int(timeout * 1000))]
    for key, label in options:
        cmd += ["-A", f"{key}={label}"]
    cmd += [title, body]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    ans = r.stdout.strip().splitlines()
    return ans[-1] if r.returncode == 0 and ans and ans[-1] in dict(options) else None


@dataclass
class Rule:
    idx: int
    label: str
    name_re: re.Pattern | None
    cmd_sub: str | None
    max_mem: int
    action: str
    tree: bool
    strikes: int

    def matches(self, p: Proc) -> bool:
        if self.name_re and not self.name_re.search(p.name):
            return False
        if self.cmd_sub and self.cmd_sub.lower() not in p.cmdline.lower():
            return False
        return True


ACTIONS = ("term", "kill", "ask", "freeze", "notify")


def compile_rules(raw: list[dict]) -> list[Rule]:
    rules = []
    for i, r in enumerate(raw):
        match, cmd = r.get("match"), r.get("cmdline")
        if not match and not cmd:
            raise ValueError(f"La regla #{i + 1} necesita 'match' o 'cmdline'")
        if match and match.startswith("re:"):
            rx = re.compile(match[3:], re.IGNORECASE)
        elif match:
            rx = re.compile("^" + re.escape(match) + "$", re.IGNORECASE)
        else:
            rx = None
        action = r.get("action", "term")
        if action not in ACTIONS:
            raise ValueError(f"Regla #{i + 1}: action debe ser {', '.join(ACTIONS)}")
        rules.append(Rule(i, match or cmd, rx, cmd, parse_size(r["max_mem"]), action,
                          bool(r.get("tree", True)), int(r.get("strikes", 2))))
    return rules


def _act(p: Proc, action: str, reason: str, use_notify: bool, notified: set, kind: str = "") -> None:
    target = f"{p.name} ({p.pid})"
    if action == "notify":
        if p.pid not in notified:
            notified.add(p.pid)
            log(f"AVISO {target}: {reason}")
            history.record("aviso", target, reason, SRC)
            if use_notify:
                notify("Riendas: proceso pesado", f"{target} {reason}")
        return
    if action == "freeze":
        try:
            n = suspend_tree(p.pid)
        except (psutil.Error, ValueError):
            return
        log(f"CONGELADO {target} ({n} procesos): {reason}")
        history.record("congelado", target, reason, SRC)
        if use_notify:
            notify("Riendas congeló un proceso", f"{target}: {reason}.\nReanúdalo con: riendas reanudar {p.pid}")
        return
    try:
        res = kill_tree(p.pid, force=(action == "kill"), timeout=2)
    except (psutil.NoSuchProcess, ValueError):
        return
    log(f"MATADO {target} +{res.targeted - 1} hijos, ~{human(res.freed)}: {reason}")
    history.record(kind or ("forzado" if action == "kill" else "cerrado"), target, reason, SRC, freed=res.freed)
    if use_notify:
        notify("Riendas cerró un proceso", f"{target}: {reason}. Liberado ~{human(res.freed)}")


def _emergency(cfg: dict, procs: list[Proc], avail_pct: float, dry_run: bool) -> bool:
    w = cfg["watch"]
    reason = f"RAM disponible al {avail_pct:.1f}%"
    if w.get("emergency_action") == "notify":
        log(f"EMERGENCIA (solo aviso): {reason}")
        if w.get("notify"):
            notify("Riendas: RAM casi agotada", reason, "critical")
        return True

    # 1) Primero los grupos limitados de Riendas (normalmente la IA)
    scopes = [s for s in limits.list_scopes() if s.active == "active" and s.mem_current]
    if scopes:
        big = max(scopes, key=lambda s: s.mem_current or 0)
        log(f"EMERGENCIA {reason}: parando {big.unit} ({human(big.mem_current)})")
        if not dry_run:
            try:
                limits.stop_scope(big.unit)
                history.record("emergencia", big.unit, f"{reason}; parado el grupo", SRC, freed=big.mem_current)
            except RuntimeError as e:
                log(f"  no se pudo parar: {e}")
                big = None
        if big and w.get("notify"):
            notify("Riendas: emergencia de RAM", f"Paré {big.unit} ({human(big.mem_current)})", "critical")
        if big:
            return True

    # 2) Si no, el proceso tuyo (no protegido) que más RAM propia usa
    anc = my_ancestors()
    names = cfg["protected"]["names"]
    cands = [p for p in procs if p.user == MY_USER and not is_protected(p, names, anc)]
    if not cands:
        log(f"EMERGENCIA {reason}: no hay candidatos que se puedan cerrar")
        return False
    victim = max(cands, key=lambda p: p.rss)
    log(f"EMERGENCIA {reason}: candidato {victim.name} ({victim.pid}) {human(victim.rss)}")
    if not dry_run:
        _act(victim, "term", f"emergencia: {reason}", bool(w.get("notify")), set(), kind="emergencia")
    return True


def _same_process(pid: int, born: float) -> bool:
    try:
        return psutil.Process(pid).create_time() == born
    except psutil.Error:
        return False


def _is_stopped(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_STOPPED
    except psutil.Error:
        return False


class Watcher:
    """Estado del vigilante entre revisiones."""

    def __init__(self, cfg: dict, dry_run: bool = False) -> None:
        self.cfg = cfg
        w = cfg["watch"]
        self.w = w
        self.dry_run = dry_run
        self.rules = compile_rules(cfg.get("rules", []))
        self.names = cfg["protected"]["names"]
        self.use_notify = bool(w.get("notify"))
        self.strikes: dict[tuple[int, int], int] = defaultdict(int)
        self.notified: set[int] = set()
        self.last_emergency = 0.0
        # notificaciones con botones
        self.answers: queue.Queue = queue.Queue()
        self.pending: set[int] = set()
        self.ignored: set[int] = set()
        self.frozen: set[int] = set()                 # congelados por el vigilante: no repetir
        self.snoozed: dict[int, float] = {}
        self.extra: dict[tuple[int, int], int] = {}   # margen extra concedido con "+1G"
        # fugas
        self.leak_minutes = float(w.get("leak_minutes") or 0)
        self.leak_growth = parse_size(w.get("leak_growth") or "1G")
        self.leak_min = parse_size(w.get("leak_min_rss") or "400M")
        n = int(self.leak_minutes * 60 / LEAK_SAMPLE) + 1
        self.samples: dict[int, deque] = defaultdict(lambda: deque(maxlen=max(n, 3)))
        self.leak_warned: dict[int, int] = {}
        self.last_leak_sample = 0.0
        # huérfanos abandonados
        self.orphan_minutes = float(w.get("orphan_minutes") or 0)
        self.orphan_seen: dict[int, float] = {}
        # grupos con auto = true
        self.auto_groups = {n: g for n, g in cfg.get("grupos", {}).items() if g.get("auto")}
        self.group_interval = float(w.get("group_interval") or 10)
        self.last_groups = 0.0

    # --- notificaciones con botones (en hilos, para no frenar la vigilancia) ---
    def _ask_async(self, key: int, title: str, body: str, options: list[tuple[str, str]], payload) -> None:
        if key in self.pending:
            return
        try:  # para reconocer el proceso al volver la respuesta, aunque su PID se haya reutilizado
            born = psutil.Process(key).create_time()
        except psutil.Error:
            return
        payload = (*payload, born)
        self.pending.add(key)
        timeout = float(self.w.get("ask_timeout") or 60)

        def work():
            self.answers.put((key, ask(title, body, options, timeout), payload))
        threading.Thread(target=work, daemon=True).start()

    def _handle_answers(self) -> None:
        while True:
            try:
                key, ans, payload = self.answers.get_nowait()
            except queue.Empty:
                return
            self.pending.discard(key)
            p, why, rule_idx, limit, born = payload
            target = f"{p.name} ({p.pid})"
            if not _same_process(p.pid, born):
                continue  # terminó mientras esperaba (o su PID ya es de otro proceso)
            if ans in ("kill", "freeze"):
                _act(p, "term" if ans == "kill" else "freeze", f"{why} (lo elegiste tú)", self.use_notify, set())
                if ans == "freeze":
                    self.frozen.add(p.pid)
            elif ans == "more":
                self.extra[(p.pid, rule_idx)] = self.extra.get((p.pid, rule_idx), 0) + ONE_G
                log(f"+1G para {target}: ahora su límite es {human(limit + ONE_G)}")
                history.record("ampliado", target, f"límite {human(limit + ONE_G)}", SRC)
            elif ans == "ignore":
                self.ignored.add(p.pid)
                log(f"IGNORADO {target}")
                history.record("ignorado", target, why, SRC)
            else:
                self.snoozed[p.pid] = time.time() + SNOOZE

    def _quiet(self, pid: int) -> bool:
        return (pid in self.ignored or pid in self.frozen or pid in self.pending
                or self.snoozed.get(pid, 0) > time.time())

    def _forget_gone(self, procs: list[Proc]) -> None:
        """Olvida los PIDs que ya no existen (si el kernel los reutiliza, son otro proceso) y los que
        alguien reanudó a mano."""
        alive = {p.pid for p in procs}
        self.ignored &= alive
        self.notified &= alive
        self.frozen = {pid for pid in self.frozen if pid in alive and _is_stopped(pid)}
        self.extra = {k: v for k, v in self.extra.items() if k[0] in alive}
        now = time.time()
        self.snoozed = {pid: t for pid, t in self.snoozed.items() if pid in alive and t > now}

    # --- reglas ---
    def check_rules(self, procs: list[Proc], anc: set[int]) -> None:
        seen: set[tuple[int, int]] = set()
        done: set[int] = set()
        for p in procs:
            if (p.user != MY_USER or p.pid in done or p.pid in self.frozen
                    or is_protected(p, self.names, anc)):
                continue
            for r in self.rules:
                if not r.matches(p):
                    continue
                usage = p.tree_rss if r.tree else p.rss
                key = (p.pid, r.idx)
                limit = r.max_mem + self.extra.get(key, 0)
                if usage > limit:
                    seen.add(key)
                    self.strikes[key] += 1
                    if self.strikes[key] >= r.strikes:
                        reason = f"usa {human(usage)} (límite {human(limit)}, regla '{r.label}')"
                        if self.dry_run:
                            log(f"(simulación) {r.action} {p.name} ({p.pid}): {reason}")
                        elif r.action == "ask":
                            if not self._quiet(p.pid):
                                log(f"PREGUNTA {p.name} ({p.pid}): {reason}")
                                self._ask_async(
                                    p.pid, f"{p.name} pasa de {human(limit)}",
                                    f"{p.name} ({p.pid}) usa {human(usage)}. ¿Qué hago?",
                                    [("kill", "Matar"), ("more", "Darle +1G"), ("freeze", "Congelar"),
                                     ("ignore", "Ignorar")], (p, reason, r.idx, limit))
                        else:
                            _act(p, r.action, reason, self.use_notify, self.notified)
                            if r.action == "freeze":
                                self.frozen.add(p.pid)
                            if r.action != "notify":
                                done.add(p.pid)
                break  # gana la primera regla que coincide
        for k in list(self.strikes):
            if k not in seen:
                del self.strikes[k]

    # --- fugas de memoria ---
    def check_leaks(self, procs: list[Proc], anc: set[int]) -> None:
        if self.leak_minutes <= 0 or time.time() - self.last_leak_sample < LEAK_SAMPLE:
            return
        self.last_leak_sample = time.time()
        alive = set()
        for p in procs:
            if p.user != MY_USER or p.rss < self.leak_min or is_protected(p, self.names, anc):
                continue
            alive.add(p.pid)
            dq = self.samples[p.pid]
            dq.append(p.rss)
            if len(dq) < dq.maxlen:
                continue
            vals = list(dq)
            growth = vals[-1] - vals[0]
            ups = sum(1 for a, b in zip(vals, vals[1:]) if b >= a)
            if growth < self.leak_growth or ups < 0.8 * (len(vals) - 1):
                continue
            if p.rss < self.leak_warned.get(p.pid, 0) + self.leak_growth:
                continue  # ya avisé; vuelvo a avisar si crece otro tanto
            self.leak_warned[p.pid] = p.rss
            why = f"creció {human(growth)} en {self.leak_minutes:g} min sin parar (ahora {human(p.rss)})"
            log(f"FUGA? {p.name} ({p.pid}): {why}")
            history.record("fuga", f"{p.name} ({p.pid})", why, SRC)
            if self.use_notify and not self.dry_run and not self._quiet(p.pid):
                self._ask_async(p.pid, f"¿Fuga de memoria en {p.name}?", f"{p.name} ({p.pid}) {why}.",
                                [("kill", "Matar"), ("freeze", "Congelar"), ("ignore", "Ignorar")],
                                (p, f"posible fuga: {why}", -1, 0))
        for pid in list(self.samples):
            if pid not in alive:
                del self.samples[pid]
                self.leak_warned.pop(pid, None)

    # --- servidores de desarrollo abandonados ---
    def check_orphans(self, procs: list[Proc], anc: set[int]) -> None:
        if self.orphan_minutes <= 0:
            return
        now = time.time()
        current = set()
        for p in orphans(procs):
            low = p.cmdline.lower()
            # solo servidores/builds reconocibles: nunca programas gráficos que casualmente cuelgan de systemd
            if not any(k in low for k in DEV_KEYWORDS) or is_protected(p, self.names, anc):
                continue
            if f"/{limits.PREFIX}" in limits.cgroup_of_pid(p.pid):
                continue  # dentro de un grupo de trabajo o terminal IA: no es abandono
            current.add(p.pid)
            first = self.orphan_seen.setdefault(p.pid, now)
            if now - first >= self.orphan_minutes * 60:
                reason = f"huérfano sin su terminal desde hace {self.orphan_minutes:g} min"
                if self.dry_run:
                    log(f"(simulación) cerrar {p.name} ({p.pid}): {reason}")
                else:
                    _act(p, "term", reason, self.use_notify, set(), kind="huerfano")
                current.discard(p.pid)
        for pid in list(self.orphan_seen):
            if pid not in current:
                del self.orphan_seen[pid]

    # --- grupos de trabajo automáticos ---
    def check_groups(self, procs: list[Proc]) -> None:
        if not self.auto_groups or time.time() - self.last_groups < self.group_interval:
            return
        self.last_groups = time.time()
        for name, g in self.auto_groups.items():
            sl = limits.slice_name(name)
            if not groups._outside(sl, groups.members(g, procs)):
                continue
            if limits.slice_status(sl).frozen:
                continue  # no congelar de golpe un programa que acabas de abrir
            if self.dry_run:
                log(f"(simulación) meter miembros nuevos en el grupo {name}")
                continue
            try:
                moved, errors = groups.arm(name, g, procs, source=SRC, set_limits=False)
            except (RuntimeError, ValueError) as e:
                log(f"grupo {name}: {e}")
                continue
            for m in moved:
                log(f"GRUPO {name}: entra {m}")
            for e in errors:
                log(f"GRUPO {name}: no pude meter {e}")

    def step(self) -> None:
        self._handle_answers()
        procs = snapshot()
        anc = my_ancestors()
        self.check_rules(procs, anc)
        self.check_leaks(procs, anc)
        self.check_orphans(procs, anc)
        self.check_groups(procs)
        self._forget_gone(procs)

        vm = psutil.virtual_memory()
        avail_pct = vm.available * 100 / vm.total
        if (avail_pct < float(self.w["min_available_percent"])
                and time.time() - self.last_emergency > float(self.w["cooldown"])):
            if _emergency(self.cfg, procs, avail_pct, self.dry_run):
                self.last_emergency = time.time()


def run(cfg: dict, dry_run: bool = False, once: bool = False) -> None:
    w = cfg["watch"]
    wt = Watcher(cfg, dry_run)
    for name, g in wt.auto_groups.items():
        try:
            groups.validate(name, g)
            if not dry_run:
                groups.apply_limits(name, g)
        except (RuntimeError, ValueError) as e:
            log(f"grupo {name}: {e}")
    extras = []
    if wt.leak_minutes > 0:
        extras.append(f"fugas ({wt.leak_minutes:g} min)")
    if wt.orphan_minutes > 0:
        extras.append(f"huérfanos ({wt.orphan_minutes:g} min)")
    if wt.auto_groups:
        extras.append(f"grupos auto: {', '.join(wt.auto_groups)}")
    extras.append(f"revisa cada {float(w['interval']):g} s si la RAM escasea, "
                  f"cada {float(w.get('interval_idle') or w['interval']):g} s si sobra")
    log(f"Vigilante activo: {len(wt.rules)} reglas, emergencia por debajo de "
        f"{w['min_available_percent']}% de RAM disponible"
        + (f"; {'; '.join(extras)}" if extras else "") + (" (SIMULACIÓN)" if dry_run else ""))
    interval = float(w["interval"])
    idle = max(interval, float(w.get("interval_idle") or interval))
    busy_below = max(float(w.get("busy_below_percent") or 0), 2 * float(w["min_available_percent"]))
    last_full = 0.0
    while True:
        # Mirar la RAM libre es casi gratis; la revisión completa (todos los procesos) no tanto.
        # Con RAM de sobra se hace cada 'interval_idle'; si escasea, en cada vuelta.
        vm = psutil.virtual_memory()
        busy = vm.available * 100 / vm.total < busy_below
        if busy or once or time.monotonic() - last_full >= idle:
            wt.step()
            last_full = time.monotonic()
        if once:
            return
        time.sleep(interval)
