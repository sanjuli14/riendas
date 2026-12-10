"""Pruebas sin efectos en el sistema: no mata, no congela ni crea grupos reales.

Uso:  python3 -m unittest discover -s tests -p 'test_*.py'
"""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TMP = tempfile.mkdtemp(prefix="riendas-test-")
os.environ["XDG_CONFIG_HOME"] = os.path.join(TMP, "cfg")
os.environ["XDG_STATE_HOME"] = os.path.join(TMP, "state")

from riendas import config, configio, groups, history, watch  # noqa: E402
from riendas.procs import MY_USER, Proc  # noqa: E402

G = 1024 ** 3
M = 1024 ** 2


def P(pid, name, rss, cmd=None, ppid=100, user=MY_USER):
    return Proc(pid, ppid, name, user, rss, 0.0, cmd or name, rss, 0)


def cfg(**watch_over):
    c = config.load(Path("/nonexistent"))
    c["watch"].update(watch_over)
    return c


class Profiles(unittest.TestCase):
    def test_profile_overrides_ai(self):
        c = cfg()
        self.assertEqual(config.profile(c, "ligero")["mem_max"], "20%")
        self.assertEqual(config.profile(c, "normal")["mem_max"], c["ai"]["mem_max"])
        self.assertEqual(config.profile(c, None)["tasks"], 4096)
        with self.assertRaises(ValueError):
            config.profile(c, "nope")


class Sizes(unittest.TestCase):
    def test_percent_of_total_ram(self):
        with mock.patch.object(config, "total_ram", return_value=4 * G):
            self.assertEqual(config.parse_size("35%"), int(4 * G * 0.35))
            self.assertEqual(config.parse_size("2G"), 2 * G)
            self.assertEqual(config.size_text("50%"), "50% (2.0G)")
            with self.assertRaises(ValueError):
                config.parse_size("150%")

    def test_scaled_keeps_form(self):
        self.assertEqual(config.scaled("70%", 0.85), "59.5%")
        self.assertEqual(config.scaled("12G", 0.85), "10.2G")
        self.assertEqual(config.scaled("4G", 0.5), "2G")

    def test_defaults_fit_small_pc(self):
        c = cfg()
        with mock.patch.object(config, "total_ram", return_value=4 * G):
            for prof in ("ligero", "normal", "pesado"):
                lim = config.profile(c, prof)
                self.assertLess(config.parse_size(lim["mem_max"]), 4 * G)
                self.assertLess(config.parse_size(lim["mem_high"]), config.parse_size(lim["mem_max"]))


class Cpu(unittest.TestCase):
    def test_auto_quota_leaves_cores_free(self):
        from riendas import limits
        self.assertEqual(limits.auto_cpu_quota(8), 600)
        self.assertEqual(limits.auto_cpu_quota(4), 300)
        self.assertEqual(limits.auto_cpu_quota(2), 100)
        self.assertEqual(limits.auto_cpu_quota(1), 100)
        self.assertEqual(limits.auto_cpu_quota(16), 1200)

    def test_cpu_values(self):
        from riendas import limits
        self.assertIsNone(limits.cpu_quota(0))
        self.assertIsNone(limits.cpu_quota(None))
        self.assertEqual(limits.cpu_quota(250), 250)
        self.assertEqual(limits.cpu_quota("AUTO"), limits.auto_cpu_quota())
        self.assertNotIn("CPUQuota=", " ".join(limits._props(cpu=0)))
        with self.assertRaises(ValueError):
            limits.cpu_quota("mucho")

    def test_defaults_are_auto(self):
        c = cfg()
        for prof in ("ligero", "normal", "pesado"):
            self.assertEqual(config.profile(c, prof)["cpu"], "auto")


class GroupMatching(unittest.TestCase):
    def test_members_roots_and_shells(self):
        g = {"procesos": ["code", "re:android-studio", "claude"]}
        procs = [
            P(10, "code", G, "/usr/share/code/code --type=main", ppid=1),
            P(11, "code", G, "/usr/share/code/code --type=renderer", ppid=10),
            P(12, "claude", G, "claude", ppid=11),                     # hijo de code: va con él
            P(20, "java", 2 * G, "/opt/android-studio/jbr/bin/java -Xmx4g", ppid=1),
            P(30, "bash", M, "bash -c echo android-studio", ppid=1),   # shell: no por su comando
            P(40, "firefox", G, "firefox", ppid=1),
            P(50, "code", G, "code", ppid=1, user="otro"),
        ]
        got = sorted(p.pid for p in groups.members(g, procs))
        self.assertEqual(got, [10, 20])

    def test_validate(self):
        groups.validate("trabajo", {"procesos": ["code"], "mem_max": "12G", "mem_high": "10G"})
        for bad in [("con-guion", {"procesos": ["x"]}), ("ok", {"procesos": ["re:("]}),
                    ("ok", {"procesos": ["x"], "mem_max": "1G", "mem_high": "2G"})]:
            with self.assertRaises(ValueError):
                groups.validate(*bad)


class ConfigRoundTrip(unittest.TestCase):
    def test_save_keeps_groups_and_profiles(self):
        path = Path(TMP) / "rt.toml"
        path.write_text('[ai]\nmem_max = "5G"\nmem_high = "4G"\n\n[watch]\nleak_minutes = 3\n\n'
                        '[perfiles.mio]\nmem_max = "1G"\n\n[grupos.trabajo]\nprocesos = ["code"]\n'
                        'mem_max = "12G"\nauto = true\n')
        # la ventana guarda sin conocer grupos/perfiles ni las claves nuevas de [watch]
        ed = configio.load_editable(path)
        configio.save({"ai": ed["ai"], "watch": {"interval": 3.0}, "protected": {"names": []},
                       "rules": []}, path)
        c = config.load(path)
        self.assertEqual(c["grupos"]["trabajo"]["mem_max"], "12G")
        self.assertTrue(c["grupos"]["trabajo"]["auto"])
        self.assertEqual(c["perfiles"]["mio"]["mem_max"], "1G")
        self.assertEqual(c["perfiles"]["ligero"]["mem_max"], "20%")  # los de fábrica siguen
        self.assertEqual(c["watch"]["leak_minutes"], 3)
        self.assertEqual(c["watch"]["interval"], 3.0)
        configio.save_section("grupos", {}, path)
        self.assertEqual(config.load(path)["grupos"], {})


class Watcher(unittest.TestCase):
    def test_leak_detector(self):
        c = cfg(leak_minutes=2, leak_growth="500M", leak_min_rss="100M", notify=False)
        w = watch.Watcher(c)
        n = w.samples.default_factory().maxlen
        with mock.patch.object(watch.history, "record") as rec:
            for i in range(n):
                w.last_leak_sample = 0
                w.check_leaks([P(7, "fuga", 200 * M + i * 150 * M), P(8, "estable", 300 * M)], set())
            kinds = [c.args[0] for c in rec.call_args_list]
        self.assertEqual(kinds, ["fuga"])
        self.assertIn(7, w.leak_warned)
        self.assertNotIn(8, w.leak_warned)

    def test_orphan_close_only_dev_servers(self):
        c = cfg(orphan_minutes=1, notify=False)
        w = watch.Watcher(c)
        procs = [P(1, "systemd", M, ppid=0),
                 P(60, "node", 100 * M, "node /x/node_modules/.bin/vite --port 3000", ppid=1),
                 P(61, "java", G, "/opt/android-studio/jbr/bin/java", ppid=1)]
        with mock.patch.object(watch, "_act") as act, \
                mock.patch.object(watch.limits, "cgroup_of_pid", return_value="/app.slice/x.scope"):
            w.check_orphans(procs, set())
            act.assert_not_called()
            w.orphan_seen[60] -= 61
            w.check_orphans(procs, set())
        self.assertEqual([a.args[0].pid for a in act.call_args_list], [60])

    def test_ask_rule_and_answers(self):
        c = cfg(notify=False)
        c["rules"] = [{"match": "node", "max_mem": "1G", "action": "ask", "strikes": 1}]
        w = watch.Watcher(c)
        p = P(70, "node", 2 * G)
        with mock.patch.object(w, "_ask_async") as ask:
            w.check_rules([p], set())
            ask.assert_called_once()
            payload = (*ask.call_args.args[4], 123.0)   # + create_time, como lo añade _ask_async
        # "+1G": el límite sube y ya no vuelve a preguntar con 1.5G... pero sí con 2.5G
        w.answers.put((70, "more", payload))
        with mock.patch.object(watch, "_same_process", return_value=True), \
                mock.patch.object(watch.history, "record"):
            w._handle_answers()
        self.assertEqual(w.extra[(70, 0)], G)
        with mock.patch.object(w, "_ask_async") as ask:
            w.check_rules([P(70, "node", int(1.5 * G))], set())
            ask.assert_not_called()
            w.check_rules([P(70, "node", int(2.5 * G))], set())
            ask.assert_called_once()
        # sin respuesta: no vuelve a preguntar durante un rato
        w.answers.put((70, None, payload))
        with mock.patch.object(watch, "_same_process", return_value=True):
            w._handle_answers()
        self.assertTrue(w._quiet(70))

    def test_answer_ignored_if_pid_reused(self):
        w = watch.Watcher(cfg(notify=False))
        w.answers.put((71, "kill", (P(71, "node", 2 * G), "x", 0, G, 123.0)))
        with mock.patch.object(watch, "_same_process", return_value=False), \
                mock.patch.object(watch, "_act") as act:
            w._handle_answers()
        act.assert_not_called()

    def test_freeze_happens_once(self):
        c = cfg(notify=False)
        c["rules"] = [{"match": "node", "max_mem": "1G", "action": "freeze", "strikes": 1}]
        w = watch.Watcher(c)
        p = P(72, "node", 2 * G)
        with mock.patch.object(watch, "_act") as act:
            for _ in range(3):
                w.check_rules([p], set())
        self.assertEqual(act.call_count, 1)
        # "Congelar" como respuesta a "ask": tampoco vuelve a preguntar
        c["rules"][0]["action"] = "ask"
        w = watch.Watcher(c)
        w.answers.put((72, "freeze", (p, "x", 0, G, 123.0)))
        with mock.patch.object(watch, "_same_process", return_value=True), \
                mock.patch.object(watch, "_act"):
            w._handle_answers()
        with mock.patch.object(w, "_ask_async") as ask:
            w.check_rules([p], set())
            ask.assert_not_called()
        # si alguien lo reanuda a mano o termina, se olvida
        with mock.patch.object(watch, "_is_stopped", return_value=False):
            w._forget_gone([p])
        self.assertNotIn(72, w.frozen)

    def test_forget_gone_pids(self):
        w = watch.Watcher(cfg(notify=False))
        w.ignored, w.notified, w.extra = {5, 6}, {5}, {(5, 0): G, (6, 0): G}
        w._forget_gone([P(6, "x", M)])
        self.assertEqual((w.ignored, w.notified, set(w.extra)), ({6}, set(), {(6, 0)}))


class History(unittest.TestCase):
    def test_record_and_read(self):
        history.record("cerrado", "vite (1)", "prueba", "cli", freed=G)
        ev = history.read(1)[-1]
        self.assertEqual(ev["kind"], "cerrado")
        self.assertIn("1.0G", history.describe(ev))
        self.assertTrue(history.read(since=time.time() - 60))


class BrowserPreset(unittest.TestCase):
    def test_matches_browsers_not_others(self):
        g = groups.preset("navegador")
        groups.validate("navegador", g)
        procs = [P(10, "brave", G, "/opt/brave.com/brave/brave", ppid=1),
                 P(11, "brave", G, "/opt/brave.com/brave/brave --type=renderer", ppid=10),
                 P(20, "firefox-esr", G, ppid=1), P(30, "code", G, ppid=1),
                 P(40, "bash", M, "bash -c brave", ppid=1)]
        self.assertEqual(sorted(p.pid for p in groups.members(g, procs)), [10, 20])
        self.assertEqual(groups.browsers_running(procs), ["brave", "firefox-esr"])


class Snapshot(unittest.TestCase):
    def test_sees_itself_with_parent_and_ram(self):
        from riendas import procs
        me = {p.pid: p for p in procs.snapshot()}[os.getpid()]
        self.assertEqual(me.ppid, os.getppid())
        self.assertGreater(me.rss, 1 * M)
        self.assertEqual(me.user, MY_USER)
        self.assertIn("python", me.cmdline)


class Sistema(unittest.TestCase):
    def test_zram_status_parsing(self):
        from riendas import sistema
        swaps = ("Filename Type Size Used Priority\n/dev/zram0 partition 4194300 1048576 100\n"
                 "/swapfile file 2097148 0 -2\n")
        real = Path.read_text

        def fake(self, *a, **k):
            name = str(self)
            if name == "/proc/swaps":
                return swaps
            if name.endswith("comp_algorithm"):
                return "lzo lz4 [zstd]\n"
            if name.endswith("mm_stat"):
                return "3000 1000 1200 0 0 0 0 0 0\n"
            return real(self, *a, **k)
        with mock.patch.object(Path, "read_text", fake):
            st = sistema.zram_status()
        self.assertTrue(st.active)
        self.assertEqual((st.algorithm, st.ratio, st.disk_swap), ("zstd", 3.0, 2097148 * 1024))

    def test_protect_user_writes_and_removes_dropins(self):
        from riendas import sistema
        tmp = Path(tempfile.mkdtemp())
        calls = []
        with mock.patch.object(sistema, "USER_UNIT_DIR", tmp), \
                mock.patch.object(sistema, "session_units",
                                  return_value={"org.gnome.Shell@wayland.service": 300 * M}), \
                mock.patch.object(sistema, "_systemctl", side_effect=lambda *a, **k: calls.append(a)):
            self.assertEqual(sistema.protect_user(True), ["org.gnome.Shell@wayland.service"])
            f = tmp / "org.gnome.Shell@wayland.service.d" / sistema.DROPIN
            self.assertIn(f"MemoryLow={300 * M}", f.read_text())
            self.assertIn(("set-property", "--runtime", "org.gnome.Shell@wayland.service",
                           f"MemoryLow={300 * M}"), calls)
            sistema.protect_user(False)
            self.assertFalse(f.exists())

    def test_root_helper_zram_respects_manual_config(self):
        from riendas import root_helper as rh
        tmp = Path(tempfile.mkdtemp())
        conf, sysctl = tmp / "zram-generator.conf", tmp / "zram.conf"
        conf.write_text("[zram0]\nzram-size = ram\n")   # configurado a mano
        with mock.patch.object(rh, "ZRAM_CONF", str(conf)), mock.patch.object(rh, "ZRAM_SYSCTL", str(sysctl)), \
                mock.patch.object(rh, "ZRAM_GENERATOR", "/"), \
                mock.patch.object(rh.subprocess, "call", return_value=0) as call:
            self.assertEqual(rh.zram_on(), 0)
            self.assertEqual(conf.read_text(), "[zram0]\nzram-size = ram\n")   # no lo pisó
            self.assertIn("vm.page-cluster = 0", sysctl.read_text())
            self.assertEqual(rh.zram_off(), 0)          # no es nuestro: no lo borra ni lo apaga
            self.assertTrue(conf.exists())
            self.assertFalse(sysctl.exists())
            conf.unlink()
            rh.zram_on()
            self.assertIn(rh.MARK, conf.read_text())
            rh.zram_off()
            self.assertFalse(conf.exists())
        self.assertTrue(any("systemd-zram-setup@zram0.service" in c.args[0] for c in call.call_args_list))

    def test_session_reserve_bounds(self):
        from riendas import root_helper as rh
        for ram, lo, hi in ((2 * G, 768 * M, 768 * M), (8 * G, 1 * G, 1.3 * G), (64 * G, 2 * G, 2 * G)):
            with mock.patch.object(rh, "total_ram", return_value=ram):
                self.assertTrue(lo <= rh.session_reserve() <= hi, (ram, rh.session_reserve()))


class Uninstall(unittest.TestCase):
    def test_root_helper_protect_file_is_ours_and_removable(self):
        from riendas import root_helper as rh
        f = Path(tempfile.mkdtemp()) / "user.slice.d" / "50-riendas-proteger.conf"
        with mock.patch.object(rh, "PROTECT_DROPIN", str(f)), \
                mock.patch.object(rh.subprocess, "call", return_value=0) as call:
            rh.proteger(True)
            self.assertIn(rh.MARK, f.read_text())
            self.assertIn("MemoryLow=", f.read_text())
            rh.proteger(False)
            self.assertFalse(f.exists())
        self.assertIn(["systemctl", "set-property", "--runtime", "user.slice", "MemoryLow=0"],
                      [c.args[0] for c in call.call_args_list])

    def test_desinstalar_undoes_user_side(self):
        from riendas import actions, cli, clean, sistema, wrap
        home = Path(tempfile.mkdtemp())
        units = home / "units"
        (units / "org.gnome.Shell@wayland.service.d").mkdir(parents=True)
        (units / "org.gnome.Shell@wayland.service.d" / sistema.DROPIN).write_text("x")
        with mock.patch.object(Path, "home", return_value=home), \
                mock.patch.object(wrap, "SNIPPET", home / "envoltorio.sh"), \
                mock.patch.object(sistema, "USER_UNIT_DIR", units), \
                mock.patch.object(sistema, "_systemctl"), \
                mock.patch.object(sistema, "system_leftovers", return_value=["zram"]), \
                mock.patch.object(actions, "set_watch") as watch_off, \
                mock.patch.object(actions, "set_tray_autostart") as tray_off, \
                mock.patch.object(clean, "run_root", return_value=0) as root:
            wrap.install(["claude"], None)
            self.assertIn(wrap.BEGIN, (home / ".bashrc").read_text())
            self.assertEqual(cli.main(["desinstalar", "-y"]), 0)
            self.assertNotIn(wrap.BEGIN, (home / ".bashrc").read_text())
            self.assertFalse((home / "envoltorio.sh").exists())
            self.assertEqual(list(units.glob("*.d/*")), [])
        watch_off.assert_called_once_with(False)
        tray_off.assert_called_once_with(False)
        root.assert_called_once_with(["deshacer"])

    def test_wrapper_runs_command_if_riendas_missing(self):
        from riendas import wrap
        with mock.patch.object(wrap, "riendas_cmd", return_value=["/usr/bin/riendas"]):
            text = wrap.render(["claude"], None)
        self.assertIn('[ ! -x /usr/bin/riendas ]; then command claude "$@"', text)


class ReviewFixes(unittest.TestCase):
    def test_snapshot_sees_exec(self):
        import subprocess
        from riendas import procs
        child = subprocess.Popen(["sh", "-c", "sleep 0.5; exec sleep 5"])
        try:
            time.sleep(0.2)
            before = {p.pid: p for p in procs.snapshot()}[child.pid]
            time.sleep(0.8)
            after = {p.pid: p for p in procs.snapshot()}[child.pid]
        finally:
            child.kill()
            child.wait()
        self.assertEqual(before.name, "sh")
        self.assertEqual((after.name, after.cmdline), ("sleep", "sleep 5"))

    def test_zram_quitar_respects_manual(self):
        from riendas import cli, sistema
        st = sistema.ZramStatus([("/dev/zram0", G, 0)], "zstd", None, 0)
        with mock.patch.object(sistema, "zram_status", return_value=st), \
                mock.patch.object(sistema, "zram_is_ours", return_value=False), \
                mock.patch.object(sistema, "zram_set") as zset:
            self.assertEqual(cli.main(["zram", "--quitar"]), 0)
        zset.assert_not_called()

    def test_wrapper_guard_in_dev_mode(self):
        from riendas import wrap
        with mock.patch.object(wrap, "riendas_cmd", return_value=["/venv/bin/python", "-m", "riendas"]):
            text = wrap.render(["claude"], None)
        self.assertIn("__main__.py ]", text)


class ServiciosTest(unittest.TestCase):
    def test_imprescindibles_y_nombres(self):
        from riendas import root_helper as rh
        for name in ("systemd-logind.service", "dbus.service", "gdm.service", "user@1000.service",
                     "polkit.service", "riendas-watch.service"):
            self.assertTrue(rh.essential(name), name)
        for name in ("cups.service", "bluetooth.service", "ModemManager.service", "mariadb.service"):
            self.assertFalse(rh.essential(name), name)
        self.assertTrue(rh.essential("org.gnome.Shell@wayland.service", user=True))
        self.assertFalse(rh.essential("localsearch-3.service", user=True))
        for bad in ("a;rm.service", "--root=/.service", "../x.service", "cups", "cups.socket", ""):
            self.assertFalse(rh.valid_name(bad), bad)

    def test_root_helper_solo_acepta_lo_permitido(self):
        from riendas import root_helper as rh
        self.assertTrue(rh._arg_ok("svc-off:cups.service"))
        self.assertTrue(rh._arg_ok("radio-off:bluetooth"))
        for bad in ("svc-off:systemd-journald.service", "svc-on:gdm.service", "radio-off:eth0",
                    "svc-off:x;reboot.service", "rm -rf /"):
            self.assertFalse(rh._arg_ok(bad), bad)


    def test_apply_dice_cuales_fallaron(self):
        from riendas import servicios
        # contraseña cancelada: cups sigue encendido → fallido; el de la sesión sí cambió
        estado = {("cups.service", False): True, ("zz.service", True): False}
        with mock.patch.object(servicios, "system_set", return_value=126), \
             mock.patch.object(servicios, "user_set", return_value=0), \
             mock.patch.object(servicios, "unit_on", side_effect=lambda n, user=False: estado[(n, user)]), \
             mock.patch.object(servicios.history, "record"):
            failed = servicios.apply({("cups.service", False): False, ("zz.service", True): False})
        self.assertEqual(failed, {"cups.service"})

    def test_alias_de_imprescindible_no_se_toca(self):
        from riendas import root_helper as rh
        with mock.patch.object(rh, "_show", return_value={"Id": "systemd-logind.service"}), \
             mock.patch.object(rh.subprocess, "call") as call:
            self.assertEqual(rh.set_units("login-alias.service", False), 2)
        call.assert_not_called()

    def test_helper_apunta_aunque_falle_a_medias(self):
        from riendas import root_helper as rh
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(rh, "SERVICES_OFF", f"{d}/apagados"), \
                 mock.patch.object(rh.os, "geteuid", return_value=0), \
                 mock.patch.object(rh, "set_units", return_value=1), \
                 mock.patch.object(rh, "unit_on", return_value=False):
                rh.main(["svc-off:cups.service"])     # el .socket falló, pero cups quedó apagado
                self.assertEqual(rh.recorded(), {"cups.service"})


if __name__ == "__main__":
    unittest.main()
