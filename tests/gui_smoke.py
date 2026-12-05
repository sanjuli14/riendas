"""Prueba de humo de la ventana: construye todo, recorre las páginas y abre diálogos.

Necesita una pantalla (en CI: gtk4-broadwayd). No toca el vigilante ni mata procesos.
Uso:  python3 tests/gui_smoke.py
"""
import sys
import traceback

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from riendas import actions, gui  # noqa: E402

actions.restart_watch_if_active = lambda: False
errors = []
_hook = sys.excepthook
sys.excepthook = lambda *e: (errors.append(e), traceback.print_exception(*e))


class Smoke(gui.App):
    def do_activate(self):
        gui.App.do_activate(self)
        win = self.get_active_window()
        steps = [
            lambda: win.stack.set_visible_child_name("procesos"),
            lambda: win.procs.sel.set_selected(0),
            lambda: win.procs.search.set_text("python"),
            lambda: win.procs.modes.set_selected(1),
            lambda: win.procs.modes.set_selected(2),
            lambda: win.stack.set_visible_child_name("config"),
            lambda: win.settings._rule_row({"match": "x", "max_mem": "1G"}, expanded=True),
            lambda: win.settings.save(),
            lambda: win.stack.set_visible_child_name("limpieza"),
            lambda: win.limit_dialog("Prueba", "cuerpo", lambda *a: None),
            lambda: win.stack.set_visible_child_name("resumen"),
            lambda: win.edit_group(None),
            lambda: self.quit(),
        ]
        for i, fn in enumerate(steps):
            GLib.timeout_add(1200 * (i + 1), lambda fn=fn: (fn(), False)[1])


if __name__ == "__main__":
    print(f"GTK {Gtk.get_major_version()}.{Gtk.get_minor_version()} · "
          f"libadwaita {Adw.get_major_version()}.{Adw.get_minor_version()}")
    Smoke().run([sys.argv[0]])
    if errors:
        print(f"GUI_FAIL: {len(errors)} errores")
        sys.exit(1)
    print("GUI_OK")
