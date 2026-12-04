#!/usr/bin/env python3
"""Ayudante con privilegios de Riendas.

Se ejecuta con pkexec/sudo y SOLO acepta acciones de una lista fija,
así que nunca corre comandos arbitrarios como root. Solo usa la librería estándar.
"""
import os
import subprocess
import sys

ACTIONS = {
    "apt": [["apt-get", "clean"]],
    "journal": [["journalctl", "--vacuum-size=200M"]],
    "swap": "swap",
    "drop": "drop",
}


def main(argv: list[str]) -> int:
    if os.geteuid() != 0:
        print("root_helper: hace falta ser root", file=sys.stderr)
        return 1
    bad = [a for a in argv if a not in ACTIONS]
    if bad or not argv:
        print(f"root_helper: acción no permitida: {bad or '(ninguna)'}", file=sys.stderr)
        return 2
    rc = 0
    for a in argv:
        print(f"==> {a}", flush=True)
        if a == "drop":
            os.sync()
            with open("/proc/sys/vm/drop_caches", "w") as fh:
                fh.write("3\n")
        elif a == "swap":
            r = subprocess.call(["swapoff", "-a"])
            subprocess.call(["swapon", "-a"])  # siempre se vuelve a activar
            rc = rc or r
        else:
            for cmd in ACTIONS[a]:
                rc = rc or subprocess.call(cmd)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
