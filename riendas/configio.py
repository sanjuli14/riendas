"""Leer y guardar la configuración del usuario (para la interfaz gráfica)."""
from __future__ import annotations

import copy
import json
import shutil
import tomllib
from pathlib import Path

from .config import CONFIG_FILE, DEFAULTS, parse_size

RULE_KEYS = ("match", "cmdline", "max_mem", "action", "tree", "strikes")


def load_editable(path: Path | None = None) -> dict:
    """Configuración para editar: valores efectivos, pero en 'protected' solo los añadidos por el usuario."""
    path = path or CONFIG_FILE
    user: dict = {}
    if path.exists():
        with open(path, "rb") as fh:
            user = tomllib.load(fh)
    out = {
        "ai": {**DEFAULTS["ai"], **user.get("ai", {})},
        "watch": {**DEFAULTS["watch"], **user.get("watch", {})},
        "protected": {"names": list(user.get("protected", {}).get("names", []))},
        "rules": copy.deepcopy(user.get("rules", [])),
    }
    return out


def validate(cfg: dict) -> None:
    """Lanza ValueError con un mensaje legible si algo no es válido."""
    from .watch import compile_rules
    ai = cfg["ai"]
    mx, hi = parse_size(ai["mem_max"]), parse_size(ai["mem_high"])
    parse_size(ai["swap_max"])
    if hi > mx:
        raise ValueError("El freno de la terminal IA no puede ser mayor que el máximo")
    if int(ai["cpu"]) < 1:
        raise ValueError("La CPU de la terminal IA debe ser al menos 1 %")
    w = cfg["watch"]
    if float(w["interval"]) <= 0:
        raise ValueError("El intervalo del vigilante debe ser mayor que 0")
    if w["emergency_action"] not in ("kill_largest", "notify"):
        raise ValueError("Acción de emergencia no válida")
    compile_rules(cfg["rules"])


def _v(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(_v(x) for x in value) + "]"
    return json.dumps(str(value), ensure_ascii=False)


def dumps(cfg: dict) -> str:
    lines = ["# Configuración de Riendas (guardada desde la interfaz gráfica)",
             "# Tamaños: 512M, 2G, 1.5G ...", ""]
    for section in ("ai", "watch"):
        lines.append(f"[{section}]")
        lines += [f"{k} = {_v(v)}" for k, v in cfg[section].items()]
        lines.append("")
    lines += ["[protected]", f"names = {_v(cfg['protected']['names'])}", ""]
    for r in cfg["rules"]:
        lines.append("[[rules]]")
        for k in RULE_KEYS:
            if k in r and r[k] not in (None, ""):
                lines.append(f"{k} = {_v(r[k])}")
        lines.append("")
    return "\n".join(lines)


def save(cfg: dict, path: Path | None = None) -> Path:
    """Valida y guarda. La primera vez deja una copia del archivo original en config.toml.bak."""
    path = path or CONFIG_FILE
    validate(cfg)
    text = dumps(cfg)
    tomllib.loads(text)  # nunca escribir algo que no se pueda volver a leer
    path.parent.mkdir(parents=True, exist_ok=True)
    bak = path.with_suffix(".toml.bak")
    if path.exists() and not bak.exists():
        shutil.copy2(path, bak)
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return path
