"""Ícono de Riendas en la bandeja del sistema (GTK3 + AyatanaAppIndicator).

Es un proceso aparte de la ventana porque GTK3 y GTK4 no pueden convivir en el mismo
proceso, y GTK4 no tiene íconos de bandeja. AppIndicator habla StatusNotifierItem, así que en
KDE Plasma se ve nativo; en GNOME necesita la extensión AppIndicator.
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator  # noqa: E402
except (ValueError, ImportError):
    gi.require_version("AppIndicator3", "0.1")
    from gi.repository import AppIndicator3 as AppIndicator  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402

from . import actions, clean, groups, history, limits  # noqa: E402
from .config import CONFIG_FILE, human, load  # noqa: E402
from .procs import mem_status  # noqa: E402

SRC = "bandeja"
GROUPS_EVERY = 4  # el % de RAM se refresca cada 3 s; los grupos (llaman a systemctl), cada 4 vueltas
ICON_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "riendas" / "bandeja"
# Color del ícono según el % de RAM en uso (y rojo siempre si queda menos del 15 % disponible)
YELLOW_AT, RED_AT, ALERT_AVAILABLE_PCT = 70, 85, 15
COLORS = {"verde": ("#26a269", "#ffffff"), "amarillo": ("#e5a50a", "#241f31"), "rojo": ("#c01c28", "#ffffff")}


def level(used_pct: float, avail_pct: float) -> str:
    if used_pct >= RED_AT or avail_pct < ALERT_AVAILABLE_PCT:
        return "rojo"
    return "amarillo" if used_pct >= YELLOW_AT else "verde"


def icon_name(pct: int, color: str) -> str:
    """Crea (una vez) un SVG con el número dentro y devuelve su nombre de ícono."""
    pct = max(0, min(99, pct))
    name = f"riendas-ram-{pct:02d}-{color}"
    path = ICON_DIR / f"{name}.svg"
    if not path.exists():
        bg, fg = COLORS[color]
        ICON_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">'
            f'<rect x="1" y="1" width="62" height="62" rx="14" fill="{bg}"/>'
            f'<text x="32" y="45" font-family="DejaVu Sans, Cantarell, sans-serif" font-size="38" '
            f'font-weight="bold" text-anchor="middle" fill="{fg}">{pct}</text></svg>')
    return name


def _mtime() -> float:
    try:
        return CONFIG_FILE.stat().st_mtime
    except OSError:
        return 0.0


class Tray:
    def __init__(self) -> None:
        self.cfg, self.cfg_mtime = load(), _mtime()
        ICON_DIR.mkdir(parents=True, exist_ok=True)
        self.ind = AppIndicator.Indicator.new("riendas", icon_name(0, "verde"),
                                              AppIndicator.IndicatorCategory.SYSTEM_SERVICES)
        self.ind.set_icon_theme_path(str(ICON_DIR))
        self.ind.set_status(AppIndicator.IndicatorStatus.ACTIVE)
        self.ind.set_title("Riendas")
        self.last_icon = ""

        m = Gtk.Menu()
        self.ram_item = self._item(m, "RAM …", None, sensitive=False)
        self.swap_item = self._item(m, "Swap …", None, sensitive=False)
        m.append(Gtk.SeparatorMenuItem())
        self.groups_item = Gtk.MenuItem(label="Grupos activos")
        self.groups_menu = Gtk.Menu()
        self.groups_item.set_submenu(self.groups_menu)
        m.append(self.groups_item)
        self.groups_sig = None
        self.group_labels: dict[str, Gtk.MenuItem] = {}
        open_item = self._item(m, "Abrir Riendas", lambda *_: actions.spawn(["gui"]))
        self._item(m, "Abrir terminal IA", self._terminal)
        self._item(m, "Limpiar cachés y papelera", lambda *_: self._clean())
        self._item(m, "Últimos sucesos", lambda *_: self._history())
        m.append(Gtk.SeparatorMenuItem())
        self._item(m, "Pánico: parar grupos de IA", lambda *_: self._panic(False))
        self._item(m, "Pánico fuerte…", lambda *_: self._confirm_hard())
        m.append(Gtk.SeparatorMenuItem())
        self.watch_item = Gtk.CheckMenuItem(label="Vigilante activo")
        self._watch_handler = self.watch_item.connect("toggled", self._toggle_watch)
        m.append(self.watch_item)
        self._item(m, "Salir de la bandeja", lambda *_: Gtk.main_quit())
        m.show_all()
        self.ind.set_menu(m)
        # clic central sobre el ícono abre la ventana (donde la bandeja lo permite)
        self.ind.set_secondary_activate_target(open_item)

        self.busy = False
        self.tick = 0
        self.update()
        GLib.timeout_add_seconds(3, self.update)

    @staticmethod
    def _item(menu, label, cb, sensitive=True):
        it = Gtk.MenuItem(label=label)
        it.set_sensitive(sensitive)
        if cb:
            it.connect("activate", cb)
        menu.append(it)
        return it

    # ---------- refresco ----------
    def update(self) -> bool:
        if self.busy:
            return True
        self.busy = True
        # grupos creados o editados desde la CLI o la ventana: releer la configuración si cambió
        mtime = _mtime()
        if mtime != self.cfg_mtime:
            try:
                self.cfg, self.cfg_mtime = load(), mtime
            except Exception:  # noqa: BLE001  (archivo a medio escribir o inválido: sigo con el anterior)
                pass

        full = self.tick % GROUPS_EVERY == 0
        self.tick += 1

        def work():
            try:
                vm, sw = mem_status()
                if full:
                    scopes = limits.list_scopes()
                    gsts = groups.all_status(self.cfg, with_outside=False)
                    active = actions.watch_active()
                else:
                    scopes = gsts = active = None
                res = (vm, sw, scopes, gsts, active)
            except Exception:  # noqa: BLE001
                res = None
            GLib.idle_add(self._apply, res)
        threading.Thread(target=work, daemon=True).start()
        return True

    def _apply(self, res) -> bool:
        self.busy = False
        if res is None:
            return False
        vm, sw, scopes, gsts, active = res
        used = vm.total - vm.available
        used_pct = used * 100 / vm.total
        avail_pct = vm.available * 100 / vm.total
        self.ram_item.set_label(f"RAM {human(used)} de {human(vm.total)} ({used_pct:.0f} %)")
        self.swap_item.set_label(f"Swap {human(sw.used)} de {human(sw.total)}" if sw.total else "Sin swap")
        name = icon_name(round(used_pct), level(used_pct, avail_pct))
        if name != self.last_icon:
            self.ind.set_icon_full(name, f"RAM al {used_pct:.0f} %")
            self.last_icon = name
        if scopes is None:
            return False
        self._fill_groups(scopes, gsts)
        self.watch_item.handler_block(self._watch_handler)
        self.watch_item.set_active(active)
        self.watch_item.handler_unblock(self._watch_handler)
        return False

    # ---------- submenú de grupos ----------
    def _fill_groups(self, scopes, gsts) -> None:
        n_active = len(scopes) + sum(1 for g in gsts if g.active)
        total = sum(s.mem_current or 0 for s in scopes) + sum(g.mem_current or 0 for g in gsts)
        self.groups_item.set_label(f"Grupos activos: {n_active}" + (f" · {human(total)}" if total else ""))
        sig = (tuple((s.unit, s.frozen) for s in scopes),
               tuple((g.name, g.active, g.frozen) for g in gsts))
        labels = {}
        for s in scopes:
            labels[s.unit] = (f"{'❄ ' if s.frozen else ''}{s.unit.removeprefix(limits.PREFIX).removesuffix('.scope')}"
                              f" · {human(s.mem_current)} de {human(s.mem_max)}")
        for g in gsts:
            state = "congelado" if g.frozen else (human(g.mem_current) if g.active else "vacío")
            labels["g:" + g.name] = f"{'❄ ' if g.frozen else ''}Grupo {g.name} · {state}"
        if sig == self.groups_sig:
            for key, text in labels.items():
                if key in self.group_labels:
                    self.group_labels[key].set_label(text)
            return
        self.groups_sig = sig
        for child in self.groups_menu.get_children():
            self.groups_menu.remove(child)
        self.group_labels = {}
        if not scopes and not gsts:
            self._item(self.groups_menu, "No hay grupos activos", None, sensitive=False)
        for s in scopes:
            sub = Gtk.Menu()
            if s.frozen:
                self._item(sub, "Reanudar", lambda *_, u=s.unit: self._run(lambda: limits.thaw(u), f"{u} reanudado"))
            else:
                self._item(sub, "Congelar", lambda *_, u=s.unit: self._run(lambda: limits.freeze(u),
                                                                          f"{u} congelado"))
            self._item(sub, "Parar…", lambda *_, u=s.unit: self._confirm(
                f"¿Parar {u}?", "Se cierran todos sus procesos.",
                lambda: self._run(lambda: limits.stop_scope(u), f"{u} parado")))
            self._parent(labels[s.unit], sub, s.unit)
        if scopes and gsts:
            self.groups_menu.append(Gtk.SeparatorMenuItem())
        for g in gsts:
            cfg_g = self.cfg["grupos"].get(g.name, {})
            sub = Gtk.Menu()
            self._item(sub, "Meter lo que está abierto", lambda *_, n=g.name: self._arm(n))
            if cfg_g.get("abrir"):
                self._item(sub, "Abrir sus programas", lambda *_, n=g.name: self._open(n))
            if g.active:
                if g.frozen:
                    self._item(sub, "Reanudar", lambda *_, n=g.name: self._run(lambda: groups.thaw(n, SRC),
                                                                              f"Grupo {n} reanudado"))
                else:
                    self._item(sub, "Congelar", lambda *_, n=g.name: self._run(lambda: groups.freeze(n, SRC),
                                                                              f"Grupo {n} congelado"))
                self._item(sub, "Cerrar todo el grupo…", lambda *_, n=g.name: self._confirm(
                    f"¿Cerrar el grupo {n}?", "Se cierran todos sus programas. Lo que no hayas guardado se pierde.",
                    lambda: self._run(lambda: groups.stop(n, SRC), f"Grupo {n} cerrado")))
            self._parent(labels["g:" + g.name], sub, "g:" + g.name)
        self.groups_menu.show_all()

    def _parent(self, label: str, sub: Gtk.Menu, key: str) -> None:
        it = Gtk.MenuItem(label=label)
        it.set_submenu(sub)
        self.groups_menu.append(it)
        self.group_labels[key] = it

    # ---------- acciones ----------
    def refresh_now(self) -> None:
        self.tick = 0
        self.update()

    def _run(self, fn, ok_msg: str | None) -> None:
        def work():
            try:
                fn()
                if ok_msg:
                    self._notify("Riendas", ok_msg)
            except Exception as e:  # noqa: BLE001
                self._notify("Riendas: no se pudo", str(e))
            GLib.idle_add(lambda: (self.refresh_now(), False)[1])
        threading.Thread(target=work, daemon=True).start()

    def _arm(self, name: str) -> None:
        def fn():
            moved, errors = groups.arm(name, self.cfg["grupos"][name], source=SRC)
            if errors and not moved:
                raise RuntimeError("; ".join(errors))
            self._notify(f"Grupo {name}", "\n".join(moved) or "No había nada nuevo que meter")
        self._run(fn, None)

    def _open(self, name: str) -> None:
        self._run(lambda: groups.open_apps(name, self.cfg["grupos"][name]), f"Abriendo el grupo {name}")

    def _clean(self) -> None:
        def fn():
            freed = sum(clean.run_user(k) for k in clean.USER_TASKS)
            self._notify("Riendas: limpieza", f"Liberado ~{human(freed)} en cachés y papelera")
        self._confirm("¿Limpiar cachés y vaciar la papelera?",
                      "Se borran las cachés de desarrollo (pip, npm, miniaturas…) y todo lo que hay en la "
                      "papelera. Lo de la papelera no se puede recuperar.", lambda: self._run(fn, None))

    def _history(self) -> None:
        evs = history.read(6)
        if not evs:
            self._notify("Riendas: historial", "Todavía no hay sucesos. Detalle completo: riendas log")
            return
        from datetime import datetime
        body = "\n".join(f"{datetime.fromtimestamp(e['t']):%H:%M} {history.describe(e)}" for e in reversed(evs))
        self._notify("Riendas: últimos sucesos", body + "\n\nTodo: riendas log")

    def _terminal(self, *_):
        try:
            actions.open_ai_terminal()
        except RuntimeError as e:
            self._notify("No se pudo abrir la terminal", str(e))

    def _panic(self, hard: bool) -> None:
        def work():
            msg, _ = actions.panic(self.cfg, hard=hard, source=SRC)
            self._notify("Riendas: pánico", msg, "critical")
            GLib.idle_add(lambda: (self.refresh_now(), False)[1])
        threading.Thread(target=work, daemon=True).start()

    def _confirm(self, title: str, body: str, on_ok) -> None:
        d = Gtk.MessageDialog(message_type=Gtk.MessageType.WARNING, buttons=Gtk.ButtonsType.NONE, text=title)
        d.format_secondary_text(body)
        d.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Sí, hacerlo", Gtk.ResponseType.OK)
        d.set_keep_above(True)
        ok = d.run() == Gtk.ResponseType.OK
        d.destroy()
        if ok:
            on_ok()

    def _confirm_hard(self) -> None:
        self._confirm("¿Pánico fuerte?", "Se paran todos los grupos con límite, se cierran los huérfanos de "
                      "desarrollo y tu proceso más pesado que no esté protegido.", lambda: self._panic(True))

    def _toggle_watch(self, item) -> None:
        on = item.get_active()

        def work():
            try:
                actions.set_watch(on)
            except Exception as e:  # noqa: BLE001
                self._notify("Vigilante", f"No se pudo cambiar: {e}")
            GLib.idle_add(lambda: (self.refresh_now(), False)[1])
        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _notify(title: str, body: str, urgency: str = "normal") -> None:
        from .watch import notify
        notify(title, body, urgency)


def run() -> int:
    Tray()
    try:
        Gtk.main()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(run())
