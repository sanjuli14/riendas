"""Envoltorio: que al escribir claude, aider, codex... arranquen solos dentro de un grupo limitado.

Escribe ~/.config/riendas/envoltorio.sh con una función de shell por comando y lo carga desde
~/.bashrc y ~/.zshrc. Si ya estás dentro de un grupo de Riendas (por ejemplo en 'riendas ia'),
el comando se ejecuta tal cual, sin anidar grupos.
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path

from .actions import riendas_cmd
from .config import CONFIG_DIR

SNIPPET = CONFIG_DIR / "envoltorio.sh"
BEGIN, END = "# >>> riendas envolver >>>", "# <<< riendas envolver <<<"
_CMD_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.+-]*$")


def rc_files() -> list[Path]:
    home = Path.home()
    out = [home / ".bashrc"]
    if (home / ".zshrc").exists():
        out.append(home / ".zshrc")
    return out


def render(commands: list[str], profile: str | None) -> str:
    cmd = riendas_cmd()
    exe = " ".join(shlex.quote(x) for x in cmd)
    # Si Riendas se desinstala sin quitar el envoltorio, el comando sigue funcionando (sin límite).
    # Instalado: se comprueba el ejecutable. Desde el código (python -m riendas): el paquete.
    if len(cmd) == 1:
        missing = f"[ ! -x {shlex.quote(cmd[0])} ]"
    else:
        main = Path(__file__).with_name("__main__.py")
        missing = f"[ ! -x {shlex.quote(cmd[0])} ] || [ ! -f {shlex.quote(str(main))} ]"
    prof = f" --perfil {shlex.quote(profile)}" if profile else ""
    lines = ["# Generado por 'riendas envolver'. No lo edites: vuelve a ejecutar ese comando.",
             "# Para saltarte el límite una vez:  command claude ...",
             "# Si Riendas no está instalado, cada comando se ejecuta normal.", ""]
    for c in commands:
        if not _CMD_RE.match(c):
            raise ValueError(f"Nombre de comando no válido: {c!r}")
        lines.append(f'{c}() {{ if [ -n "$RIENDAS_SCOPE" ] || {missing}; then command {c} "$@"; '
                     f'else {exe} run -q{prof} -- {c} "$@"; fi; }}')
    return "\n".join(lines) + "\n"


def _block() -> str:
    return f'{BEGIN}\n[ -f "{SNIPPET}" ] && . "{SNIPPET}"\n{END}\n'


def _strip(text: str) -> str:
    return re.sub(rf"\n?{re.escape(BEGIN)}.*?{re.escape(END)}\n?", "\n", text, flags=re.S)


def install(commands: list[str], profile: str | None) -> list[Path]:
    SNIPPET.parent.mkdir(parents=True, exist_ok=True)
    SNIPPET.write_text(render(commands, profile), encoding="utf-8")
    touched = []
    for rc in rc_files():
        text = rc.read_text(encoding="utf-8") if rc.exists() else ""
        if BEGIN in text:
            continue
        rc.write_text(text.rstrip("\n") + "\n\n" + _block(), encoding="utf-8")
        touched.append(rc)
    return touched


def uninstall() -> list[Path]:
    SNIPPET.unlink(missing_ok=True)
    touched = []
    for rc in [Path.home() / ".bashrc", Path.home() / ".zshrc"]:
        if rc.exists():
            text = rc.read_text(encoding="utf-8")
            if BEGIN in text:
                rc.write_text(_strip(text).rstrip("\n") + "\n", encoding="utf-8")
                touched.append(rc)
    return touched


def installed() -> list[str]:
    """Comandos envueltos ahora mismo (vacío si no hay envoltorio)."""
    try:
        text = SNIPPET.read_text(encoding="utf-8")
    except OSError:
        return []
    return re.findall(r"^([A-Za-z0-9_][A-Za-z0-9_.+-]*)\(\) \{", text, flags=re.M)
