"""Interfaz gráfica de Riendas (GTK4 + libadwaita).

Compatible con libadwaita 1.2+ (Debian 12). En versiones nuevas usa los diálogos modernos.
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk  # noqa: E402

import psutil  # noqa: E402

from . import __version__, actions, clean, configio, groups, history, limits, servicios  # noqa: E402
from .config import DEFAULTS, human, load, parse_size, scaled, total_ram  # noqa: E402
from .procs import (is_protected, kill_tree, listening, mem_status, my_ancestors,  # noqa: E402
                    orphans, snapshot)

APP_ID = "io.github.sanjuli14.Riendas"
DATA = Path(__file__).with_name("data")
MODES = [("procesos", "Todos los procesos"), ("puertos", "Escuchando en puertos"),
         ("huerfanos", "Huérfanos de desarrollo")]
CSS = b"""
.big { font-size: 22pt; font-weight: 800; }
.stat { padding: 16px 18px; }
.stat levelbar { margin-top: 8px; }
.mono { font-family: monospace; }
.cmdline { padding: 8px 12px; }
"""


# ---------- utilidades ----------

def bg(work, done=None):
    """Ejecuta work() en un hilo y done(resultado o excepción) en el hilo de la interfaz."""
    def run():
        try:
            res = work()
        except Exception as e:  # noqa: BLE001
            res = e
        if done:
            GLib.idle_add(lambda: (done(res), False)[1])
    threading.Thread(target=run, daemon=True).start()


def dialog(win, heading: str, body: str = "", responses=(("cancel", "Cancelar"),),
           destructive: str | None = None, suggested: str | None = None, extra=None, on_response=None):
    if hasattr(Adw, "AlertDialog"):
        d = Adw.AlertDialog(heading=heading, body=body)
    else:
        d = Adw.MessageDialog(transient_for=win, heading=heading, body=body)
    for rid, label in responses:
        d.add_response(rid, label)
    if destructive:
        d.set_response_appearance(destructive, Adw.ResponseAppearance.DESTRUCTIVE)
        d.set_default_response("cancel")
    if suggested:
        d.set_response_appearance(suggested, Adw.ResponseAppearance.SUGGESTED)
        d.set_default_response(suggested)
    d.set_close_response("cancel")
    if extra is not None:
        # AlertDialog es estrecho (pensado para avisos): con un formulario dentro, las filas se aplastan
        extra.set_size_request(480, -1)
        if hasattr(d, "set_prefer_wide_layout"):
            d.set_prefer_wide_layout(True)
        d.set_extra_child(extra)
    if on_response:
        d.connect("response", lambda _d, r: on_response(r))
    if hasattr(Adw, "AlertDialog"):
        d.present(win)
    else:
        d.present()
    return d


def full_page(**kw) -> Adw.PreferencesPage:
    """Un PreferencesPage que usa todo el ancho de la ventana. Por dentro centra el contenido con un
    Adw.Clamp de ~600 px y no hay propiedad para cambiarlo, así que se busca ese Clamp y se ensancha."""
    page = Adw.PreferencesPage(**kw)
    pending = [page]
    while pending:
        w = pending.pop()
        if isinstance(w, Adw.Clamp):
            w.set_maximum_size(100_000)
            w.set_tightening_threshold(100_000)
            break
        child = w.get_first_child()
        while child is not None:
            pending.append(child)
            child = child.get_next_sibling()
    return page


def suffix_row(title: str, widget: Gtk.Widget, subtitle: str = "") -> Adw.ActionRow:
    row = Adw.ActionRow(title=title, subtitle=subtitle)
    widget.set_valign(Gtk.Align.CENTER)
    row.add_suffix(widget)
    if isinstance(widget, (Gtk.Switch, Gtk.CheckButton)):
        row.set_activatable_widget(widget)
    return row


def size_entry(value) -> Gtk.Entry:
    e = Gtk.Entry(text=str(value), width_chars=7, max_width_chars=8, xalign=1)
    e.set_tooltip_text(f"Tamaño: 512M, 2G, 1.5G… o un % de tu RAM ({human(total_ram())}): 35%")
    e.connect("changed", lambda w: _mark_size(w))
    return e


def _mark_size(e: Gtk.Entry) -> None:
    try:
        parse_size(e.get_text())
        e.remove_css_class("error")
    except ValueError:
        e.add_css_class("error")


def spin(lo, hi, step, value, digits=0) -> Gtk.SpinButton:
    s = Gtk.SpinButton.new_with_range(lo, hi, step)
    s.set_digits(digits)
    s.set_value(float(value))
    return s


def combo_row(title: str, options: list[tuple[str, str]], current: str, subtitle: str = "") -> Adw.ComboRow:
    row = Adw.ComboRow(title=title, subtitle=subtitle)
    row.set_model(Gtk.StringList.new([label for _, label in options]))
    keys = [k for k, _ in options]
    row.set_selected(keys.index(current) if current in keys else 0)
    row._keys = keys
    return row


def combo_value(row: Adw.ComboRow) -> str:
    return row._keys[row.get_selected()]


# ---------- modelo de la tabla de procesos ----------

class ProcItem(GObject.Object):
    def __init__(self, p, extra: str = "") -> None:
        super().__init__()
        self.pid, self.name, self.rss, self.tree = p.pid, p.name, p.rss, p.tree_rss
        self.cpu, self.user, self.cmd, self.nchildren = p.cpu, p.user, p.cmdline, p.nchildren
        self.cmdline, self.ppid = p.cmdline, p.ppid
        self.extra = extra or p.user


def _ordering(a, b) -> Gtk.Ordering:
    return Gtk.Ordering.SMALLER if a < b else Gtk.Ordering.LARGER if a > b else Gtk.Ordering.EQUAL


# ---------- páginas ----------

class SummaryPage(Gtk.ScrolledWindow):
    def __init__(self, win: "Window") -> None:
        super().__init__(vexpand=True)
        self.win = win
        page = full_page()
        self.set_child(page)

        stats = Gtk.Box(spacing=12, homogeneous=True, margin_top=6)
        self.ram = self._stat(stats, "Memoria RAM")
        self.swap = self._stat(stats, "Swap")
        self.groups_stat = self._stat(stats, "En grupos con límite")
        g = Adw.PreferencesGroup()
        g.add(stats)
        page.add(g)

        self.scopes_group = Adw.PreferencesGroup(
            title="Grupos con límite",
            description="Todo lo que corre dentro de un grupo cuenta para su límite, incluidos los nietos.")
        new = Gtk.Button(label="Abrir terminal IA", valign=Gtk.Align.CENTER)
        new.add_css_class("suggested-action")
        new.connect("clicked", lambda *_: win.open_terminal())
        self.scopes_group.set_header_suffix(new)
        self.empty = Adw.ActionRow(title="No hay grupos activos",
                                   subtitle="Abre una terminal IA o pon un límite desde la pestaña Procesos.")
        self.scopes_group.add(self.empty)
        self.scope_rows: dict[str, Adw.ActionRow] = {}
        page.add(self.scopes_group)

        self.wg_group = Adw.PreferencesGroup(
            title="Grupos de trabajo",
            description="Varios programas (p. ej. Android Studio, VS Code, Claude y el navegador) con un límite "
                        "conjunto. Se congelan, reanudan o cierran juntos.")
        hdr = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        self.browser_btn = Gtk.Button(label="Limitar el navegador",
                                      tooltip_text="Grupo listo para el navegador con el 40 % de tu RAM")
        self.browser_btn.connect("clicked", lambda *_: win.browser_group())
        newg = Gtk.Button(label="Nuevo grupo…")
        newg.connect("clicked", lambda *_: win.edit_group(None))
        hdr.append(self.browser_btn)
        hdr.append(newg)
        self.wg_group.set_header_suffix(hdr)
        self.wg_empty = Adw.ActionRow(title="No hay grupos de trabajo",
                                      subtitle="Crea uno con los programas que sueles tener abiertos a la vez.")
        self.wg_group.add(self.wg_empty)
        self.wg_rows: dict[str, Adw.ActionRow] = {}
        page.add(self.wg_group)

        svc = Adw.PreferencesGroup(title="Vigilante y bandeja")
        self.watch_sw = Gtk.Switch()
        self.watch_row = suffix_row("Vigilante activo", self.watch_sw,
                                    "Aplica las reglas y actúa si la RAM se agota. Arranca con tu sesión.")
        self._watch_handler = self.watch_sw.connect("notify::active", self._toggle_watch)
        svc.add(self.watch_row)
        self.tray_sw = Gtk.Switch(active=actions.tray_autostart())
        self.tray_sw.connect("notify::active", self._toggle_tray)
        svc.add(suffix_row("Ícono en la bandeja al iniciar sesión", self.tray_sw,
                           "Muestra la RAM junto al reloj, con pánico y accesos rápidos. "
                           "En GNOME necesita la extensión AppIndicator."))
        tray_now = Gtk.Button(label="Abrir ahora")
        tray_now.connect("clicked", lambda *_: actions.spawn(["tray"]))
        svc.add(suffix_row("Bandeja", tray_now))
        page.add(svc)

        sysg = Adw.PreferencesGroup(
            title="Para PCs con poca RAM",
            description="Ajustes del sistema que más se notan con 8 GB o menos. Piden contraseña.")
        self.zram_btn = Gtk.Button(label="…", valign=Gtk.Align.CENTER, sensitive=False)
        self.zram_btn.connect("clicked", lambda *_: self._toggle_system("zram"))
        self.zram_row = suffix_row("zram: swap comprimida en la RAM", self.zram_btn,
                                   "Cabe unas 3 veces más y es mucho más rápida que la swap en disco.")
        sysg.add(self.zram_row)
        self.prot_btn = Gtk.Button(label="…", valign=Gtk.Align.CENTER, sensitive=False)
        self.prot_btn.connect("clicked", lambda *_: self._toggle_system("proteger"))
        self.prot_row = suffix_row("Proteger el escritorio", self.prot_btn,
                                   "Si falta RAM, se la quita a los programas antes que al escritorio.")
        sysg.add(self.prot_row)
        self.sys_state = {}
        page.add(sysg)
        self.refresh_system()

        danger = Adw.PreferencesGroup(title="Emergencia")
        b1 = Gtk.Button(label="Pánico")
        b1.add_css_class("destructive-action")
        b1.connect("clicked", lambda *_: win.panic(False))
        danger.add(suffix_row("Parar todos los grupos con límite", b1,
                              "La IA y todo lo que lanzó se cierran de golpe."))
        b2 = Gtk.Button(label="Pánico fuerte")
        b2.add_css_class("destructive-action")
        b2.connect("clicked", lambda *_: win.panic(True))
        danger.add(suffix_row("Además, cerrar huérfanos y tu proceso más pesado", b2,
                              "Nunca toca el escritorio, las terminales ni los protegidos."))
        page.add(danger)

    def _stat(self, box: Gtk.Box, title: str):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        card.add_css_class("card")
        card.add_css_class("stat")
        t = Gtk.Label(label=title, xalign=0)
        t.add_css_class("dim-label")
        v = Gtk.Label(label="…", xalign=0)
        v.add_css_class("big")
        s = Gtk.Label(label="", xalign=0)
        s.add_css_class("dim-label")
        bar = Gtk.LevelBar(min_value=0, max_value=1)
        bar.add_offset_value(Gtk.LEVEL_BAR_OFFSET_LOW, 0.70)
        bar.add_offset_value(Gtk.LEVEL_BAR_OFFSET_HIGH, 0.88)
        bar.add_offset_value(Gtk.LEVEL_BAR_OFFSET_FULL, 1.0)
        for w in (t, v, s, bar):
            card.append(w)
        box.append(card)
        return v, s, bar

    def collect(self):
        vm, sw = mem_status()
        return (vm, sw, limits.list_scopes(), actions.watch_active(), actions.watch_installed(),
                groups.all_status(self.win.cfg))

    def apply(self, data) -> None:
        if isinstance(data, Exception):
            return
        vm, sw, scopes, active, installed, gsts = data
        v, s, bar = self.ram
        used = vm.total - vm.available
        v.set_label(f"{human(used)} de {human(vm.total)}")
        s.set_label(f"{vm.percent:.0f} % en uso · {human(vm.available)} disponibles")
        bar.set_value(used / vm.total)
        v, s, bar = self.swap
        if sw.total:
            v.set_label(f"{human(sw.used)} de {human(sw.total)}")
            s.set_label(f"{sw.percent:.0f} % en uso")
            bar.set_value(sw.used / sw.total)
        else:
            v.set_label("Sin swap")
            s.set_label("")
            bar.set_value(0)
        v, s, bar = self.groups_stat
        total = sum(x.mem_current or 0 for x in scopes)
        v.set_label(human(total) if scopes else "0")
        s.set_label(f"{len(scopes)} grupo{'s' if len(scopes) != 1 else ''} · "
                    f"{sum(x.nprocs for x in scopes)} procesos")
        bar.set_value(min(1, total / vm.total))

        current = {x.unit: x for x in scopes}
        for unit in list(self.scope_rows):
            if unit not in current:
                self.scopes_group.remove(self.scope_rows.pop(unit))
        for unit, sc in current.items():
            row = self.scope_rows.get(unit)
            if row is None:
                row = Adw.ActionRow(title=unit)
                fr = Gtk.Button(icon_name="media-playback-pause-symbolic", valign=Gtk.Align.CENTER,
                                tooltip_text="Congelar / reanudar sin perder el trabajo")
                fr.connect("clicked", lambda _b, u=unit: self.win.toggle_freeze_scope(u))
                row.add_suffix(fr)
                row._freeze_btn = fr
                lim = Gtk.Button(label="Límite…", valign=Gtk.Align.CENTER)
                lim.connect("clicked", lambda _b, u=unit: self.win.change_scope_limit(u))
                stop = Gtk.Button(icon_name="process-stop-symbolic", valign=Gtk.Align.CENTER,
                                  tooltip_text="Parar el grupo y todo lo que tiene dentro")
                stop.add_css_class("destructive-action")
                stop.connect("clicked", lambda _b, u=unit: self.win.stop_scope(u))
                row.add_suffix(lim)
                row.add_suffix(stop)
                self.scopes_group.add(row)
                self.scope_rows[unit] = row
            row.set_subtitle(("❄ CONGELADO · " if sc.frozen else "") +
                             f"{sc.nprocs} procesos · usa {human(sc.mem_current)} · "
                             f"freno {human(sc.mem_high)} · máx {human(sc.mem_max)}"
                             + (f" · CPU {sc.cpu_quota} %" if sc.cpu_quota else "")
                             + (f"\n⚠ {sc.brakes()}: puede ir a tirones" if sc.brakes() else ""))
            row._freeze_btn.set_icon_name("media-playback-start-symbolic" if sc.frozen
                                          else "media-playback-pause-symbolic")
            row._scope = sc
        self.empty.set_visible(not current)
        self._apply_groups(gsts)

        self.watch_row.set_sensitive(installed)
        if not installed:
            self.watch_row.set_subtitle("El servicio riendas-watch no está instalado.")
        self.watch_sw.handler_block(self._watch_handler)
        self.watch_sw.set_active(active)
        self.watch_sw.handler_unblock(self._watch_handler)

    # --- ajustes de sistema (se leen al abrir y tras cambiarlos: no hace falta cada 2 s) ---
    def refresh_system(self) -> None:
        from . import sistema
        bg(lambda: (sistema.zram_status(), sistema.protect_status()), self._apply_system)

    def _apply_system(self, res) -> None:
        if isinstance(res, Exception):
            return
        zs, ps = res
        self.sys_state = {"zram": zs.active, "proteger": ps.active}
        self.zram_row.set_subtitle(f"Ahora: {zs.text()}. Cabe unas 3 veces más y es mucho más rápida "
                                   "que la swap en disco.")
        self.zram_btn.set_label("Quitar" if zs.active else "Activar")
        self.zram_btn.set_sensitive(True)
        if not ps.units:
            self.prot_row.set_subtitle("No disponible en este escritorio (hace falta GNOME o KDE con systemd).")
            self.prot_btn.set_sensitive(False)
            return
        self.prot_row.set_subtitle(f"Ahora: {ps.text()}. Si falta RAM, se la quita a los programas antes "
                                   "que al escritorio.")
        self.prot_btn.set_label("Quitar" if ps.active else "Activar")
        self.prot_btn.set_sensitive(True)

    def _toggle_system(self, what: str) -> None:
        from . import sistema
        on = not self.sys_state.get(what)
        self.zram_btn.set_sensitive(False)
        self.prot_btn.set_sensitive(False)

        def work():
            if what == "zram":
                if not on and not sistema.zram_is_ours():
                    raise RuntimeError("tu zram está configurada a mano; Riendas no la toca")
                rc = sistema.zram_set(on)
            else:
                rc = sistema.protect_system(on)
                if rc == 0:
                    sistema.protect_user(on)
            if rc != 0:
                raise RuntimeError("no se aplicó (¿cancelaste la contraseña?)")
        name = "zram" if what == "zram" else "Protección del escritorio"
        bg(work, lambda r: (self.win.toast(f"✘ {name}: {r}" if isinstance(r, Exception) else
                                           f"{name} {'activada' if on else 'quitada'}"), self.refresh_system()))

    def _apply_groups(self, gsts) -> None:
        current = {g.name: g for g in gsts}
        for name in list(self.wg_rows):
            if name not in current:
                self.wg_group.remove(self.wg_rows.pop(name))
        for name, st in current.items():
            row = self.wg_rows.get(name)
            if row is None:
                row = Adw.ActionRow(title=name)
                btns = {}
                for key, icon, tip in (
                        ("arm", "list-add-symbolic", "Meter en el grupo lo que está abierto"),
                        ("freeze", "media-playback-pause-symbolic", "Congelar / reanudar sin perder nada"),
                        ("edit", "document-edit-symbolic", "Editar el grupo"),
                        ("stop", "process-stop-symbolic", "Cerrar todos los programas del grupo")):
                    b = Gtk.Button(icon_name=icon, valign=Gtk.Align.CENTER, tooltip_text=tip)
                    b.add_css_class("flat" if key != "stop" else "destructive-action")
                    row.add_suffix(b)
                    btns[key] = b
                btns["arm"].connect("clicked", lambda _b, n=name: self.win.group_action(n, "arm"))
                btns["freeze"].connect("clicked", lambda _b, n=name: self.win.group_action(n, "freeze"))
                btns["edit"].connect("clicked", lambda _b, n=name: self.win.edit_group(n))
                btns["stop"].connect("clicked", lambda _b, n=name: self.win.group_action(n, "stop"))
                row._btns = btns
                self.wg_group.add(row)
                self.wg_rows[name] = row
            row._status = st
            procs = ", ".join(self.win.cfg["grupos"].get(name, {}).get("procesos", []))
            if st.frozen:
                state = "❄ CONGELADO"
            elif st.active:
                state = f"{st.nprocs} procesos · usa {human(st.mem_current)}"
            else:
                state = "Vacío"
            lim = f" · máx {human(st.mem_max)}" if st.mem_max else ""
            out = f" · {len(st.outside)} abiertos fuera" if st.outside else ""
            warn = f"\n⚠ {st.brakes}: puede ir a tirones" if st.brakes else ""
            row.set_subtitle(GLib.markup_escape_text(f"{state}{lim}{out}{warn}\n{procs}"))
            row._btns["freeze"].set_icon_name("media-playback-start-symbolic" if st.frozen
                                              else "media-playback-pause-symbolic")
            row._btns["freeze"].set_sensitive(st.active)
            row._btns["stop"].set_sensitive(st.active)
            row._btns["arm"].set_sensitive(bool(st.outside) or not st.active)
        self.wg_empty.set_visible(not current)
        self.browser_btn.set_visible("navegador" not in self.win.cfg.get("grupos", {}))

    def _toggle_watch(self, sw, _p) -> None:
        on = sw.get_active()
        bg(lambda: actions.set_watch(on),
           lambda r: self.win.toast(f"✘ {r}" if isinstance(r, Exception)
                                    else ("Vigilante activado" if on else "Vigilante desactivado")))

    def _toggle_tray(self, sw, _p) -> None:
        try:
            actions.set_tray_autostart(sw.get_active())
        except OSError as e:
            self.win.toast(f"✘ {e}")


class ProcessesPage(Gtk.Box):
    def __init__(self, win: "Window") -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.mode = "procesos"
        self.text = ""

        bar = Gtk.Box(spacing=8, margin_top=8, margin_bottom=8, margin_start=12, margin_end=12)
        self.search = Gtk.SearchEntry(placeholder_text="Filtrar por nombre o comando", hexpand=True)
        self.search.connect("search-changed", self._on_search)
        self.modes = Gtk.DropDown.new_from_strings([label for _, label in MODES])
        self.modes.connect("notify::selected", self._on_mode)
        bar.append(self.search)
        bar.append(self.modes)
        self.btn_term = Gtk.Button(label="Terminar")
        self.btn_term.connect("clicked", lambda *_: self.kill(False))
        self.btn_kill = Gtk.Button(label="Forzar")
        self.btn_kill.add_css_class("destructive-action")
        self.btn_kill.connect("clicked", lambda *_: self.kill(True))
        self.btn_limit = Gtk.Button(label="Limitar…")
        self.btn_limit.connect("clicked", lambda *_: self.limit())
        for b in (self.btn_term, self.btn_kill, self.btn_limit):
            b.set_sensitive(False)
            bar.append(b)
        self.append(bar)

        self.store = Gio.ListStore.new(ProcItem)
        self.filter = Gtk.CustomFilter.new(self._match, None)
        filtered = Gtk.FilterListModel.new(self.store, self.filter)
        self.view = Gtk.ColumnView(reorderable=False, show_row_separators=False)
        self.view.add_css_class("data-table")
        self.sorted = Gtk.SortListModel.new(filtered, self.view.get_sorter())
        self.sel = Gtk.SingleSelection(model=self.sorted, autoselect=False, can_unselect=True)
        self.sel.connect("notify::selected", lambda *_: self._on_select())
        self.view.set_model(self.sel)
        self.view.connect("activate", lambda *_: self.kill(False))

        cols = [
            ("PID", lambda i: str(i.pid), lambda i: i.pid, False, 1),
            ("Nombre", lambda i: i.name, lambda i: i.name.lower(), False, 0),
            ("RAM", lambda i: human(i.rss), lambda i: i.rss, False, 1),
            ("Árbol", lambda i: human(i.tree), lambda i: i.tree, False, 1),
            ("CPU %", lambda i: f"{i.cpu:.0f}", lambda i: i.cpu, False, 1),
            ("Usuario", lambda i: i.extra, lambda i: i.extra, False, 0),
            ("Comando", lambda i: i.cmd, lambda i: i.cmd, True, 0),
        ]
        self.columns = {}
        for title, text, key, expand, xalign in cols:
            col = Gtk.ColumnViewColumn.new(title, self._factory(text, xalign))
            col.set_sorter(Gtk.CustomSorter.new(lambda a, b, _d, k=key: _ordering(k(a), k(b)), None))
            col.set_resizable(True)
            col.set_expand(expand)
            self.view.append_column(col)
            self.columns[title] = col
        self.view.sort_by_column(self.columns["RAM"], Gtk.SortType.DESCENDING)

        sc = Gtk.ScrolledWindow(vexpand=True)
        sc.set_child(self.view)
        self.append(sc)
        self.detail = Gtk.Label(xalign=0, wrap=True, selectable=True, lines=3, ellipsize=3,
                                label="Selecciona un proceso. Doble clic o Enter para terminarlo.")
        self.detail.add_css_class("cmdline")
        self.detail.add_css_class("dim-label")
        self.append(self.detail)

    @staticmethod
    def _factory(text, xalign):
        f = Gtk.SignalListItemFactory()

        def setup(_f, li):
            lab = Gtk.Label(xalign=xalign, ellipsize=3)  # PANGO_ELLIPSIZE_END
            li.set_child(lab)

        def bind(_f, li):
            li.get_child().set_text(" ".join(text(li.get_item()).split()))
        f.connect("setup", setup)
        f.connect("bind", bind)
        return f

    def _match(self, item, *_):
        if not self.text:
            return True
        return self.text in item.name.lower() or self.text in item.cmd.lower()

    def _on_search(self, entry) -> None:
        self.text = entry.get_text().strip().lower()
        self.filter.changed(Gtk.FilterChange.DIFFERENT)

    def _on_mode(self, dd, _p) -> None:
        self.mode = MODES[dd.get_selected()][0]
        self.columns["Usuario"].set_title("Usuario" if self.mode == "procesos" else "Puertos")
        self.win.refresh(now=True)

    def selected(self):
        return self.sel.get_selected_item()

    def _on_select(self) -> None:
        it = self.selected()
        for b in (self.btn_term, self.btn_kill, self.btn_limit):
            b.set_sensitive(it is not None)
        if it is None:
            self.detail.set_label("Selecciona un proceso. Doble clic o Enter para terminarlo.")
        else:
            cmd = " ".join(it.cmd.split())[:600]
            self.detail.set_label(f"PID {it.pid} · {it.nchildren} hijos · árbol {human(it.tree)}\n{cmd}")

    def collect(self):
        mode = self.mode
        procs = snapshot()
        if mode == "procesos":
            procs.sort(key=lambda p: p.rss, reverse=True)
            return mode, [(p, "") for p in procs[:400]]
        lp = listening()
        if mode == "puertos":
            return mode, [(p, ", ".join(lp[p.pid])) for p in procs if p.pid in lp]
        return mode, [(p, ", ".join(lp.get(p.pid, [])) or "-") for p in orphans(procs)]

    def apply(self, data) -> None:
        if isinstance(data, Exception):
            self.win.toast(f"✘ {data}")
            return
        mode, rows = data
        if mode != self.mode:
            return
        prev = self.selected()
        prev_pid = prev.pid if prev else None
        self.store.splice(0, self.store.get_n_items(), [ProcItem(p, extra) for p, extra in rows])
        if prev_pid is not None:
            for i in range(self.sorted.get_n_items()):
                if self.sorted.get_item(i).pid == prev_pid:
                    self.sel.set_selected(i)
                    break
        self._on_select()

    def kill(self, force: bool) -> None:
        it = self.selected()
        if it is None:
            return
        cfg = self.win.cfg
        if is_protected(it, cfg["protected"]["names"], my_ancestors()):
            self.win.toast(f"{it.name} está protegido. Quítalo de la lista en Configuración si de verdad quieres.")
            return
        how = "Forzar el cierre" if force else "Terminar"

        def go(r):
            if r != "ok":
                return
            bg(lambda: kill_tree(it.pid, force=force), lambda res: self._killed(it, res))
        dialog(self.win, f"¿{how} {it.name}?",
               f"PID {it.pid} y sus {it.nchildren} hijos. Liberaría unos {human(it.tree)}.\n\n{it.cmd[:200]}",
               responses=(("cancel", "Cancelar"), ("ok", how)), destructive="ok", on_response=go)

    def _killed(self, it, res) -> None:
        if isinstance(res, psutil.NoSuchProcess):
            self.win.toast(f"{it.name} ya no existe")
        elif isinstance(res, Exception):
            self.win.toast(f"✘ {res}")
        else:
            msg = f"{it.name}: {res.ended}/{res.targeted} procesos cerrados (~{human(res.freed)})"
            if res.survivors or res.denied:
                msg += f". Quedan {len(res.survivors) + len(res.denied)}"
            self.win.toast(msg)
        self.win.refresh(now=True)

    def limit(self) -> None:
        it = self.selected()
        if it is None:
            return
        self.win.limit_dialog(f"Limitar {it.name}", f"PID {it.pid} y sus hijos. Ahora usan {human(it.tree)}.",
                              lambda mx, cpu: self._do_limit(it, mx, cpu))

    def _do_limit(self, it, mx: int, cpu: int | None) -> None:
        def work():
            high = int(mx * 0.85)
            unit = limits.unit_of_pid(it.pid)
            if unit:
                limits.set_limit(unit, mem_max=mx, mem_high=high, cpu=cpu)
                return f"{unit}: máximo {human(mx)}"
            pids = [it.pid] + [c.pid for c in psutil.Process(it.pid).children(recursive=True)]
            unit = limits.adopt(pids, mem_max=mx, mem_high=high, cpu=cpu, label=it.name)
            return f"{len(pids)} procesos movidos a {unit} (máx {human(mx)})"
        bg(work, lambda r: (self.win.toast(f"✘ {r}" if isinstance(r, Exception) else r), self.win.refresh(now=True)))


class SettingsPage(Gtk.Box):
    def __init__(self, win: "Window") -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        self.append(self.holder)
        ab = Gtk.ActionBar()
        self.status = Gtk.Label(label="", xalign=0)
        self.status.add_css_class("dim-label")
        ab.pack_start(self.status)
        save = Gtk.Button(label="Guardar")
        save.add_css_class("suggested-action")
        save.connect("clicked", lambda *_: self.save())
        revert = Gtk.Button(label="Descartar cambios")
        revert.connect("clicked", lambda *_: self.build())
        ab.pack_end(save)
        ab.pack_end(revert)
        self.append(ab)
        self.build()

    def build(self) -> None:
        child = self.holder.get_first_child()
        if child:
            self.holder.remove(child)
        try:
            cfg = configio.load_editable()
            self.status.set_label(str(configio.CONFIG_FILE))
        except Exception as e:  # noqa: BLE001
            cfg = configio.load_editable(Path("/nonexistent"))
            self.status.set_label(f"No pude leer la configuración ({e}); se muestran los valores de fábrica")
        page = full_page(vexpand=True)
        self.holder.append(page)

        ai = cfg["ai"]
        g = Adw.PreferencesGroup(title="Terminal IA",
                                 description="Límites por defecto de «riendas ia» y «riendas run».")
        self.mem_max, self.mem_high, self.swap_max = (size_entry(ai["mem_max"]), size_entry(ai["mem_high"]),
                                                      size_entry(ai["swap_max"]))
        self.cpu = spin(0, 6400, 50, 0 if limits.is_auto(ai["cpu"]) else int(ai["cpu"] or 0))
        self.tasks = spin(0, 100000, 256, ai.get("tasks") or 0)
        g.add(suffix_row("RAM máxima", self.mem_max, f"2G o un % de tu RAM ({human(total_ram())}). "
                                                     "Al pasarse, el kernel mata solo ese grupo"))
        g.add(suffix_row("Freno", self.mem_high, "A partir de aquí el grupo se ralentiza"))
        g.add(suffix_row("Swap máxima", self.swap_max, "0 = sin swap, evita que todo se ponga lento"))
        g.add(suffix_row("Tope de CPU (%)", self.cpu,
                         f"0 = automático: {limits.auto_cpu_quota()} % (deja {limits.cpu_reserve()} "
                         "núcleos libres para ti) y menos prioridad que tus programas"))
        g.add(suffix_row("Máximo de procesos", self.tasks, "Frena scripts desbocados y fork bombs (0 = sin límite)"))
        page.add(g)

        w = cfg["watch"]
        g = Adw.PreferencesGroup(title="Vigilante")
        self.interval = spin(0.5, 60, 0.5, w["interval"], digits=1)
        self.min_avail = spin(1, 50, 1, w["min_available_percent"])
        self.emergency = combo_row("Si la RAM se agota", [("kill_largest", "Cerrar lo que más consume"),
                                                          ("notify", "Solo avisar")], w["emergency_action"])
        self.cooldown = spin(1, 600, 1, w["cooldown"])
        self.notify_sw = Gtk.Switch(active=bool(w["notify"]))
        g.add(suffix_row("Revisar cada (segundos)", self.interval))
        g.add(suffix_row("Emergencia si la RAM disponible baja de (%)", self.min_avail))
        g.add(self.emergency)
        g.add(suffix_row("Espera tras una emergencia (segundos)", self.cooldown))
        g.add(suffix_row("Notificaciones de escritorio", self.notify_sw))
        self.leak_min = spin(0, 240, 1, w.get("leak_minutes") or 0)
        self.leak_growth = size_entry(w.get("leak_growth", "1G"))
        self.orphan_min = spin(0, 1440, 5, w.get("orphan_minutes") or 0)
        g.add(suffix_row("Avisar de fugas: crece sin parar durante (min)", self.leak_min, "0 = no vigilar fugas"))
        g.add(suffix_row("…y creció al menos", self.leak_growth))
        g.add(suffix_row("Cerrar servidores de desarrollo huérfanos tras (min)", self.orphan_min,
                         "vite, next dev, uvicorn… que quedaron sin su terminal. 0 = nunca"))
        page.add(g)

        g = Adw.PreferencesGroup(title="Procesos protegidos",
                                 description="Riendas nunca los cierra. Se suman a los de fábrica.")
        self.prot_group = g
        self.prot_rows: list[Adw.ActionRow] = []
        add = Adw.EntryRow(title="Añadir proceso (nombre exacto)")
        add.set_show_apply_button(True)
        add.connect("apply", self._add_protected)
        g.add(add)
        for name in cfg["protected"]["names"]:
            self._protected_row(name)
        fac = Adw.ExpanderRow(title="Protegidos de fábrica",
                              subtitle=f"{len(DEFAULTS['protected']['names'])} procesos del escritorio y el sistema")
        lab = Gtk.Label(label=", ".join(DEFAULTS["protected"]["names"]), wrap=True, xalign=0,
                        margin_top=10, margin_bottom=10, margin_start=12, margin_end=12)
        lab.add_css_class("dim-label")
        fac.add_row(lab)
        g.add(fac)
        page.add(g)

        g = Adw.PreferencesGroup(title="Reglas del vigilante",
                                 description="Si un proceso pasa de su límite varias revisiones seguidas, "
                                             "Riendas actúa.")
        addr = Gtk.Button(label="Añadir regla", valign=Gtk.Align.CENTER)
        addr.connect("clicked", lambda *_: self._rule_row({"match": "", "max_mem": "2G", "action": "term",
                                                           "tree": True, "strikes": 2}, expanded=True))
        g.set_header_suffix(addr)
        self.rules_group = g
        self.rules: list[dict] = []
        for r in cfg["rules"]:
            self._rule_row(r)
        page.add(g)

    def _protected_row(self, name: str) -> None:
        row = Adw.ActionRow(title=name)
        rm = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Quitar")
        rm.add_css_class("flat")
        rm.connect("clicked", lambda *_: (self.prot_group.remove(row), self.prot_rows.remove(row)))
        row.add_suffix(rm)
        self.prot_group.add(row)
        self.prot_rows.append(row)

    def _add_protected(self, entry) -> None:
        name = entry.get_text().strip()
        if name and name not in [r.get_title() for r in self.prot_rows]:
            self._protected_row(name)
        entry.set_text("")

    def _rule_row(self, r: dict, expanded: bool = False) -> None:
        exp = Adw.ExpanderRow(expanded=expanded)
        w = {
            "row": exp,
            "match": Gtk.Entry(text=r.get("match", "") or "", hexpand=True,
                               placeholder_text="node   o   re:^python3?$"),
            "cmdline": Gtk.Entry(text=r.get("cmdline", "") or "", hexpand=True, placeholder_text="opcional"),
            "max_mem": size_entry(r.get("max_mem", "2G")),
            "action": combo_row("Acción", [("term", "Cierre limpio"), ("kill", "Cerrar de inmediato"),
                                           ("ask", "Preguntarme (notificación con botones)"),
                                           ("freeze", "Congelar"), ("notify", "Solo avisar")],
                                r.get("action", "term")),
            "tree": Gtk.Switch(active=bool(r.get("tree", True))),
            "strikes": spin(1, 20, 1, r.get("strikes", 2)),
        }
        exp.add_row(suffix_row("Nombre del proceso", w["match"], "Exacto, o re: para expresión regular"))
        exp.add_row(suffix_row("Texto en el comando", w["cmdline"]))
        exp.add_row(suffix_row("Límite de RAM", w["max_mem"]))
        exp.add_row(w["action"])
        exp.add_row(suffix_row("Contar también sus hijos", w["tree"]))
        exp.add_row(suffix_row("Revisiones seguidas antes de actuar", w["strikes"]))
        rm = Gtk.Button(label="Eliminar regla", halign=Gtk.Align.END, margin_top=8, margin_bottom=8,
                        margin_end=12)
        rm.add_css_class("destructive-action")
        rm.connect("clicked", lambda *_: (self.rules_group.remove(exp), self.rules.remove(w)))
        exp.add_row(rm)

        def title(*_):
            name = w["match"].get_text() or w["cmdline"].get_text() or "Regla nueva"
            extra = f" con «{w['cmdline'].get_text()}»" if w["match"].get_text() and w["cmdline"].get_text() else ""
            exp.set_title(GLib.markup_escape_text(name + extra))
            exp.set_subtitle(f"más de {w['max_mem'].get_text()} → {combo_value(w['action'])}")
        for k in ("match", "cmdline", "max_mem"):
            w[k].connect("changed", title)
        w["action"].connect("notify::selected", title)
        title()
        self.rules_group.add(exp)
        self.rules.append(w)

    def gather(self) -> dict:
        rules = []
        for w in self.rules:
            r = {"match": w["match"].get_text().strip(), "cmdline": w["cmdline"].get_text().strip(),
                 "max_mem": w["max_mem"].get_text().strip(), "action": combo_value(w["action"]),
                 "tree": w["tree"].get_active(), "strikes": w["strikes"].get_value_as_int()}
            rules.append({k: v for k, v in r.items() if v != ""})
        return {
            "ai": {"mem_max": self.mem_max.get_text().strip(), "mem_high": self.mem_high.get_text().strip(),
                   "swap_max": self.swap_max.get_text().strip(),
                   "cpu": self.cpu.get_value_as_int() or "auto",
                   "tasks": self.tasks.get_value_as_int()},
            "watch": {"interval": round(self.interval.get_value(), 1),
                      "min_available_percent": self.min_avail.get_value_as_int(),
                      "emergency_action": combo_value(self.emergency),
                      "cooldown": self.cooldown.get_value_as_int(), "notify": self.notify_sw.get_active(),
                      "leak_minutes": self.leak_min.get_value_as_int(),
                      "leak_growth": self.leak_growth.get_text().strip(),
                      "orphan_minutes": self.orphan_min.get_value_as_int()},
            "protected": {"names": [r.get_title() for r in self.prot_rows]},
            "rules": rules,
        }

    def save(self) -> None:
        try:
            path = configio.save(self.gather())
        except Exception as e:  # noqa: BLE001
            dialog(self.win, "No se guardó", str(e), responses=(("cancel", "Entendido"),))
            return
        self.win.cfg = load()
        self.win.restart_watch(f"Guardado en {path}")


class CleanPage(Gtk.ScrolledWindow):
    def __init__(self, win: "Window") -> None:
        super().__init__(vexpand=True)
        self.win = win
        page = full_page()
        self.set_child(page)
        g = Adw.PreferencesGroup(
            title="Liberar disco",
            description="Linux usa la RAM libre como caché a propósito y la suelta sola. "
                        "Lo que de verdad libera RAM es cerrar o limitar procesos.")
        self.run_btn = Gtk.Button(label="Limpiar seleccionadas", valign=Gtk.Align.CENTER)
        self.run_btn.add_css_class("suggested-action")
        self.run_btn.connect("clicked", lambda *_: self.run())
        g.set_header_suffix(self.run_btn)
        self.checks: dict[str, tuple[Gtk.CheckButton, Adw.ActionRow]] = {}
        for key, t in clean.TASKS.items():
            row = Adw.ActionRow(title=t.desc, subtitle="calculando…")
            chk = Gtk.CheckButton(active=not t.root, valign=Gtk.Align.CENTER)
            row.add_prefix(chk)
            row.set_activatable_widget(chk)
            if t.root:
                tag = Gtk.Label(label="pide contraseña")
                tag.add_css_class("dim-label")
                row.add_suffix(tag)
            g.add(row)
            self.checks[key] = (chk, row)
        page.add(g)
        self.estimated = False

    def estimate(self) -> None:
        if self.estimated:
            return
        self.estimated = True
        for key, (_c, row) in self.checks.items():
            bg(lambda k=key: clean.estimate(k),
               lambda r, row=row: row.set_subtitle("-" if isinstance(r, Exception) or r is None else human(r)))

    def run(self) -> None:
        keys = [k for k, (c, _r) in self.checks.items() if c.get_active()]
        if not keys:
            return
        user = [k for k in keys if not clean.TASKS[k].root]
        root = [k for k in keys if clean.TASKS[k].root]
        if "swap" in root:
            ok, why = clean.swap_safe()
            if not ok:
                root.remove("swap")
                self.win.toast(f"Swap: {why}")

        def work():
            freed = sum(clean.run_user(k) for k in user)
            rc = clean.run_root(root) if root else 0
            return freed, rc
        self.run_btn.set_sensitive(False)

        def done(r):
            self.run_btn.set_sensitive(True)
            self.estimated = False
            self.estimate()
            if isinstance(r, Exception):
                self.win.toast(f"✘ {r}")
                return
            freed, rc = r
            msg = f"Liberado ~{human(freed)}" if user else "Listo"
            if root:
                msg += " · tareas de sistema " + ("hechas" if rc == 0 else "canceladas o con error")
            self.win.toast(msg)
        bg(work, done)


class ServicesPage(Gtk.ScrolledWindow):
    """Radios (Wi-Fi, Bluetooth) y todos los servicios de systemd, con cuánta RAM gasta cada uno.
    Los interruptores de servicios se juntan y se aplican con un botón: una sola contraseña."""

    def __init__(self, win: "Window") -> None:
        super().__init__(vexpand=True)
        self.win = win
        self.loaded = False
        self.loading = False
        self.reload_after = False
        self.pending: dict[tuple[str, bool], bool] = {}
        self.rows: list[Adw.ActionRow] = []
        page = full_page()
        self.set_child(page)

        self.radio_group = Adw.PreferencesGroup(
            title="Radios", description="Apagadas no gastan batería ni despiertan sus servicios. "
                                        "Siguen igual al reiniciar.")
        self.radio_switches: dict[str, tuple[Gtk.Switch, Adw.ActionRow]] = {}
        for key, (_kind, label) in servicios.RADIOS.items():
            sw = Gtk.Switch(valign=Gtk.Align.CENTER)
            row = Adw.ActionRow(title=label)
            row.add_suffix(sw)
            row.set_activatable_widget(sw)
            sw._handler = sw.connect("notify::active", lambda w, _p, k=key: self.toggle_radio(k, w))
            self.radio_group.add(row)
            self.radio_switches[key] = (sw, row)
        page.add(self.radio_group)

        g = Adw.PreferencesGroup(
            title="Servicios",
            description="Programas que arrancan con la PC. Apagar uno lo para ya y no vuelve a arrancar al "
                        "reiniciar. Los imprescindibles no se pueden apagar. Los del sistema piden contraseña.")
        self.apply_btn = Gtk.Button(label="Aplicar cambios", valign=Gtk.Align.CENTER, sensitive=False)
        self.apply_btn.add_css_class("suggested-action")
        self.apply_btn.connect("clicked", lambda *_: self.apply())
        g.set_header_suffix(self.apply_btn)

        bar = Gtk.Box(spacing=8, margin_bottom=12)
        self.search = Gtk.SearchEntry(hexpand=True)
        if self.search.find_property("placeholder-text"):   # GTK 4.10+
            self.search.set_property("placeholder-text", "Buscar servicio")
        self.search.connect("search-changed", lambda *_: self.refilter())
        bar.append(self.search)
        scope = Gtk.Box()
        scope.add_css_class("linked")
        self.btn_sys = Gtk.ToggleButton(label="Sistema", active=True)
        self.btn_user = Gtk.ToggleButton(label="Tu sesión", group=self.btn_sys)
        for b in (self.btn_sys, self.btn_user):
            b.connect("toggled", lambda b: b.get_active() and self.refilter())
            scope.append(b)
        bar.append(scope)
        self.show_off = Gtk.CheckButton(label="Ver apagados")
        self.show_off.connect("toggled", lambda *_: self.refilter())
        bar.append(self.show_off)
        g.add(bar)

        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.list.add_css_class("boxed-list")
        self.list.set_filter_func(self._visible)
        self.list.set_placeholder(Gtk.Label(label="Cargando…", margin_top=18, margin_bottom=18))
        g.add(self.list)
        page.add(g)

    # --- cargar ---
    def load(self, force: bool = False) -> None:
        if self.loading:
            # ya hay una lectura en marcha, pero puede ser de antes del cambio: repetir al terminar
            self.reload_after = self.reload_after or force
            return
        if self.loaded and not force:
            return
        self.loading = True

        def work():
            return servicios.radios(), servicios.list_services(False) + servicios.list_services(True)
        bg(work, self._loaded)

    def _loaded(self, res) -> None:
        self.loading = False
        if self.reload_after:
            self.reload_after = False
            self.load(force=True)
            return
        if isinstance(res, Exception):
            self.win.toast(f"✘ No pude leer los servicios: {res}")
            return
        self.loaded = True
        radios, svcs = res
        self.set_radios(radios)
        self.pending.clear()
        self._update_apply()
        for r in self.rows:
            self.list.remove(r)
        self.rows = [self._row(sv) for sv in svcs]
        for r in self.rows:
            self.list.append(r)
        self.list.set_placeholder(Gtk.Label(label="Nada que mostrar", margin_top=18, margin_bottom=18))

    def set_radios(self, radios) -> None:
        for r in radios:
            sw, row = self.radio_switches[r.key]
            row.set_visible(r.present)
            sw.handler_block(sw._handler)
            sw.set_active(r.on)
            sw.handler_unblock(sw._handler)
            sw.set_sensitive(not r.hard)
            row.set_subtitle("Apagado con el interruptor físico o una tecla (Fn)" if r.hard else "")
        self.radio_group.set_visible(any(r.present for r in radios))

    def _row(self, sv) -> Adw.ActionRow:
        sub = sv.state_text() + (f" · {human(sv.mem)}" if sv.mem else "")
        info = sv.hint or (sv.desc if sv.desc != sv.name else "")
        row = Adw.ActionRow(title=GLib.markup_escape_text(sv.name),
                            subtitle=GLib.markup_escape_text(f"{info}\n{sub}" if info else sub))
        row.set_subtitle_lines(2)
        row._sv = sv
        if sv.can_toggle:
            sw = Gtk.Switch(active=sv.on, valign=Gtk.Align.CENTER)
            sw.connect("notify::active", lambda w, _p, row=row: self.toggle(row, w.get_active()))
            row.add_suffix(sw)
            row.set_activatable_widget(sw)
        else:
            tag = Gtk.Label(label="imprescindible", valign=Gtk.Align.CENTER)
            tag.add_css_class("dim-label")
            row.add_suffix(tag)
        return row

    def _visible(self, row) -> bool:
        sv = row._sv
        if sv.user != self.btn_user.get_active():
            return False
        key = (sv.name, sv.user)
        if not self.show_off.get_active() and not sv.on and key not in self.pending:
            return False
        q = self.search.get_text().strip().lower()
        return not q or q in sv.name.lower() or q in sv.desc.lower() or q in sv.hint.lower()

    def refilter(self) -> None:
        self.list.invalidate_filter()

    # --- cambios ---
    def toggle(self, row, on: bool) -> None:
        sv = row._sv
        key = (sv.name, sv.user)
        if on == sv.on:
            self.pending.pop(key, None)
            row.remove_css_class("accent")
        else:
            self.pending[key] = on
            row.add_css_class("accent")
        self._update_apply()

    def _update_apply(self) -> None:
        n = len(self.pending)
        self.apply_btn.set_sensitive(n > 0)
        self.apply_btn.set_label(f"Aplicar cambios ({n})" if n else "Aplicar cambios")

    def apply(self) -> None:
        if not self.pending:
            return
        changes = dict(self.pending)
        off = [n for (n, _u), on in changes.items() if not on]
        risky = [n for n in off if n in servicios.RISKY]

        def go(r):
            if r != "ok":
                return
            self.apply_btn.set_sensitive(False)

            def done(res):
                if isinstance(res, Exception):
                    self.win.toast(f"✘ {res}")
                elif res:
                    self.win.toast("✘ No se pudo cambiar: " + ", ".join(sorted(res)))
                else:
                    self.win.toast(f"✔ {len(changes)} servicio(s) cambiados")
                self.load(force=True)
            bg(lambda: servicios.apply(changes), done)
        lines = [f"{'Encender' if on else 'Apagar'} {n}" for (n, _u), on in changes.items()]
        body = "\n".join(lines)
        if risky:
            body += "\n\n⚠ " + "\n⚠ ".join(f"{n}: {servicios.HINTS[n]}" for n in risky)
        if any(not u for (_n, u) in changes):
            body += "\n\nLos del sistema piden tu contraseña."
        dialog(self.win, "¿Aplicar estos cambios?", body, responses=(("cancel", "Cancelar"), ("ok", "Aplicar")),
               destructive="ok" if risky else None, suggested=None if risky else "ok", on_response=go)

    def toggle_radio(self, key: str, sw: Gtk.Switch) -> None:
        on = sw.get_active()
        sw.set_sensitive(False)

        def done(res):
            sw.set_sensitive(True)
            label = servicios.RADIOS[key][1]
            if isinstance(res, Exception) or res != 0:
                self.win.toast(f"✘ No se pudo cambiar el {label}")
            else:
                self.win.toast(f"{label} {'encendido' if on else 'apagado'}")
            self.set_radios(servicios.radios())
        bg(lambda: servicios.radio_set(key, on), done)


# ---------- ventana ----------

class Window(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title="Riendas", default_width=1040, default_height=720)
        self.set_size_request(640, 480)
        self.cfg = load()
        self.busy = False

        self.overlay = Adw.ToastOverlay()
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.overlay.set_child(root)
        self.set_content(self.overlay)

        self.stack = Adw.ViewStack(vexpand=True)
        self.summary = SummaryPage(self)
        self.procs = ProcessesPage(self)
        self.settings = SettingsPage(self)
        self.cleaner = CleanPage(self)
        self.services = ServicesPage(self)
        for widget, name, title, icon in (
                (self.summary, "resumen", "Resumen", "utilities-system-monitor-symbolic"),
                (self.procs, "procesos", "Procesos", "view-list-symbolic"),
                (self.services, "servicios", "Servicios", "network-wireless-symbolic"),
                (self.settings, "config", "Configuración", "emblem-system-symbolic"),
                (self.cleaner, "limpieza", "Limpieza", "user-trash-symbolic")):
            self.stack.add_titled_with_icon(widget, name, title, icon)
        self.stack.connect("notify::visible-child-name", lambda *_: self._page_changed())

        header = Adw.HeaderBar()
        sw = Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(sw)
        term = Gtk.Button(tooltip_text="Abrir una terminal con límites para tu agente de IA")
        term.set_child(Adw.ButtonContent(icon_name="utilities-terminal-symbolic", label="Terminal IA"))
        term.connect("clicked", lambda *_: self.open_terminal())
        header.pack_start(term)
        panic = Gtk.Button(label="Pánico", tooltip_text="Parar todos los grupos con límite")
        panic.add_css_class("destructive-action")
        panic.connect("clicked", lambda *_: self.panic(False))
        header.pack_end(panic)
        menu = Gio.Menu()
        menu.append("Acerca de Riendas", "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu))
        root.append(header)
        root.append(self.stack)

        self.refresh(now=True)
        GLib.timeout_add_seconds(2, self._tick)

    # --- refresco en segundo plano ---
    def _tick(self) -> bool:
        if self.is_visible():
            self.refresh()
        return True

    def _page_changed(self) -> None:
        if self.stack.get_visible_child_name() == "limpieza":
            self.cleaner.estimate()
        elif self.stack.get_visible_child_name() == "servicios":
            self.services.load()
        self.refresh(now=True)

    def refresh(self, now: bool = False) -> None:
        if self.busy and not now:
            return
        page = {"resumen": self.summary, "procesos": self.procs}.get(self.stack.get_visible_child_name())
        if page is None:
            return
        self.busy = True

        def done(data):
            self.busy = False
            page.apply(data)
        bg(page.collect, done)

    # --- acciones comunes ---
    def toast(self, text: str) -> None:
        t = Adw.Toast.new(GLib.markup_escape_text(text))
        t.set_timeout(5)
        self.overlay.add_toast(t)

    def open_terminal(self) -> None:
        try:
            name = actions.open_ai_terminal()
            self.toast(f"Terminal IA abierta en {name}")
        except RuntimeError as e:
            self.toast(f"✘ {e}")
        GLib.timeout_add_seconds(2, lambda: (self.refresh(now=True), False)[1])

    def panic(self, hard: bool) -> None:
        body = ("Se paran todos los grupos con límite, se cierran los huérfanos de desarrollo y tu proceso "
                "más pesado que no esté protegido." if hard else
                "Se paran todos los grupos con límite: la IA y todo lo que lanzó.")

        def go(r):
            if r == "ok":
                bg(lambda: actions.panic(self.cfg, hard=hard),
                   lambda res: (self.toast(f"✘ {res}" if isinstance(res, Exception) else res[0]),
                                self.refresh(now=True)))
        dialog(self, "¿Pánico fuerte?" if hard else "¿Pánico?", body,
               responses=(("cancel", "Cancelar"), ("ok", "Parar todo")), destructive="ok", on_response=go)

    def stop_scope(self, unit: str) -> None:
        def go(r):
            if r == "ok":
                bg(lambda: limits.stop_scope(unit),
                   lambda res: (self.toast(f"✘ {res}" if isinstance(res, Exception) else f"Parado {unit}"),
                                self.refresh(now=True)))
        dialog(self, "¿Parar el grupo?", f"{unit}\nSe cierran todos sus procesos.",
               responses=(("cancel", "Cancelar"), ("ok", "Parar")), destructive="ok", on_response=go)

    def restart_watch(self, msg: str | None) -> None:
        """Reinicia el vigilante (si está activo) sin congelar la ventana: systemctl puede tardar."""
        def done(r):
            restarted = r is True
            if msg:
                self.toast(msg + (" · vigilante reiniciado" if restarted else ""))
        bg(actions.restart_watch_if_active, done)

    def toggle_freeze_scope(self, unit: str) -> None:
        sc = getattr(self.summary.scope_rows.get(unit), "_scope", None)
        frozen = bool(sc and sc.frozen)

        def work():
            (limits.thaw if frozen else limits.freeze)(unit)
            history.record("reanudado" if frozen else "congelado", unit, "", "ventana")
        bg(work, lambda r: (self.toast(f"✘ {r}" if isinstance(r, Exception) else
                                       f"{unit} {'reanudado' if frozen else 'congelado'}"), self.refresh(now=True)))

    def group_action(self, name: str, what: str) -> None:
        g = self.cfg["grupos"].get(name)
        row = self.summary.wg_rows.get(name)
        st = getattr(row, "_status", None)
        if g is None:
            return
        if what == "arm":
            def work():
                moved, errors = groups.arm(name, g, source="ventana")
                if errors and not moved:
                    raise RuntimeError("; ".join(errors))
                return f"Grupo {name}: {len(moved)} programas dentro" + (f", {len(errors)} fallaron" if errors else "")
            bg(work, lambda r: (self.toast(f"✘ {r}" if isinstance(r, Exception) else r), self.refresh(now=True)))
        elif what == "freeze":
            frozen = bool(st and st.frozen)
            fn = groups.thaw if frozen else groups.freeze
            bg(lambda: fn(name, "ventana"),
               lambda r: (self.toast(f"✘ {r}" if isinstance(r, Exception) else
                                     f"Grupo {name} {'reanudado' if frozen else 'congelado'}"), self.refresh(now=True)))
        elif what == "stop":
            def go(r):
                if r == "ok":
                    bg(lambda: groups.stop(name, "ventana"),
                       lambda res: (self.toast(f"✘ {res}" if isinstance(res, Exception) else f"Grupo {name} cerrado"),
                                    self.refresh(now=True)))
            dialog(self, f"¿Cerrar el grupo {name}?",
                   f"Se cierran todos sus programas ({st.nprocs if st else '?'} procesos). "
                   "Lo que no hayas guardado se pierde.",
                   responses=(("cancel", "Cancelar"), ("ok", "Cerrar todo")), destructive="ok", on_response=go)

    def browser_group(self) -> None:
        def go(r):
            if r != "ok":
                return
            g = groups.preset("navegador")
            try:
                configio.save_section("grupos", {**self.cfg["grupos"], "navegador": g})
            except Exception as e:  # noqa: BLE001
                self.toast(f"✘ {e}")
                return
            self.cfg = load()
            self.restart_watch(None)

            def work():
                moved, errors = groups.arm("navegador", g, source="ventana")
                if errors and not moved:
                    raise RuntimeError("; ".join(errors))
                return len(moved)
            bg(work, lambda n: (self.toast(f"✘ {n}" if isinstance(n, Exception) else
                                           f"Navegador limitado ({n} dentro ahora; el resto entra al abrirse)"),
                                self.refresh(now=True)))
        dialog(self, "¿Limitar el navegador?",
               f"Se crea el grupo «navegador» con el 40 % de tu RAM ({human(int(total_ram() * 0.4))}). "
               "Si se pasa, el kernel cierra la pestaña que más gasta en vez de congelar la PC. "
               "Funciona con Brave, Chrome, Chromium, Edge, Vivaldi, Opera y Firefox.",
               responses=(("cancel", "Cancelar"), ("ok", "Limitar")), suggested="ok", on_response=go)

    def edit_group(self, name: str | None) -> None:
        g = dict(self.cfg["grupos"].get(name, {})) if name else {}
        box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        box.add_css_class("boxed-list")
        # Los campos de texto largo como EntryRow: el texto ocupa todo el ancho de la fila
        name_e = Adw.EntryRow(title="Nombre (letras, números y _)", text=name or "")
        name_e.set_sensitive(name is None)
        procs_e = Adw.EntryRow(title="Procesos, separados por comas", text=", ".join(g.get("procesos", [])))
        procs_e.set_tooltip_text("Nombre exacto (code, firefox-esr) o re: para buscar en el comando (re:android-studio)")
        open_e = Adw.EntryRow(title="Programas para «abrir» (opcional, separados por comas)",
                              text=", ".join(g.get("abrir", [])))
        mem = size_entry(g.get("mem_max", "70%"))
        auto = Gtk.Switch(active=bool(g.get("auto", True)))
        box.append(name_e)
        box.append(procs_e)
        box.append(suffix_row("RAM máxima del grupo", mem, "2G o un % de tu RAM. El freno se pone al 85 %"))
        box.append(suffix_row("Meter solo lo que abra después", auto, "Lo hace el vigilante"))
        box.append(open_e)

        def split(e):
            return [x.strip() for x in e.get_text().split(",") if x.strip()]

        def go(r):
            if r == "delete":
                gs = {k: v for k, v in self.cfg["grupos"].items() if k != name}
            elif r == "ok":
                n = name_e.get_text().strip()
                try:
                    parse_size(mem.get_text())  # valida
                except ValueError as e:
                    self.toast(str(e))
                    return
                if name is None and n in self.cfg["grupos"]:
                    self.toast(f"Ya existe un grupo «{n}»: edítalo desde su botón o usa otro nombre")
                    return
                new = {**g, "procesos": split(procs_e), "mem_max": mem.get_text().strip(),
                       "auto": auto.get_active()}
                # el freno se recalcula solo si cambió el máximo (respeta un mem_high puesto a mano)
                if not g.get("mem_high") or str(g.get("mem_max")) != mem.get_text().strip():
                    new["mem_high"] = scaled(mem.get_text().strip(), 0.85)
                if split(open_e):
                    new["abrir"] = split(open_e)
                else:
                    new.pop("abrir", None)
                gs = {**self.cfg["grupos"], n: new}
            else:
                return
            try:
                configio.save_section("grupos", gs)
                if r == "ok":
                    groups.apply_limits(n, new)
            except Exception as e:  # noqa: BLE001
                dialog(self, "No se guardó", str(e), responses=(("cancel", "Entendido"),))
                return
            self.cfg = load()
            self.restart_watch("Grupo borrado" if r == "delete" else "Grupo guardado")
            self.refresh(now=True)
        responses = [("cancel", "Cancelar")] + ([("delete", "Borrar")] if name else []) + [("ok", "Guardar")]
        dialog(self, f"Grupo {name}" if name else "Nuevo grupo de trabajo",
               "Mira los nombres de tus programas en la pestaña Procesos. Escribe el nombre exacto "
               "(code, firefox-esr) o re: para buscar en el comando (re:android-studio).", responses=responses,
               suggested="ok", extra=box, on_response=go)

    def change_scope_limit(self, unit: str) -> None:
        row = self.summary.scope_rows.get(unit)
        sc = getattr(row, "_scope", None)
        cur = human(sc.mem_max) if sc and sc.mem_max else self.cfg["ai"]["mem_max"]

        def apply(mx, cpu):
            bg(lambda: limits.set_limit(unit, mem_max=mx, mem_high=int(mx * 0.85), cpu=cpu),
               lambda res: (self.toast(f"✘ {res}" if isinstance(res, Exception) else
                                       f"{unit}: máximo {human(mx)}"), self.refresh(now=True)))
        self.limit_dialog(f"Límite de {unit}", "El freno se pone al 85 % del máximo.", apply, cur)

    def limit_dialog(self, heading: str, body: str, on_ok, current: str | None = None) -> None:
        box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        box.add_css_class("boxed-list")
        mem = size_entry(current or self.cfg["ai"]["mem_max"])
        cpu = spin(0, 6400, 50, 0)
        box.append(suffix_row("RAM máxima", mem))
        box.append(suffix_row("CPU máxima (%)", cpu, "0 = sin cambiar. En navegadores e IDEs un tope de CPU da tirones"))

        def go(r):
            if r != "ok":
                return
            try:
                mx = parse_size(mem.get_text())
            except ValueError as e:
                self.toast(str(e))
                return
            c = cpu.get_value_as_int()
            on_ok(mx, c or None)
        dialog(self, heading, body, responses=(("cancel", "Cancelar"), ("ok", "Aplicar")),
               suggested="ok", extra=box, on_response=go)


class App(Adw.Application):
    def __init__(self) -> None:
        flags = getattr(Gio.ApplicationFlags, "DEFAULT_FLAGS", Gio.ApplicationFlags.FLAGS_NONE)
        super().__init__(application_id=APP_ID, flags=flags)
        about = Gio.SimpleAction.new("about", None)
        about.connect("activate", self._about)
        self.add_action(about)

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        display = Gdk.Display.get_default()
        Gtk.IconTheme.get_for_display(display).add_search_path(str(DATA))
        Gtk.Window.set_default_icon_name(APP_ID)
        css = Gtk.CssProvider()
        if hasattr(css, "load_from_string"):  # GTK 4.12+
            css.load_from_string(CSS.decode())
        else:
            try:
                css.load_from_data(CSS)  # PyGObject con override (Debian 12)
            except TypeError:
                css.load_from_data(CSS, -1)
        Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self) -> None:
        win = self.get_active_window() or Window(self)
        win.present()

    def _about(self, *_):
        kw = dict(application_name="Riendas", application_icon=APP_ID, version=__version__,
                  developer_name="Julio Cesar García García", license_type=Gtk.License.MIT_X11,
                  website="https://github.com/sanjuli14/riendas",
                  issue_url="https://github.com/sanjuli14/riendas/issues",
                  comments="Mantén a raya los procesos que se comen la PC.")
        win = self.get_active_window()
        if hasattr(Adw, "AboutDialog"):
            Adw.AboutDialog(**kw).present(win)
        else:
            Adw.AboutWindow(transient_for=win, **kw).present()


def run() -> int:
    return App().run([sys.argv[0]])
