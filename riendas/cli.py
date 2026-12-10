"""Riendas: mantener a raya los procesos que se comen la PC (pensado para agentes de IA)."""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

import psutil

from . import __version__, clean, configio, groups, history, limits
from .config import CONFIG_FILE, human, load, profile, scaled, size_text
from .procs import (MY_USER, drop_descendants, find, is_protected, kill_tree, listening,
                    mem_status, my_ancestors, orphans, pids_on_port, resume_tree, snapshot,
                    stopped, suspend_tree)

SRC = "cli"


# ---------- utilidades de salida ----------

def _cols() -> int:
    return shutil.get_terminal_size((120, 30)).columns


def _confirm(msg: str, yes: bool) -> bool:
    if yes:
        return True
    try:
        return input(f"{msg} [s/N] ").strip().lower() in ("s", "si", "sí", "y", "yes")
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def _table(rows: list[list[str]], header: list[str]) -> None:
    widths = [len(h) for h in header]
    for r in rows:
        for i, c in enumerate(r[:-1]):
            widths[i] = max(widths[i], len(c))
    fmt = "  ".join(f"{{:<{w}}}" for w in widths[:-1])
    used = sum(widths[:-1]) + 2 * (len(widths) - 1)
    room = max(20, _cols() - used)
    print(fmt.format(*header[:-1]) + "  " + header[-1])
    for r in rows:
        print(fmt.format(*r[:-1]) + "  " + r[-1][:room])


def _mem_line() -> str:
    vm, sw = mem_status()
    s = f"RAM {human(vm.total - vm.available)}/{human(vm.total)} ({vm.percent:.0f}%)"
    if sw.total:
        s += f"   Swap {human(sw.used)}/{human(sw.total)} ({sw.percent:.0f}%)"
    return s


# ---------- comandos ----------

def cmd_top(a, cfg):
    procs = snapshot()
    if a.mine:
        procs = [p for p in procs if p.user == MY_USER]
    key = {"ram": lambda p: p.rss, "arbol": lambda p: p.tree_rss, "cpu": lambda p: p.cpu}[a.sort]
    if a.sort == "cpu":  # la CPU necesita dos lecturas para tener sentido
        import time
        time.sleep(0.5)
        procs = snapshot() if not a.mine else [p for p in snapshot() if p.user == MY_USER]
    procs.sort(key=key, reverse=True)
    print(_mem_line() + "\n")
    rows = [[str(p.pid), human(p.rss), human(p.tree_rss), f"{p.cpu:.0f}", p.user[:10], p.name[:18],
             p.cmdline] for p in procs[:a.n]]
    _table(rows, ["PID", "RAM", "ÁRBOL", "CPU%", "USUARIO", "NOMBRE", "COMANDO"])


def cmd_kill(a, cfg):
    procs = snapshot()
    if a.port:
        pids = pids_on_port(a.port)
        targets = [p for p in procs if p.pid in pids]
        if not targets:
            print(f"Nadie tuyo está escuchando en el puerto {a.port}.")
            return 1
    else:
        if not a.target:
            print("Indica un PID, un nombre o --port.")
            return 2
        targets = find(a.target, procs)
        if not targets:
            print(f"No encontré procesos que coincidan con '{a.target}'.")
            return 1
    anc = my_ancestors()
    names = cfg["protected"]["names"]
    prot = [p for p in targets if is_protected(p, names, anc)]
    if prot and not a.protected:
        for p in prot:
            print(f"  protegido, lo salto: {p.name} ({p.pid})  (usa --protegidos para forzarlo)")
        targets = [p for p in targets if p not in prot]
    targets = drop_descendants(targets, procs)
    if not targets:
        return 1
    total = sum(p.tree_rss for p in targets)
    print(f"Se cerrará{'n' if len(targets) > 1 else ''} {len(targets)} árbol(es), ~{human(total)}:")
    for p in targets:
        print(f"  {p.pid:>7}  {human(p.tree_rss):>7}  {p.name}  (+{p.nchildren} hijos)  {p.cmdline[:70]}")
    if not _confirm("¿Continuar?", a.yes):
        return 1
    for p in targets:
        try:
            r = kill_tree(p.pid, force=a.force, timeout=a.timeout)
        except psutil.NoSuchProcess:
            continue
        except ValueError as e:
            print(f"  {p.pid}: {e}")
            continue
        extra = ""
        if r.denied:
            extra += f"  sin permiso: {r.denied}"
        if r.survivors:
            extra += f"  siguen vivos: {r.survivors}"
        print(f"  ✔ {p.name} ({p.pid}): {r.ended}/{r.targeted} procesos cerrados{extra}")
        history.record("forzado" if a.force else "cerrado", f"{p.name} ({p.pid})", "a mano", SRC, freed=r.freed)
    return 0


def cmd_ports(a, cfg):
    lp = listening()
    procs = {p.pid: p for p in snapshot()}
    rows = []
    for pid, ports in sorted(lp.items(), key=lambda kv: kv[1]):
        p = procs.get(pid)
        if p:
            rows.append([str(pid), ", ".join(ports), human(p.tree_rss), p.name[:18], p.cmdline])
    if not rows:
        print("No hay puertos en escucha visibles (los de otros usuarios necesitan sudo).")
        return 0
    _table(rows, ["PID", "PUERTOS", "ÁRBOL", "NOMBRE", "COMANDO"])
    print("\nCerrar uno:  riendas kill --port 3000")


def cmd_orphans(a, cfg):
    procs = snapshot()
    orph = orphans(procs)
    if not orph:
        print("No hay procesos de desarrollo huérfanos. Todo limpio.")
        return 0
    lp = listening()
    rows = [[str(p.pid), human(p.tree_rss), ", ".join(lp.get(p.pid, [])) or "-", p.name[:18], p.cmdline]
            for p in sorted(orph, key=lambda p: p.tree_rss, reverse=True)]
    _table(rows, ["PID", "ÁRBOL", "PUERTOS", "NOMBRE", "COMANDO"])
    total = sum(p.tree_rss for p in orph)
    print(f"\n{len(orph)} huérfanos usando ~{human(total)}")
    if a.kill and _confirm("¿Cerrarlos todos?", a.yes):
        for p in orph:
            try:
                r = kill_tree(p.pid, timeout=2)
                print(f"  ✔ {p.name} ({p.pid}) {r.ended}/{r.targeted}")
                history.record("huerfano", f"{p.name} ({p.pid})", "a mano", SRC, freed=r.freed)
            except (psutil.NoSuchProcess, ValueError):
                pass
    elif not a.kill:
        print("Para cerrarlos:  riendas huerfanos --kill")


def _check_systemd():
    ok, msg = limits.systemd_user_ok()
    if not ok:
        print(f"No se pueden aplicar límites: {msg}. Ejecuta 'riendas doctor'.")
        sys.exit(1)
    if "memory" not in limits.delegated_controllers():
        print("Aviso: el controlador de memoria no está delegado a tu usuario; "
              "el límite de RAM no tendrá efecto. Ejecuta 'riendas doctor'.", file=sys.stderr)


def _lim(a, cfg):
    base = profile(cfg, a.perfil)
    lim = dict(mem_max=a.mem or base["mem_max"], mem_high=a.high or base.get("mem_high"),
               swap_max=a.swap if a.swap is not None else base.get("swap_max"),
               cpu=a.cpu if a.cpu is not None else base.get("cpu"),
               tasks=a.procesos if a.procesos is not None else base.get("tasks"))
    if a.mem and not a.high:  # con un máximo a mano, el freno del perfil podría quedar por encima
        lim["mem_high"] = scaled(a.mem, 0.85)
    return lim


def _lim_text(lim) -> str:
    t = (f"RAM máx {size_text(lim['mem_max'])}  ·  freno en {size_text(lim['mem_high'])}  ·  "
         f"swap {size_text(lim['swap_max'])}  ·  "
         f"CPU {limits.cpu_text(lim['cpu'])}")
    if lim.get("tasks"):
        t += f"  ·  {lim['tasks']} procesos"
    return t





def cmd_run(a, cfg):
    cmd = a.command
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("Uso: riendas run --mem 2G -- comando args...")
        return 2
    _check_systemd()
    lim = _lim(a, cfg)
    if not a.quiet:
        print(f"▶ {' '.join(cmd)}  [{_lim_text(lim)}]", file=sys.stderr)
    limits.exec_limited(cmd, label=cmd[0], **lim)


def cmd_ia(a, cfg):
    if getattr(a, "ventana", False):
        from .actions import open_ai_terminal
        try:
            print(f"Terminal IA abierta en {open_ai_terminal()}")
        except RuntimeError as e:
            print(e)
            return 1
        return 0
    _check_systemd()
    lim = _lim(a, cfg)
    shell = os.environ.get("SHELL", "/bin/bash")
    print("╭─ Riendas: terminal con límites para la IA" + (f" (perfil {a.perfil})" if a.perfil else ""))
    print(f"│  {_lim_text(lim)}")
    print("│  Todo lo que se ejecute aquí (y sus hijos) queda dentro del límite.")
    print("│  Lanza aquí tu agente (claude, aider, codex...). Sal con 'exit'.")
    print("╰─ Para cerrarlo todo de golpe desde otra terminal:  riendas panic")
    limits.exec_limited([shell], label="ia", env_extra={"RIENDAS": "1"}, **lim)


def cmd_limit(a, cfg):
    _check_systemd()
    procs = snapshot()
    targets = drop_descendants(find(a.target, procs), procs)
    if not targets:
        print(f"No encontré '{a.target}'.")
        return 1
    lim = dict(mem_max=a.mem, mem_high=a.high, swap_max=a.swap, cpu=a.cpu, tasks=a.procesos)
    if a.perfil:
        prof = profile(cfg, a.perfil)
        lim = {k: v if v is not None else prof.get(k) for k, v in lim.items()}
    if not any(v is not None for v in lim.values()):
        print("Indica al menos --mem, --cpu, --procesos o --perfil.")
        return 2
    if lim["mem_max"] and not lim["mem_high"]:
        lim["mem_high"] = scaled(lim["mem_max"], 0.85)
    for p in targets:
        unit = limits.unit_of_pid(p.pid)
        try:
            if unit:
                limits.set_limit(unit, **lim)
                print(f"✔ {p.name} ({p.pid}) ya estaba en {unit}: límite actualizado")
            else:
                pids = [p.pid] + [c.pid for c in psutil.Process(p.pid).children(recursive=True)]
                unit = limits.adopt(pids, label=p.name, **lim)
                print(f"✔ {p.name} ({p.pid}) y {len(pids) - 1} hijos ahora en {unit}")
        except (RuntimeError, psutil.Error) as e:
            print(f"✘ {p.name} ({p.pid}): {e}")


def cmd_scopes(a, cfg):
    scopes = limits.list_scopes()
    if scopes:
        rows = [[s.unit, str(s.nprocs), human(s.mem_current), human(s.mem_high), human(s.mem_max),
                 f"{s.cpu_quota}%" if s.cpu_quota else "-",
                 "congelado" if s.frozen else (f"⚠ {s.brakes()}" if s.brakes() else "ok"), s.description]
                for s in scopes]
        _table(rows, ["GRUPO", "PROCS", "USA", "FRENO", "MÁX", "CPU", "ESTADO", "DESCRIPCIÓN"])
        if any(s.cpu_quota and s.cpu_throttled_pct >= 1 for s in scopes):
            print("\n⚠ Algún grupo choca con su límite de CPU: sus programas van a tirones. Si es un navegador\n"
                  "  o un IDE, quítaselo:  riendas limit <PID> --cpu 0")
        if any(s.mem_high_events for s in scopes):
            print("⚠ Algún grupo pasó su freno de RAM y el kernel lo ralentizó. Súbele el límite "
                  "(riendas limit <PID> -m ...) o cierra algo dentro.")
    else:
        print("No hay grupos con límite activos. Crea uno con 'riendas ia' o 'riendas run'.")
    sts = groups.all_status(cfg)
    if sts:
        print("\nGrupos de trabajo:")
        for st in sts:
            print("  " + st.line())


def cmd_stop(a, cfg):
    scopes = limits.list_scopes()
    if a.unit == "all":
        targets = [s.unit for s in scopes]
    else:
        targets = [s.unit for s in scopes if s.unit.startswith(a.unit)]
    if not targets:
        print("No hay grupos que coincidan.")
        return 1
    for u in targets:
        try:
            limits.stop_scope(u)
            print(f"✔ parado {u}")
            history.record("parado", u, "a mano", SRC)
        except RuntimeError as e:
            print(f"✘ {u}: {e}")


def cmd_panic(a, cfg):
    from .actions import panic
    from .watch import notify
    msg, done = panic(cfg, hard=a.hard, source=SRC)
    print(msg)
    for s in done:
        print("  ·", s)
    notify("Riendas: pánico", msg, "critical")


def _freeze_target(target: str, cfg: dict, on: bool) -> int:
    """Congela/reanuda un grupo de trabajo, un grupo con límite (scope) o un PID con sus hijos."""
    verb = "congelado" if on else "reanudado"
    if target in cfg.get("grupos", {}):
        (groups.freeze if on else groups.thaw)(target, SRC)
        print(f"✔ grupo {target} {verb}")
        return 0
    if target.isdigit():
        pid = int(target)
        try:
            n = suspend_tree(pid) if on else resume_tree(pid)
            name = psutil.Process(pid).name()
        except (psutil.Error, ValueError) as e:
            print(f"✘ {pid}: {e}")
            return 1
        print(f"✔ {name} ({pid}) {verb}, {n} procesos")
        history.record(verb, f"{name} ({pid})", "a mano", SRC)
        return 0
    if target == "all":
        # cada grupo de trabajo como una unidad (su slice), no scope por scope: si no, al reanudar
        # luego solo ese grupo, sus miembros seguirían congelados uno a uno
        units = [s.unit for s in limits.list_scopes()]
        units += [limits.slice_name(n) for n in cfg.get("grupos", {})]
    else:
        units = [s.unit for s in limits.list_scopes(include_groups=True) if s.unit.startswith(target)]
    if not units:
        print(f"No hay ningún grupo, PID ni grupo de trabajo que coincida con '{target}'.")
        return 1
    rc = 0
    for u in units:
        try:
            (limits.freeze if on else limits.thaw)(u)
            print(f"✔ {u} {verb}")
            history.record(verb, u, "a mano", SRC)
        except RuntimeError as e:
            if target != "all":
                print(f"✘ {u}: {e}")
                rc = 1
    return rc


def cmd_freeze(a, cfg):
    rc = _freeze_target(a.target, cfg, True)
    if rc == 0:
        print("Siguen en memoria pero sin usar CPU. Para seguir:  riendas reanudar " + a.target)
    return rc


def cmd_thaw(a, cfg):
    if a.target is None:
        st = stopped()
        if not st:
            print("No hay procesos tuyos congelados. Indica un grupo, un PID o 'all'.")
            return 0
        print("Procesos tuyos congelados (SIGSTOP):")
        for pid in st:
            try:
                print(f"  {pid:>7}  {psutil.Process(pid).name()}")
            except psutil.Error:
                pass
        return 0
    return _freeze_target(a.target, cfg, False)


def _save_groups(gs: dict) -> None:
    path = configio.save_section("grupos", gs)
    print(f"Guardado en {path}")


def cmd_group(a, cfg):
    gs = cfg.get("grupos", {})
    sub = a.accion or "lista"
    if sub == "lista":
        if not gs:
            print("No hay grupos de trabajo. Para empezar, limita el navegador:\n"
                  "  riendas grupo plantilla navegador\n"
                  "O crea uno con tus programas, por ejemplo:\n"
                  "  riendas grupo crear trabajo code claude firefox-esr 're:android-studio' --mem 70% --auto\n"
                  "Mira qué hay abierto con:  riendas top --mine")
            return 0
        for st in groups.all_status(cfg):
            print(st.line())
            g = gs[st.name]
            print(f"    procesos: {', '.join(g.get('procesos', []))}"
                  + ("   (auto)" if g.get("auto") else ""))
        return 0
    if not a.nombre:
        print(f"Indica el nombre del grupo: riendas grupo {sub} NOMBRE")
        return 2
    name = a.nombre

    if sub == "crear":
        groups.check_name(name)
        g = dict(gs.get(name, {}))
        if a.procesos_grupo:
            g["procesos"] = a.procesos_grupo
        if not g.get("procesos"):
            print("Indica qué procesos forman el grupo: riendas grupo crear trabajo code claude firefox")
            return 2
        for k, v in (("mem_max", a.mem), ("mem_high", a.high), ("swap_max", a.swap), ("cpu", a.cpu),
                     ("tasks", a.procesos)):
            if v is not None:
                g[k] = v
        if a.mem and not a.high:
            g["mem_high"] = scaled(a.mem, 0.85)
        if a.abrir:
            g["abrir"] = a.abrir
        if a.auto is not None:
            g["auto"] = a.auto
        groups.validate(name, g)
        gs = {**gs, name: g}
        _save_groups(gs)
        print(f"Grupo '{name}': {', '.join(g['procesos'])}")
        print(f"Para meter ya lo que esté abierto:  riendas grupo armar {name}")
        if g.get("auto"):
            from .actions import restart_watch_if_active
            if restart_watch_if_active():
                print("Vigilante reiniciado: meterá en el grupo lo que abras a partir de ahora.")
            else:
                print("Con auto, el vigilante mete en el grupo lo que abras después (actívalo: "
                      "systemctl --user enable --now riendas-watch).")
        return 0

    if sub == "plantilla":
        kind = name
        g = groups.preset(kind)
        if a.mem:
            g["mem_max"], g["mem_high"] = a.mem, a.high or scaled(a.mem, 0.85)
        if kind in gs:
            print(f"El grupo '{kind}' ya existe; lo armo con su configuración actual.")
            if a.mem or a.high:
                print(f"  (no cambio su límite; para eso:  riendas grupo limite {kind} -m {a.mem or a.high})")
            g = gs[kind]
        else:
            groups.validate(kind, g)
            _save_groups({**gs, kind: g})
            print(f"Grupo '{kind}' creado: máx {size_text(g['mem_max'])}, freno {size_text(g['mem_high'])}.")
        _check_systemd()
        moved, errors = groups.arm(kind, g, source=SRC)
        for m in moved:
            print(f"✔ dentro: {m}")
        for e in errors:
            print(f"✘ {e}")
        if kind == "navegador" and not groups.browsers_running():
            print("Ahora no hay ningún navegador abierto: entrará solo cuando lo abras (si el vigilante está activo).")
        from .actions import restart_watch_if_active
        if g.get("auto") and restart_watch_if_active():
            print("Vigilante reiniciado: meterá en el grupo lo que abras después.")
        print("Si el navegador pasa del límite, el kernel cierra la pestaña que más gasta (verás «Aw, Snap!»\n"
              "o «Esta pestaña se cerró»), en vez de congelar toda la PC.")
        return 1 if errors and not moved else 0

    if sub == "borrar":
        if name not in gs:
            print(f"No existe el grupo '{name}'.")
            return 1
        _save_groups({k: v for k, v in gs.items() if k != name})
        print(f"Grupo '{name}' borrado de la configuración (los programas siguen abiertos).")
        if gs[name].get("auto"):
            from .actions import restart_watch_if_active
            if restart_watch_if_active():
                print("Vigilante reiniciado: deja de meter programas en ese grupo.")
        return 0

    g = groups.get(cfg, name)
    if sub in ("armar", "abrir"):
        _check_systemd()
        if sub == "abrir":
            started = groups.open_apps(name, g)
            for c in started:
                print(f"▶ {c}")
            if not started:
                print(f"El grupo no tiene programas en 'abrir'. Añádelos con: "
                      f"riendas grupo crear {name} --abrir android-studio code")
        moved, errors = groups.arm(name, g, source=SRC)
        for m in moved:
            print(f"✔ dentro: {m}")
        for e in errors:
            print(f"✘ {e}")
        st = groups.status(name, g)
        print(st.line())
        if not moved and not errors and sub == "armar":
            print("No había nada nuevo que meter (¿están abiertos? mira 'riendas top --mine').")
        return 1 if errors and not moved else 0
    if sub == "congelar":
        groups.freeze(name, SRC)
        print(f"✔ grupo {name} congelado. Para seguir:  riendas grupo reanudar {name}")
    elif sub == "reanudar":
        groups.thaw(name, SRC)
        print(f"✔ grupo {name} reanudado")
    elif sub == "parar":
        st = groups.status(name, g)
        if not _confirm(f"Se cerrarán {st.nprocs} procesos del grupo {name} ({human(st.mem_current)}). "
                        "¿Seguro?", a.yes):
            return 1
        groups.stop(name, SRC)
        print(f"✔ grupo {name} cerrado")
    elif sub == "limite":
        g2 = dict(g)
        for k, v in (("mem_max", a.mem), ("mem_high", a.high), ("swap_max", a.swap), ("cpu", a.cpu),
                     ("tasks", a.procesos)):
            if v is not None:
                g2[k] = v
        if a.mem and not a.high:
            g2["mem_high"] = scaled(a.mem, 0.85)
        groups.validate(name, g2)
        groups.apply_limits(name, g2)
        _save_groups({**gs, name: g2})
        history.record("limite", f"grupo {name}", f"máx {g2.get('mem_max', '-')}", SRC)
        print(groups.status(name, g2).line())
    return 0


def cmd_log(a, cfg):
    import time
    from datetime import datetime
    since = None
    if a.hoy:
        t = time.localtime()
        since = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
    evs = history.read(None if a.todo else a.n, since)
    if a.json:
        import json
        for ev in evs:
            print(json.dumps(ev, ensure_ascii=False))
        return 0
    if not evs:
        print(f"Todavía no hay nada en el historial ({history.LOG_FILE}).")
        return 0
    last_day = None
    for ev in evs:
        dt = datetime.fromtimestamp(ev.get("t", 0))
        day = dt.strftime("%Y-%m-%d")
        if day != last_day:
            print(f"── {day}")
            last_day = day
        src = f"[{ev['source']}] " if ev.get("source") else ""
        print(f"  {dt:%H:%M:%S}  {src}{history.describe(ev)}")
    freed = sum(ev.get("freed") or 0 for ev in evs)
    if freed:
        print(f"\n{len(evs)} eventos · memoria liberada ~{human(freed)}")
    return 0


def cmd_wrap(a, cfg):
    from . import wrap
    if a.quitar:
        touched = wrap.uninstall()
        print("Envoltorio quitado" + (f" de {', '.join(map(str, touched))}" if touched else "") + ".")
        print("Abre una terminal nueva para que se note.")
        return 0
    cur = wrap.installed()
    if a.estado:
        print(f"Envueltos: {', '.join(cur)}" if cur else "No hay envoltorio instalado.")
        return 0
    wcfg = cfg.get("wrap", {})
    cmds = a.comandos or wcfg.get("commands") or []
    prof = a.perfil or wcfg.get("profile")
    if prof:
        profile(cfg, prof)  # valida que exista
    touched = wrap.install(cmds, prof)
    print(f"✔ Envueltos: {', '.join(cmds)}  (perfil {prof or 'por defecto de [ai]'})")
    print(f"  Funciones en {wrap.SNIPPET}")
    if touched:
        print(f"  Cargado desde {', '.join(map(str, touched))}")
    print("Abre una terminal nueva (o 'source ~/.bashrc'). Desde entonces, al escribir por ejemplo\n"
          f"'{cmds[0] if cmds else 'claude'}' arranca dentro de un grupo con límite. Para saltártelo una vez: "
          f"command {cmds[0] if cmds else 'claude'}")
    return 0


def cmd_protect(a, cfg):
    from . import sistema
    if a.estado:
        st = sistema.protect_status()
        print(f"Protección del escritorio: {st.text()}")
        for u, v in st.units.items():
            print(f"  {u:<38} {human(v) if v else '-'}")
        return 0
    on = not a.quitar
    if on and not sistema.session_units():
        print("No encontré los servicios de tu escritorio (GNOME o KDE con systemd). En otros escritorios\n"
              "esto no aplica; el vigilante y los grupos siguen protegiéndote.")
        return 1
    print("Paso 1/2 (sistema, pide contraseña): reservar RAM para tu sesión...")
    rc = sistema.protect_system(on)
    if rc != 0:
        print("✘ No se pudo (¿cancelaste la contraseña?). No cambié nada más.")
        return 1
    units = sistema.protect_user(on)
    print("Paso 2/2: " + (f"reservado para {', '.join(units)}" if on else "reservas quitadas"))
    print(sistema.protect_status().text())
    if on:
        print("Desde ahora, si falta RAM, el kernel se la quita a los programas antes que al escritorio:\n"
              "el ratón y las ventanas siguen respondiendo. Para quitarlo: riendas proteger --quitar")
    return 0


def cmd_zram(a, cfg):
    from . import sistema
    st = sistema.zram_status()
    if not a.activar and not a.quitar:
        print(f"zram: {st.text()}")
        print(f"swap en disco: {human(st.disk_swap) if st.disk_swap else 'ninguna'}")
        if not st.active:
            print("\nzram es swap comprimida dentro de la RAM: cabe unas 3 veces más y es mucho más rápida\n"
                  "que la swap en disco. En PCs con 8 GB o menos es lo que más se nota.\n"
                  "Activarla:  riendas zram --activar   (pide contraseña; instala systemd-zram-generator)")
        return 0
    if a.activar and st.active:
        print(f"zram ya está {st.text()}")
        return 0
    if a.quitar and not sistema.zram_is_ours():
        if st.active:
            print("Tu zram está configurada a mano (no la creó Riendas), así que no la toco.\n"
                  "Para quitarla, deshaz esa configuración (por ejemplo /etc/systemd/zram-generator.conf).")
        else:
            print("zram ya está desactivada.")
        return 0
    rc = sistema.zram_set(a.activar)
    print(("✔ " if rc == 0 else "✘ ") + f"zram: {sistema.zram_status().text()}")
    return rc


def cmd_services(a, cfg):
    from . import servicios
    if a.accion in ("apagar", "encender"):
        if not a.nombres:
            print(f"Uso: riendas servicios {a.accion} NOMBRE...   (mira los nombres con: riendas servicios)")
            return 2
        on = a.accion == "encender"
        catalog = servicios.services_by_name(True if a.sesion else None)
        changes = {}
        for n in a.nombres:
            sv = catalog.get(n if n.endswith(".service") else f"{n}.service")
            if sv is None:
                print(f"✘ No existe el servicio {n}")
                return 1
            if not sv.can_toggle:
                print(f"✘ {sv.name}: no se puede tocar (es imprescindible)")
                return 1
            if sv.risky and not on:
                print(f"⚠ {sv.name}: {sv.hint}")
                if not _confirm("¿Apagarlo igual?", a.yes):
                    return 1
            changes[(sv.name, sv.user)] = on
        failed = servicios.apply(changes)
        for (name, user) in changes:
            if name in failed:
                why = "" if user else " (¿cancelaste la contraseña?)"
                print(f"✘ {name}: no se pudo {'encender' if on else 'apagar'}{why}")
            else:
                print(f"✔ {name} {'encendido' if on else 'apagado (sigue así al reiniciar)'}")
        return 1 if failed else 0
    for r in servicios.radios():
        if r.present:
            st = "encendido" if r.on else ("apagado por interruptor físico" if r.hard else "apagado")
            print(f"{r.label}: {st}")
    rows = []
    for user in ((True,) if a.sesion else (False, True)):
        for sv in servicios.list_services(user):
            if not a.todos and not sv.on:
                continue
            rows.append([sv.name[:40], human(sv.mem) if sv.mem else "-", sv.state_text(),
                         "sesión" if user else "sistema",
                         "imprescindible" if not sv.can_toggle else (sv.hint or sv.desc)])
    print()
    _table(rows, ["SERVICIO", "RAM", "ESTADO", "DE", "QUÉ ES"])
    print("\nApagar (sigue apagado al reiniciar):  riendas servicios apagar NOMBRE"
          "\nVolver a encender:                     riendas servicios encender NOMBRE"
          + ("" if a.todos else "\nVer también los apagados:              riendas servicios --todos"))
    return 0


def cmd_radio(a, cfg):
    from . import servicios
    radios = {r.key: r for r in servicios.radios()}
    if a.estado is None:
        for r in radios.values():
            print(f"{r.label}: " + ("no hay" if not r.present else "encendido" if r.on else "apagado"))
        return 0
    r = radios[a.radio]
    if not r.present:
        print(f"✘ Esta PC no tiene {r.label}")
        return 1
    if r.hard and a.estado == "on":
        print(f"✘ {r.label} está apagado por un interruptor físico o una tecla (Fn): enciéndelo ahí")
        return 1
    rc = servicios.radio_set(a.radio, a.estado == "on")
    print(("✔ " if rc == 0 else "✘ ") + f"{r.label} " + ("encendido" if a.estado == "on" else "apagado"))
    return rc


def cmd_uninstall(a, cfg):
    """Deshace todo lo que Riendas cambió, para desinstalar sin dejar nada configurado."""
    from . import actions, history, sistema, wrap
    from .config import CONFIG_DIR
    sys_left = sistema.system_leftovers()
    print("Se va a deshacer:")
    print("  · el vigilante (se desactiva) y la bandeja al iniciar sesión")
    if wrap.installed():
        print(f"  · el envoltorio de {', '.join(wrap.installed())} (y su línea en ~/.bashrc / ~/.zshrc)")
    if sistema.user_leftovers():
        print("  · las reservas de memoria de tu escritorio")
    from . import servicios
    user_svcs = sorted(servicios.user_recorded())
    if user_svcs:
        print(f"  · se vuelven a encender los servicios de tu sesión que apagaste: {', '.join(user_svcs)}")
    if sys_left:
        print(f"  · en el sistema (pide contraseña): {', '.join(sys_left)}")
    if a.todo:
        print(f"  · tu configuración, historial y caché ({CONFIG_DIR}, {history.STATE_DIR})")
    if not _confirm("¿Seguir?", a.yes):
        return 1
    try:
        actions.set_watch(False)
    except Exception:  # noqa: BLE001  (no instalado o ya parado)
        pass
    actions.set_tray_autostart(False)
    wrap.uninstall()
    sistema.protect_user(False)
    for name in user_svcs:
        try:
            servicios.user_set(name, True)
        except Exception:  # noqa: BLE001
            pass
    rc = 0
    if sys_left:
        rc = clean.run_root(["deshacer"])
        if rc != 0:
            print("✘ No se pudo deshacer la parte de sistema (¿cancelaste la contraseña?). "
                  "Desinstalar el paquete con apt también la quita.")
    if a.todo:
        import shutil as sh
        cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "riendas"
        for d in (CONFIG_DIR, history.STATE_DIR, cache):
            sh.rmtree(d, ignore_errors=True)
    print("✔ Listo. Ya puedes desinstalar:  sudo apt remove riendas   (o ./uninstall.sh si lo instalaste así)")
    print("  Si la bandeja está abierta, ciérrala desde su menú.")
    return rc


def cmd_clean(a, cfg):
    keys = a.tasks or []
    if a.user:
        keys = list(dict.fromkeys(keys + clean.USER_TASKS))
    if not keys:
        print(_mem_line() + "\n")
        print("Tareas disponibles (estimando tamaños...):")
        for k, t in clean.TASKS.items():
            est = clean.estimate(k)
            tag = " [root]" if t.root else ""
            print(f"  {k:<8} {human(est) if est is not None else '':>8}  {t.desc}{tag}")
        print("\nEjemplos:  riendas clean --user      riendas clean dev apt journal")
        print("Nota: Linux usa la RAM libre como caché a propósito y la suelta solo; "
              "'drop' casi nunca mejora nada.")
        return 0
    bad = [k for k in keys if k not in clean.TASKS]
    if bad:
        print(f"Tareas desconocidas: {bad}")
        return 2
    if "swap" in keys:
        ok, why = clean.swap_safe()
        if not ok:
            print(f"Salto 'swap': {why}")
            keys.remove("swap")
    for k in keys:
        est = clean.estimate(k)
        print(f"  {k:<8} {human(est) if est is not None else '':>8}  {clean.TASKS[k].desc}")
    if not _confirm("¿Limpiar?", a.yes or a.dry_run):
        return 1
    freed = 0
    for k in [k for k in keys if not clean.TASKS[k].root]:
        freed += clean.run_user(k, a.dry_run)
    root_keys = [k for k in keys if clean.TASKS[k].root]
    rc = clean.run_root(root_keys, a.dry_run) if root_keys else 0
    print(f"✔ Listo{' (simulación)' if a.dry_run else ''}. Liberado en tu usuario: ~{human(freed)}")
    if root_keys:
        print("  Tareas de sistema: " + ("bien" if rc == 0 else f"terminaron con código {rc}"))
    print(_mem_line())


def cmd_watch(a, cfg):
    from . import watch
    try:
        watch.run(cfg, dry_run=a.dry_run, once=a.once)
    except KeyboardInterrupt:
        print()
    except ValueError as e:
        print(f"Error en la configuración: {e}")
        return 2


def cmd_config(a, cfg):
    example = Path(__file__).with_name("config.example.toml")
    if a.init:
        if CONFIG_FILE.exists() and not a.force:
            print(f"Ya existe {CONFIG_FILE} (usa --force para reemplazarla)")
            return 1
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(example, CONFIG_FILE)
        print(f"Configuración creada en {CONFIG_FILE}")
        print("Si el vigilante está activo: systemctl --user restart riendas-watch")
        return 0
    print(CONFIG_FILE if CONFIG_FILE.exists() else f"{CONFIG_FILE} (no existe; se usan los valores de fábrica)")
    print(f"Ejemplo comentado: {example}")
    print("Para crearla: riendas config --init")


def cmd_doctor(a, cfg):
    def line(ok, label, fix=""):
        print(f"  {'✔' if ok else '✘'} {label}")
        if not ok and fix:
            for f in fix.splitlines():
                print(f"      {f}")

    print("Riendas", __version__)
    osr = ""
    try:
        osr = open("/etc/os-release").read()
    except OSError:
        pass
    name = next((l.split("=", 1)[1].strip('"') for l in osr.splitlines() if l.startswith("PRETTY_NAME=")), "?")
    line(True, f"Sistema: {name}")
    line(sys.version_info >= (3, 11), f"Python {sys.version.split()[0]}", "Hace falta Python 3.11+ (Debian 12 o superior)")
    cg2 = os.path.exists("/sys/fs/cgroup/cgroup.controllers")
    line(cg2, "cgroups v2", "Debian 11+ lo trae por defecto. Revisa que no tengas systemd.unified_cgroup_hierarchy=0 en GRUB")
    ok, msg = limits.systemd_user_ok()
    line(ok, f"systemd de usuario: {msg}", "Inicia sesión en el escritorio, o activa: loginctl enable-linger $USER")
    ctrls = limits.delegated_controllers()
    line("memory" in ctrls, f"Controladores delegados a tu usuario: {' '.join(sorted(ctrls)) or 'ninguno'}",
         "Para poder limitar RAM sin root:\n"
         "  sudo mkdir -p /etc/systemd/system/user@.service.d\n"
         "  printf '[Service]\\nDelegate=cpu memory pids io\\n' | sudo tee /etc/systemd/system/user@.service.d/delegate.conf\n"
         "  sudo systemctl daemon-reload   # y cierra sesión / vuelve a entrar")
    line("cpu" in ctrls, "Límite de CPU disponible", "Igual que arriba (Delegate=cpu ...)")
    try:
        ai_cpu = cfg["ai"].get("cpu")
        fixed = not limits.is_auto(ai_cpu) and limits.cpu_quota(ai_cpu)
        print(f"  · CPU de la terminal IA: {limits.cpu_text(ai_cpu)}"
              + ("   (fijo; recomendado: cpu = \"auto\" en [ai])" if fixed else ""))
    except ValueError as e:
        print(f"  ✘ CPU de la terminal IA: {e}")
    line("pids" in ctrls, "Límite de número de procesos disponible", "Igual que arriba (Delegate=... pids ...)")
    line(bool(shutil.which("busctl")), "busctl (para limitar procesos ya abiertos)")
    line(bool(shutil.which("notify-send")), "notify-send (notificaciones)", "sudo apt install libnotify-bin")
    line(bool(shutil.which("pkexec") or shutil.which("sudo")), "pkexec/sudo (limpiezas de sistema)", "sudo apt install pkexec")
    line(CONFIG_FILE.exists(), f"Configuración: {CONFIG_FILE}", "Créala con: riendas config --init")
    from . import wrap
    wr = wrap.installed()
    print(f"  · Envoltorio de IA: {', '.join(wr) if wr else 'no instalado (riendas envolver)'}")
    if cfg.get("grupos"):
        print(f"  · Grupos de trabajo: {', '.join(cfg['grupos'])}")
    try:
        import textual  # noqa: F401
        line(True, "Interfaz (textual) instalada")
    except ImportError:
        line(False, "Interfaz (textual) no instalada", "sudo apt install python3-textual   (o vuelve a ejecutar install.sh con internet)")
    why = _gi_ok(("Gtk", "4.0"), ("Adw", "1"))
    line(why is None, "Interfaz gráfica (GTK4 + libadwaita)", GUI_DEPS)
    tray_why = _gi_ok(("Gtk", "3.0"), ("AyatanaAppIndicator3", "0.1")) and _gi_ok(("Gtk", "3.0"), ("AppIndicator3", "0.1"))
    line(tray_why is None, "Bandeja del sistema (AppIndicator)", TRAY_DEPS)
    if os.environ.get("XDG_CURRENT_DESKTOP", "").upper().find("GNOME") >= 0:
        print("  · GNOME: para ver el ícono de la bandeja activa la extensión AppIndicator\n"
              "      sudo apt install gnome-shell-extension-appindicator   (y cierra sesión)")
    from . import sistema
    small = sistema.low_ram()
    zs = sistema.zram_status()
    line(zs.active or not small, f"zram (swap comprimida en RAM): {zs.text()}",
         "Con 8 GB o menos es lo que más ayuda:  riendas zram --activar")
    ps = sistema.protect_status()
    line(ps.active or not small or not ps.units, f"Protección del escritorio: {ps.text()}",
         "Para que el escritorio no se congele cuando falte RAM:  riendas proteger")
    eo = shutil.which("earlyoom")
    print(f"  · earlyoom: {'instalado' if eo else 'no instalado (opcional: sudo apt install earlyoom, red de seguridad extra)'}")
    print("  · " + _mem_line())


def cmd_tui(a, cfg):
    try:
        from .tui import run
    except ImportError:
        try:
            from importlib.metadata import version
            v = version("textual")
            print(f"Tu textual ({v}) es demasiado viejo para la interfaz de terminal (hace falta 0.61+).")
        except Exception:  # noqa: BLE001
            print("La interfaz de terminal necesita 'textual' (sudo apt install python3-textual).")
        print("Usa la ventana gráfica:  riendas gui    o los subcomandos:  riendas -h")
        return 1
    run(cfg)


GUI_DEPS = "sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1"
TRAY_DEPS = "sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1"


def _gi_ok(*reqs: tuple[str, str]) -> str | None:
    """None si se pueden cargar esas librerías GObject; si no, el motivo."""
    try:
        import gi
        for name, ver in reqs:
            gi.require_version(name, ver)
    except (ImportError, ValueError) as e:
        return str(e)
    return None


def cmd_gui(a, cfg):
    why = _gi_ok(("Gtk", "4.0"), ("Adw", "1"))
    if why:
        print(f"La interfaz gráfica necesita GTK4 y libadwaita ({why}).\nInstálalas con:  {GUI_DEPS}")
        return 1
    from .gui import run
    return run()


def cmd_tray(a, cfg):
    why = _gi_ok(("Gtk", "3.0"))
    if not why:
        try:
            import gi
            try:
                gi.require_version("AyatanaAppIndicator3", "0.1")
            except ValueError:
                gi.require_version("AppIndicator3", "0.1")
        except ValueError as e:
            why = str(e)
    if why:
        print(f"La bandeja necesita AppIndicator ({why}).\nInstálalo con:  {TRAY_DEPS}")
        return 1
    from .tray import run
    return run()


# ---------- parser ----------

def _cpu_arg(v: str):
    if limits.is_auto(v):
        return "auto"
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError("usa auto, 0 o un número (200 = dos núcleos)") from None
    if n < 0:
        raise argparse.ArgumentTypeError("no puede ser negativo")
    return n


def _add_limits(sp, required_mem=False, perfil=True):
    sp.add_argument("--mem", "-m", required=required_mem,
                    help="RAM máxima: 2G, 512M o un %% de tu RAM (35%%). Al pasarse, se mata el grupo")
    sp.add_argument("--high", help="Freno: a partir de aquí se ralentiza (por defecto ~85%% del máximo)")
    sp.add_argument("--swap", help="Swap máxima del grupo (0 = sin swap)")
    sp.add_argument("--cpu", type=_cpu_arg, metavar="auto|N",
                    help="Tope de CPU: auto (según tus núcleos), N %% (100 = un núcleo) o 0 = sin tope. "
                    "En navegadores e IDEs un tope provoca tirones")
    sp.add_argument("--procesos", type=int, metavar="N",
                    help="Máximo de procesos/hilos (frena fork bombs; 0 = sin límite)")
    if perfil:
        sp.add_argument("--perfil", "-p", help="Perfil de límites: ligero, normal, pesado o uno tuyo")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="riendas", description=__doc__)
    p.add_argument("--version", action="version", version=f"riendas {__version__}")
    sub = p.add_subparsers(dest="cmd", metavar="comando")

    s = sub.add_parser("top", help="Procesos que más consumen")
    s.add_argument("-n", type=int, default=20)
    s.add_argument("--sort", choices=["ram", "arbol", "cpu"], default="ram")
    s.add_argument("--mine", action="store_true", help="Solo los tuyos")
    s.set_defaults(fn=cmd_top)

    s = sub.add_parser("kill", help="Cerrar un proceso y TODOS sus hijos (PID, nombre o --port)")
    s.add_argument("target", nargs="?", help="PID, nombre exacto, texto del comando, o re:regex")
    s.add_argument("--port", type=int, help="Cerrar lo que escucha en este puerto")
    s.add_argument("-f", "--force", action="store_true", help="SIGKILL directo, sin esperar cierre limpio")
    s.add_argument("-y", "--yes", action="store_true", help="No preguntar")
    s.add_argument("--timeout", type=float, default=3.0)
    s.add_argument("--protegidos", dest="protected", action="store_true", help="Permitir cerrar procesos protegidos")
    s.set_defaults(fn=cmd_kill)

    s = sub.add_parser("ports", aliases=["puertos"], help="Qué proceso escucha en cada puerto")
    s.set_defaults(fn=cmd_ports)

    s = sub.add_parser("huerfanos", aliases=["orphans"], help="Servidores/builds que quedaron colgados")
    s.add_argument("--kill", action="store_true")
    s.add_argument("-y", "--yes", action="store_true")
    s.set_defaults(fn=cmd_orphans)

    s = sub.add_parser("ia", help="Abrir una terminal con límites para la IA")
    _add_limits(s)
    s.add_argument("--ventana", action="store_true", help="Abrirla en una ventana de terminal nueva")
    s.set_defaults(fn=cmd_ia)

    s = sub.add_parser("run", help="Ejecutar un comando con límites: riendas run -m 2G -- npm run dev")
    _add_limits(s)
    s.add_argument("-q", "--quiet", action="store_true", help="No mostrar la línea de límites")
    s.add_argument("command", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("limit", help="Poner límite a un proceso que ya está corriendo")
    s.add_argument("target", help="PID o nombre")
    _add_limits(s)
    s.set_defaults(fn=cmd_limit)

    s = sub.add_parser("scopes", aliases=["grupos"], help="Ver los grupos con límite y los grupos de trabajo")
    s.set_defaults(fn=cmd_scopes)

    s = sub.add_parser("grupo", help="Grupos de trabajo: varios programas con un límite conjunto",
                       description="Ejemplos:\n"
                       "  riendas grupo plantilla navegador   # el navegador, con un 40%% de la RAM\n"
                       "  riendas grupo crear trabajo code claude firefox-esr 're:android-studio' -m 70%% --auto\n"
                       "  riendas grupo armar trabajo      # meter lo que ya está abierto\n"
                       "  riendas grupo congelar trabajo   # pausarlo todo sin perder nada\n"
                       "  riendas grupo reanudar trabajo",
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    s.add_argument("accion", nargs="?", default="lista",
                   choices=["lista", "crear", "plantilla", "armar", "abrir", "congelar", "reanudar", "parar",
                            "limite", "borrar"])
    s.add_argument("nombre", nargs="?")
    s.add_argument("procesos_grupo", nargs="*", metavar="proceso",
                   help="(crear) nombres de proceso, o re:expresión sobre nombre y comando")
    _add_limits(s, perfil=False)
    s.add_argument("--abrir", nargs="+", metavar="CMD", help="(crear) programas a lanzar con 'grupo abrir'")
    s.add_argument("--auto", action=argparse.BooleanOptionalAction, default=None,
                   help="(crear) el vigilante mete solo en el grupo lo que abras después")
    s.add_argument("-y", "--yes", action="store_true")
    s.set_defaults(fn=cmd_group)

    s = sub.add_parser("congelar", aliases=["freeze"], help="Pausar un grupo, grupo de trabajo o PID sin matarlo")
    s.add_argument("target", help="Nombre de grupo de trabajo, grupo con límite (o su inicio), PID o 'all'")
    s.set_defaults(fn=cmd_freeze)

    s = sub.add_parser("reanudar", aliases=["thaw"], help="Reanudar lo que congelaste")
    s.add_argument("target", nargs="?", help="Igual que en congelar (sin nada: lista lo congelado)")
    s.set_defaults(fn=cmd_thaw)

    s = sub.add_parser("log", aliases=["historial"], help="Qué cerró, congeló o avisó Riendas, cuándo y por qué")
    s.add_argument("-n", type=int, default=40, help="Últimos N eventos")
    s.add_argument("--todo", action="store_true")
    s.add_argument("--hoy", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_log)

    s = sub.add_parser("envolver", aliases=["wrap"], help="Que claude/aider/codex arranquen siempre con límite")
    s.add_argument("comandos", nargs="*", help="Comandos a envolver (por defecto los de la configuración)")
    s.add_argument("--perfil", "-p", help="Perfil de límites para esos comandos")
    s.add_argument("--quitar", action="store_true", help="Quitar el envoltorio")
    s.add_argument("--estado", action="store_true", help="Ver qué comandos están envueltos")
    s.set_defaults(fn=cmd_wrap)

    s = sub.add_parser("stop", help="Parar un grupo con límite (y todo lo que tenga dentro)")
    s.add_argument("unit", help="Nombre del grupo (o el inicio) o 'all'")
    s.set_defaults(fn=cmd_stop)

    s = sub.add_parser("panic", aliases=["panico"], help="Botón rojo: para todos los grupos de IA")
    s.add_argument("--hard", action="store_true", help="Además cierra huérfanos y el proceso tuyo más pesado")
    s.set_defaults(fn=cmd_panic)

    s = sub.add_parser("proteger", help="Que el escritorio no se congele cuando falte RAM")
    s.add_argument("--quitar", action="store_true")
    s.add_argument("--estado", action="store_true")
    s.set_defaults(fn=cmd_protect)

    s = sub.add_parser("zram", help="Swap comprimida en la RAM (ideal con poca RAM)")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--activar", action="store_true")
    g.add_argument("--quitar", action="store_true")
    s.set_defaults(fn=cmd_zram)

    s = sub.add_parser("servicios", aliases=["services"],
                       help="Servicios de systemd: cuánta RAM gastan, apagarlos o encenderlos")
    s.add_argument("accion", nargs="?", choices=["apagar", "encender"])
    s.add_argument("nombres", nargs="*", help="bluetooth, cups... (con o sin .service)")
    s.add_argument("--sesion", action="store_true", help="Solo los de tu sesión (systemctl --user)")
    s.add_argument("--todos", action="store_true", help="Mostrar también los apagados")
    s.add_argument("-y", "--yes", action="store_true")
    s.set_defaults(fn=cmd_services)

    for radio, label in (("wifi", "Wi-Fi"), ("bluetooth", "Bluetooth")):
        s = sub.add_parser(radio, help=f"Encender o apagar el {label}: riendas {radio} off")
        s.add_argument("estado", nargs="?", choices=["on", "off"])
        s.set_defaults(fn=cmd_radio, radio=radio)

    s = sub.add_parser("desinstalar", help="Deshacer todo lo que Riendas configuró (antes de desinstalar)")
    s.add_argument("--todo", action="store_true", help="Borrar también tu configuración e historial")
    s.add_argument("-y", "--yes", action="store_true")
    s.set_defaults(fn=cmd_uninstall)

    s = sub.add_parser("clean", aliases=["limpiar"], help="Limpiar cachés, papelera, swap...")
    s.add_argument("tasks", nargs="*", help="dev trash apt journal swap drop")
    s.add_argument("--user", action="store_true", help="Todas las tareas que no piden root")
    s.add_argument("--dry-run", action="store_true", help="Simular sin borrar")
    s.add_argument("-y", "--yes", action="store_true")
    s.set_defaults(fn=cmd_clean)

    s = sub.add_parser("watch", aliases=["vigilar"], help="Vigilante: reglas + emergencia de RAM")
    s.add_argument("--dry-run", action="store_true", help="Solo registrar, no matar")
    s.add_argument("--once", action="store_true", help="Una sola pasada")
    s.set_defaults(fn=cmd_watch)

    s = sub.add_parser("config", help="Ver o crear el archivo de configuración")
    s.add_argument("--init", action="store_true", help="Crear ~/.config/riendas/config.toml desde el ejemplo")
    s.add_argument("--force", action="store_true", help="Con --init, reemplazar si ya existe")
    s.set_defaults(fn=cmd_config)

    s = sub.add_parser("doctor", help="Comprobar que el sistema está listo")
    s.set_defaults(fn=cmd_doctor)

    s = sub.add_parser("gui", help="Interfaz gráfica (ventana)")
    s.set_defaults(fn=cmd_gui)

    s = sub.add_parser("tray", aliases=["bandeja"], help="Ícono en la bandeja del sistema")
    s.set_defaults(fn=cmd_tray)

    s = sub.add_parser("tui", help="Interfaz interactiva en la terminal (por defecto)")
    s.set_defaults(fn=cmd_tui)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    a = parser.parse_args(argv)
    try:
        cfg = load()
    except Exception as e:  # noqa: BLE001
        print(f"Error leyendo {CONFIG_FILE}: {e}")
        return 2
    fn = getattr(a, "fn", cmd_tui)
    try:
        return fn(a, cfg) or 0
    except ValueError as e:
        print(f"Error: {e}")
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
