"""Vigilante: aplica reglas por proceso y actúa si la RAM del sistema se agota."""
from __future__ import annotations

import re
import shutil
import subprocess
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

import psutil

from . import limits
from .config import human, parse_size
from .procs import MY_USER, Proc, is_protected, kill_tree, my_ancestors, snapshot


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
        if action not in ("term", "kill", "notify"):
            raise ValueError(f"Regla #{i + 1}: action debe ser term, kill o notify")
        rules.append(Rule(i, match or cmd, rx, cmd, parse_size(r["max_mem"]), action,
                          bool(r.get("tree", True)), int(r.get("strikes", 2))))
    return rules


def _act(p: Proc, action: str, reason: str, use_notify: bool, notified: set) -> None:
    if action == "notify":
        if p.pid not in notified:
            notified.add(p.pid)
            log(f"AVISO {p.name} ({p.pid}): {reason}")
            if use_notify:
                notify("Riendas: proceso pesado", f"{p.name} ({p.pid}) {reason}")
        return
    try:
        res = kill_tree(p.pid, force=(action == "kill"), timeout=2)
    except (psutil.NoSuchProcess, ValueError):
        return
    log(f"MATADO {p.name} ({p.pid}) +{res.targeted - 1} hijos, ~{human(res.freed)}: {reason}")
    if use_notify:
        notify("Riendas cerró un proceso", f"{p.name} ({p.pid}): {reason}. Liberado ~{human(res.freed)}")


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
        _act(victim, "term", reason, bool(w.get("notify")), set())
    return True


def run(cfg: dict, dry_run: bool = False, once: bool = False) -> None:
    w = cfg["watch"]
    interval = float(w["interval"])
    rules = compile_rules(cfg.get("rules", []))
    names = cfg["protected"]["names"]
    use_notify = bool(w.get("notify"))
    strikes: dict[tuple[int, int], int] = defaultdict(int)
    notified: set[int] = set()
    last_emergency = 0.0
    log(f"Vigilante activo: {len(rules)} reglas, emergencia por debajo de "
        f"{w['min_available_percent']}% de RAM disponible{' (SIMULACIÓN)' if dry_run else ''}")

    while True:
        procs = snapshot()
        anc = my_ancestors()
        seen: set[tuple[int, int]] = set()
        done: set[int] = set()
        for p in procs:
            if p.user != MY_USER or p.pid in done or is_protected(p, names, anc):
                continue
            for r in rules:
                if not r.matches(p):
                    continue
                usage = p.tree_rss if r.tree else p.rss
                if usage > r.max_mem:
                    key = (p.pid, r.idx)
                    seen.add(key)
                    strikes[key] += 1
                    if strikes[key] >= r.strikes:
                        reason = f"usa {human(usage)} (límite {human(r.max_mem)}, regla '{r.label}')"
                        if dry_run:
                            log(f"(simulación) {r.action} {p.name} ({p.pid}): {reason}")
                        else:
                            _act(p, r.action, reason, use_notify, notified)
                            if r.action != "notify":
                                done.add(p.pid)
                break  # gana la primera regla que coincide
        for k in list(strikes):
            if k not in seen:
                del strikes[k]

        vm = psutil.virtual_memory()
        avail_pct = vm.available * 100 / vm.total
        if avail_pct < float(w["min_available_percent"]) and time.time() - last_emergency > float(w["cooldown"]):
            if _emergency(cfg, procs, avail_pct, dry_run):
                last_emergency = time.time()

        if once:
            return
        time.sleep(interval)
