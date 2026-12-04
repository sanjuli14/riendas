"""Riendas: mantener a raya los procesos que se comen la PC (pensado para agentes de IA)."""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

import psutil

from . import __version__, clean, limits
from .config import CONFIG_FILE, human, load, parse_size
from .procs import (MY_USER, drop_descendants, find, is_protected, kill_tree, listening,
                    mem_status, my_ancestors, orphans, pids_on_port, snapshot)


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
    ai = cfg["ai"]
    return dict(mem_max=a.mem or ai["mem_max"], mem_high=a.high or ai.get("mem_high"),
                swap_max=a.swap if a.swap is not None else ai.get("swap_max"),
                cpu=a.cpu if a.cpu is not None else ai.get("cpu"))


def cmd_run(a, cfg):
    cmd = a.command
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("Uso: riendas run --mem 2G -- comando args...")
        return 2
    _check_systemd()
    lim = _lim(a, cfg)
    print(f"▶ {' '.join(cmd)}  [RAM máx {lim['mem_max']}, freno {lim['mem_high']}, CPU {lim['cpu']}%]",
          file=sys.stderr)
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
    print("╭─ Riendas: terminal con límites para la IA")
    print(f"│  RAM máx {lim['mem_max']}  ·  freno en {lim['mem_high']}  ·  swap {lim['swap_max']}  ·  CPU {lim['cpu']}%")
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
    lim = dict(mem_max=a.mem, mem_high=a.high, swap_max=a.swap, cpu=a.cpu)
    if not any(v is not None for v in lim.values()):
        print("Indica al menos --mem o --cpu.")
        return 2
    if lim["mem_max"] and not lim["mem_high"]:
        lim["mem_high"] = int(parse_size(lim["mem_max"]) * 0.85)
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
    if not scopes:
        print("No hay grupos con límite activos. Crea uno con 'riendas ia' o 'riendas run'.")
        return 0
    rows = [[s.unit, str(s.nprocs), human(s.mem_current), human(s.mem_high), human(s.mem_max),
             s.description] for s in scopes]
    _table(rows, ["GRUPO", "PROCS", "USA", "FRENO", "MÁX", "DESCRIPCIÓN"])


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
        except RuntimeError as e:
            print(f"✘ {u}: {e}")


def cmd_panic(a, cfg):
    from .actions import panic
    from .watch import notify
    msg, stopped = panic(cfg, hard=a.hard)
    print(msg)
    for s in stopped:
        print("  ·", s)
    notify("Riendas: pánico", msg, "critical")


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
    line(bool(shutil.which("busctl")), "busctl (para limitar procesos ya abiertos)")
    line(bool(shutil.which("notify-send")), "notify-send (notificaciones)", "sudo apt install libnotify-bin")
    line(bool(shutil.which("pkexec") or shutil.which("sudo")), "pkexec/sudo (limpiezas de sistema)", "sudo apt install pkexec")
    line(CONFIG_FILE.exists(), f"Configuración: {CONFIG_FILE}", "Créala con: riendas config --init")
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

def _add_limits(sp, required_mem=False):
    sp.add_argument("--mem", "-m", required=required_mem, help="RAM máxima (ej. 4G). Al pasarse, se mata el grupo")
    sp.add_argument("--high", help="Freno: a partir de aquí se ralentiza (por defecto ~85%% del máximo)")
    sp.add_argument("--swap", help="Swap máxima del grupo (0 = sin swap)")
    sp.add_argument("--cpu", type=int, help="CPU máxima en %% (100 = un núcleo)")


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
    s.add_argument("command", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("limit", help="Poner límite a un proceso que ya está corriendo")
    s.add_argument("target", help="PID o nombre")
    _add_limits(s)
    s.set_defaults(fn=cmd_limit)

    s = sub.add_parser("scopes", aliases=["grupos"], help="Ver los grupos con límite activos")
    s.set_defaults(fn=cmd_scopes)

    s = sub.add_parser("stop", help="Parar un grupo con límite (y todo lo que tenga dentro)")
    s.add_argument("unit", help="Nombre del grupo (o el inicio) o 'all'")
    s.set_defaults(fn=cmd_stop)

    s = sub.add_parser("panic", aliases=["panico"], help="Botón rojo: para todos los grupos de IA")
    s.add_argument("--hard", action="store_true", help="Además cierra huérfanos y el proceso tuyo más pesado")
    s.set_defaults(fn=cmd_panic)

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
