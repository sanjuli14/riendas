"""Interfaz interactiva de Riendas (Textual)."""
from __future__ import annotations

import psutil
from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import DataTable, Footer, Header, Input, Label, Static

from . import clean, groups, history, limits
from .config import human, parse_size
from .procs import (is_protected, kill_tree, listening, mem_status, my_ancestors, orphans,
                    snapshot)

MODES = {
    "procesos": "Procesos",
    "puertos": "Puertos en escucha",
    "huerfanos": "Huérfanos de desarrollo",
    "ia": "Grupos con límite y grupos de trabajo",
}
COLUMNS = {
    "procesos": ["PID", "RAM", "ÁRBOL", "CPU%", "USUARIO", "NOMBRE", "COMANDO"],
    "puertos": ["PID", "PUERTOS", "ÁRBOL", "NOMBRE", "COMANDO"],
    "huerfanos": ["PID", "ÁRBOL", "PUERTOS", "NOMBRE", "COMANDO"],
    "ia": ["GRUPO", "PROCS", "USA", "FRENO", "MÁX", "DESCRIPCIÓN"],
}


class Confirm(ModalScreen[bool]):
    BINDINGS = [("s", "yes", "Sí"), ("y", "yes", "Sí"), ("n", "no", "No"), ("escape", "no", "No")]

    def __init__(self, msg: str) -> None:
        super().__init__()
        self.msg = msg

    def compose(self) -> ComposeResult:
        with Vertical(id="dlg"):
            yield Label(Text(self.msg))
            yield Label(Text("[s] sí    [n / Esc] no", style="bold"))

    def action_yes(self) -> None:
        self.dismiss(True)

    def action_no(self) -> None:
        self.dismiss(False)


class Ask(ModalScreen[str | None]):
    BINDINGS = [("escape", "cancel", "Cancelar")]

    def __init__(self, prompt: str, value: str = "") -> None:
        super().__init__()
        self.prompt, self.value = prompt, value

    def compose(self) -> ComposeResult:
        with Vertical(id="dlg"):
            yield Label(Text(self.prompt))
            yield Input(value=self.value, id="inp")
            yield Label(Text("Enter para aceptar · Esc para cancelar", style="dim"))

    def on_input_submitted(self, ev: Input.Submitted) -> None:
        self.dismiss(ev.value.strip())

    def action_cancel(self) -> None:
        self.dismiss(None)


def bar(pct: float, width: int = 24) -> Text:
    filled = int(round(pct / 100 * width))
    style = "green" if pct < 70 else ("yellow" if pct < 88 else "bold red")
    t = Text("█" * filled, style=style)
    t.append("░" * (width - filled), style="dim")
    return t


class RiendasApp(App):
    TITLE = "Riendas"
    CSS = """
    #mem { height: 2; padding: 0 1; background: $boost; }
    DataTable { height: 1fr; }
    Confirm, Ask { align: center middle; }
    #dlg { width: 72; height: auto; padding: 1 2; border: thick $accent; background: $surface; }
    """
    BINDINGS = [
        Binding("1", "mode('procesos')", "Procesos"),
        Binding("2", "mode('puertos')", "Puertos"),
        Binding("3", "mode('huerfanos')", "Huérfanos"),
        Binding("4", "mode('ia')", "Límites"),
        Binding("k", "kill(False)", "Terminar"),
        Binding("K", "kill(True)", "Forzar"),
        Binding("l", "limit", "Limitar"),
        Binding("z", "freeze", "Congelar"),
        Binding("s", "sort", "Orden"),
        Binding("slash", "filter", "Filtrar"),
        Binding("c", "clean", "Limpiar"),
        Binding("p", "panic", "Pánico"),
        Binding("q", "quit", "Salir"),
    ]

    def __init__(self, cfg: dict) -> None:
        super().__init__()
        self.cfg = cfg
        self.mode = "procesos"
        self.sort_by = "ram"
        self.filter = ""
        self.keys: list = []
        self.procs: dict[int, object] = {}
        self.scopes: dict[str, limits.Scope] = {}

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(id="mem")
        yield DataTable(id="table", cursor_type="row", zebra_stripes=True)
        yield Footer()

    # Acciones de la pantalla principal: con un diálogo abierto no deben correr,
    # porque sus widgets (#mem, la tabla) no están en la pantalla activa.
    MAIN_ACTIONS = {"mode", "kill", "limit", "sort", "filter", "clean", "panic"}

    def _dialog_open(self) -> bool:
        return len(self.screen_stack) > 1

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in self.MAIN_ACTIONS and self._dialog_open():
            return False
        return True

    def on_mount(self) -> None:
        self._set_columns()
        self.refresh_data()
        self.set_interval(2.0, self.refresh_data)

    # ---------- datos ----------

    def _set_columns(self) -> None:
        t = self.query_one(DataTable)
        t.clear(columns=True)
        t.add_columns(*COLUMNS[self.mode])
        self.sub_title = MODES[self.mode]

    def _selected(self):
        t = self.query_one(DataTable)
        r = t.cursor_row
        return self.keys[r] if self.keys and 0 <= r < len(self.keys) else None

    def _update_mem(self) -> None:
        vm, sw = mem_status()
        t = Text("RAM  ")
        t.append_text(bar(vm.percent))
        t.append(f" {human(vm.total - vm.available)}/{human(vm.total)} ({vm.percent:.0f}%)")
        if sw.total:
            t.append("    Swap ")
            t.append_text(bar(sw.percent, 12))
            t.append(f" {human(sw.used)}/{human(sw.total)}")
        t.append("\n")
        t.append(f"Vista: {MODES[self.mode]}  ·  Orden: {self.sort_by.upper()}", style="dim")
        if self.filter:
            t.append(f"  ·  Filtro: {self.filter}", style="bold cyan")
        self.query_one("#mem", Static).update(t)

    def _rows(self) -> list[tuple[object, list]]:
        if self.mode == "ia":
            scopes = limits.list_scopes()
            for g in groups.all_status(self.cfg, with_outside=False):
                procs = ", ".join(self.cfg["grupos"][g.name].get("procesos", []))
                scopes.append(limits.Scope(g.slice, f"grupo de trabajo {g.name}: {procs}",
                                           "active" if g.active else "inactive", g.mem_current, g.mem_high,
                                           g.mem_max, g.nprocs, "", "frozen" if g.frozen else "running"))
            self.scopes = {s.unit: s for s in scopes}
            return [(s.unit, [s.unit, str(s.nprocs), human(s.mem_current), human(s.mem_high),
                              human(s.mem_max), ("❄ " if s.frozen else "") + s.description]) for s in scopes]

        procs = snapshot()
        self.procs = {p.pid: p for p in procs}
        if self.filter:
            f = self.filter.lower()
            procs = [p for p in procs if f in p.name.lower() or f in p.cmdline.lower()]
        keyf = {"ram": lambda p: p.rss, "arbol": lambda p: p.tree_rss, "cpu": lambda p: p.cpu}[self.sort_by]

        if self.mode == "procesos":
            procs.sort(key=keyf, reverse=True)
            return [(p.pid, [str(p.pid), human(p.rss), human(p.tree_rss), f"{p.cpu:.0f}",
                             p.user[:10], p.name[:20], p.cmdline[:300]]) for p in procs[:300]]
        lp = listening()
        if self.mode == "puertos":
            sel = sorted((p for p in procs if p.pid in lp), key=lambda p: lp[p.pid])
            return [(p.pid, [str(p.pid), ", ".join(lp[p.pid]), human(p.tree_rss), p.name[:20],
                             p.cmdline[:300]]) for p in sel]
        sel = sorted(orphans(procs), key=lambda p: p.tree_rss, reverse=True)
        return [(p.pid, [str(p.pid), human(p.tree_rss), ", ".join(lp.get(p.pid, [])) or "-",
                         p.name[:20], p.cmdline[:300]]) for p in sel]

    def refresh_data(self) -> None:
        if self._dialog_open():
            return
        self._update_mem()
        t = self.query_one(DataTable)
        prev = self._selected()
        rows = self._rows()
        t.clear()
        self.keys = []
        for key, cells in rows:
            t.add_row(*[Text(c) for c in cells], key=str(key))
            self.keys.append(key)
        if prev in self.keys:
            t.move_cursor(row=self.keys.index(prev))

    # ---------- acciones ----------

    def action_mode(self, mode: str) -> None:
        self.mode = mode
        self._set_columns()
        self.refresh_data()

    def action_sort(self) -> None:
        order = ["ram", "arbol", "cpu"]
        self.sort_by = order[(order.index(self.sort_by) + 1) % len(order)]
        self.refresh_data()

    def action_filter(self) -> None:
        def done(v):
            if v is not None:
                self.filter = v
                self.refresh_data()
        self.push_screen(Ask("Filtrar por nombre o comando (vacío = quitar filtro):", self.filter), done)

    def action_kill(self, force: bool) -> None:
        key = self._selected()
        if key is None:
            return
        if self.mode == "ia":
            s = self.scopes.get(key)
            msg = f"¿Parar {key}? Se cierran sus {s.nprocs if s else '?'} procesos."
            self.push_screen(Confirm(msg), lambda ok: ok and self._stop(key))
            return
        p = self.procs.get(key)
        if p is None:
            return
        if is_protected(p, self.cfg["protected"]["names"], my_ancestors()):
            self.notify(f"{p.name} está protegido. Si de verdad quieres, usa: riendas kill {p.pid} --protegidos",
                        severity="warning")
            return
        how = "FORZAR el cierre de" if force else "Terminar"
        msg = (f"¿{how} {p.name} (PID {p.pid}) y sus {p.nchildren} hijos?\n"
               f"Liberaría ~{human(p.tree_rss)}\n\n{p.cmdline[:160]}")
        self.push_screen(Confirm(msg), lambda ok: ok and self._kill(p.pid, p.name, force))

    @work(thread=True)
    def _kill(self, pid: int, name: str, force: bool) -> None:
        try:
            r = kill_tree(pid, force=force)
            msg = f"✔ {name}: {r.ended}/{r.targeted} procesos cerrados (~{human(r.freed)})"
            sev = "information"
            if r.survivors or r.denied:
                msg += f". Quedan: {r.survivors + r.denied}"
                sev = "warning"
        except psutil.NoSuchProcess:
            msg, sev = f"{name} ya no existe", "information"
        except (psutil.Error, ValueError) as e:
            msg, sev = f"✘ {e}", "error"
        self.call_from_thread(self.notify, msg, severity=sev)
        self.call_from_thread(self.refresh_data)

    def action_freeze(self) -> None:
        key = self._selected()
        if key is None:
            return
        self._freeze(key)

    @work(thread=True)
    def _freeze(self, key) -> None:
        try:
            if self.mode == "ia":
                s = self.scopes.get(key)
                thaw = bool(s and s.frozen)
                (limits.thaw if thaw else limits.freeze)(key)
                name = key
            else:
                p = self.procs.get(key)
                if p is None:
                    return
                from .procs import resume_tree, suspend_tree
                thaw = psutil.Process(p.pid).status() == psutil.STATUS_STOPPED
                (resume_tree if thaw else suspend_tree)(p.pid)
                name = f"{p.name} ({p.pid})"
            history.record("reanudado" if thaw else "congelado", name, "", "tui")
            msg, sev = f"✔ {name} {'reanudado' if thaw else 'congelado'}", "information"
        except (RuntimeError, psutil.Error, ValueError) as e:
            msg, sev = f"✘ {e}", "error"
        self.call_from_thread(self.notify, msg, severity=sev)
        self.call_from_thread(self.refresh_data)

    @work(thread=True)
    def _stop(self, unit: str) -> None:
        try:
            limits.stop_scope(unit)
            msg, sev = f"✔ parado {unit}", "information"
        except RuntimeError as e:
            msg, sev = f"✘ {e}", "error"
        self.call_from_thread(self.notify, msg, severity=sev)
        self.call_from_thread(self.refresh_data)

    def action_limit(self) -> None:
        key = self._selected()
        if key is None:
            return
        if self.mode == "ia":
            s = self.scopes.get(key)
            cur = human(s.mem_max) if s and s.mem_max else self.cfg["ai"]["mem_max"]
            self.push_screen(Ask(f"Nueva RAM máxima para {key}:", cur),
                             lambda v: v and self._limit(None, key, v))
            return
        p = self.procs.get(key)
        if p is None:
            return
        self.push_screen(Ask(f"RAM máxima para {p.name} (PID {p.pid}) y sus hijos. Ahora usa {human(p.tree_rss)}:",
                             self.cfg["ai"]["mem_max"]),
                         lambda v: v and self._limit(p.pid, None, v))

    @work(thread=True)
    def _limit(self, pid: int | None, unit: str | None, value: str) -> None:
        try:
            mx = parse_size(value)
            high = int(mx * 0.85)
            unit = unit or limits.unit_of_pid(pid)
            if unit:
                limits.set_limit(unit, mem_max=mx, mem_high=high)
                msg = f"✔ {unit}: máximo {human(mx)}"
            else:
                pids = [pid] + [c.pid for c in psutil.Process(pid).children(recursive=True)]
                unit = limits.adopt(pids, mem_max=mx, mem_high=high, label=self.procs[pid].name)
                msg = f"✔ {len(pids)} procesos movidos a {unit} (máx {human(mx)})"
            sev = "information"
        except (ValueError, RuntimeError, psutil.Error, KeyError) as e:
            msg, sev = f"✘ {e}", "error"
        self.call_from_thread(self.notify, msg, severity=sev, timeout=8)
        self.call_from_thread(self.refresh_data)

    @work(thread=True)
    def action_clean(self) -> None:
        total = sum(clean.estimate(k) or 0 for k in clean.USER_TASKS)
        msg = (f"¿Limpiar cachés de desarrollo y vaciar la papelera?\nLiberaría ~{human(total)} de disco.\n\n"
               "(Las tareas de sistema: 'riendas clean apt journal swap' desde la terminal)")
        self.call_from_thread(self.push_screen, Confirm(msg), self._do_clean)

    def _do_clean(self, ok: bool) -> None:
        if ok:
            self._clean_worker()

    @work(thread=True)
    def _clean_worker(self) -> None:
        freed = sum(clean.run_user(k) for k in clean.USER_TASKS)
        self.call_from_thread(self.notify, f"✔ Liberado ~{human(freed)} de disco")

    def action_panic(self) -> None:
        self.push_screen(Confirm("¿Parar TODOS los grupos con límite (la IA y lo que lanzó)?"),
                         lambda ok: ok and self._panic())

    @work(thread=True)
    def _panic(self) -> None:
        n = 0
        for s in limits.list_scopes():
            try:
                limits.stop_scope(s.unit)
                n += 1
            except RuntimeError:
                pass
        self.call_from_thread(self.notify, f"Pánico: {n} grupos parados", severity="warning")
        self.call_from_thread(self.refresh_data)


def run(cfg: dict) -> None:
    RiendasApp(cfg).run()
