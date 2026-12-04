"""Ícono de Riendas en la bandeja del sistema (GTK3 + AyatanaAppIndicator).

Es un proceso aparte de la ventana porque GTK3 y GTK4 no pueden convivir en el mismo
proceso, y GTK4 no tiene íconos de bandeja.
"""
from __future__ import annotations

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

from . import actions, limits  # noqa: E402
from .config import human, load  # noqa: E402
from .procs import mem_status  # noqa: E402

DATA = Path(__file__).with_name("data")
ALERT_AVAILABLE_PCT = 15  # el ícono se pone rojo si queda menos RAM disponible que esto


class Tray:
    def __init__(self) -> None:
        self.cfg = load()
        self.ind = AppIndicator.Indicator.new("riendas", "riendas",
                                              AppIndicator.IndicatorCategory.SYSTEM_SERVICES)
        self.ind.set_icon_theme_path(str(DATA))
        self.ind.set_icon_full("riendas", "Riendas")
        self.ind.set_status(AppIndicator.IndicatorStatus.ACTIVE)
        self.ind.set_title("Riendas")

        m = Gtk.Menu()
        self.ram_item = self._item(m, "RAM …", None, sensitive=False)
        self.swap_item = self._item(m, "Swap …", None, sensitive=False)
        self.groups_item = self._item(m, "Grupos con límite: …", None, sensitive=False)
        m.append(Gtk.SeparatorMenuItem())
        self._item(m, "Abrir Riendas", lambda *_: actions.spawn(["gui"]))
        self._item(m, "Abrir terminal IA", self._terminal)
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
        self.ind.set_secondary_activate_target(m.get_children()[4])

        self.busy = False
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

    def update(self) -> bool:
        if self.busy:
            return True
        self.busy = True

        def work():
            try:
                vm, sw = mem_status()
                scopes = limits.list_scopes()
                active = actions.watch_active()
                res = (vm, sw, scopes, active)
            except Exception:  # noqa: BLE001
                res = None
            GLib.idle_add(self._apply, res)
        threading.Thread(target=work, daemon=True).start()
        return True

    def _apply(self, res) -> bool:
        self.busy = False
        if res is None:
            return False
        vm, sw, scopes, active = res
        used = vm.total - vm.available
        self.ram_item.set_label(f"RAM {human(used)} de {human(vm.total)} ({vm.percent:.0f} %)")
        self.swap_item.set_label(f"Swap {human(sw.used)} de {human(sw.total)}" if sw.total else "Sin swap")
        total = sum(s.mem_current or 0 for s in scopes)
        self.groups_item.set_label(f"Grupos con límite: {len(scopes)}" + (f" · {human(total)}" if scopes else ""))
        self.ind.set_label(f"{vm.percent:.0f}%", "100%")
        alert = vm.available / vm.total * 100 < ALERT_AVAILABLE_PCT
        self.ind.set_icon_full("riendas-alerta" if alert else "riendas",
                               "Poca RAM disponible" if alert else "Riendas")
        self.watch_item.handler_block(self._watch_handler)
        self.watch_item.set_active(active)
        self.watch_item.handler_unblock(self._watch_handler)
        return False

    def _terminal(self, *_):
        try:
            actions.open_ai_terminal()
        except RuntimeError as e:
            self._notify("No se pudo abrir la terminal", str(e))

    def _panic(self, hard: bool) -> None:
        def work():
            msg, _ = actions.panic(self.cfg, hard=hard)
            self._notify("Riendas: pánico", msg, "critical")
            GLib.idle_add(lambda: (self.update(), False)[1])
        threading.Thread(target=work, daemon=True).start()

    def _confirm_hard(self) -> None:
        d = Gtk.MessageDialog(message_type=Gtk.MessageType.WARNING, buttons=Gtk.ButtonsType.NONE,
                              text="¿Pánico fuerte?")
        d.format_secondary_text("Se paran todos los grupos con límite, se cierran los huérfanos de desarrollo "
                                "y tu proceso más pesado que no esté protegido.")
        d.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Parar todo", Gtk.ResponseType.OK)
        d.set_keep_above(True)
        ok = d.run() == Gtk.ResponseType.OK
        d.destroy()
        if ok:
            self._panic(True)

    def _toggle_watch(self, item) -> None:
        on = item.get_active()

        def work():
            try:
                actions.set_watch(on)
            except Exception as e:  # noqa: BLE001
                self._notify("Vigilante", f"No se pudo cambiar: {e}")
            GLib.idle_add(lambda: (self.update(), False)[1])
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
