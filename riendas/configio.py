"""Leer y guardar la configuración del usuario (para la interfaz gráfica)."""
from __future__ import annotations

import copy
import json
import shutil
import tomllib
from pathlib import Path

from .config import CONFIG_FILE, DEFAULTS, parse_size

RULE_KEYS = ("match", "cmdline", "max_mem", "action", "tree", "strikes")
# Secciones que se guardan tal cual las escribió el usuario (la ventana no las edita todas)
RAW_SECTIONS = ("perfiles", "grupos", "wrap")


def _read_user(path: Path) -> dict:
    if path.exists():
        with open(path, "rb") as fh:
            return tomllib.load(fh)
    return {}


def load_editable(path: Path | None = None) -> dict:
    """Configuración para editar: valores efectivos, pero en 'protected' solo los añadidos por el usuario."""
    path = path or CONFIG_FILE
    user = _read_user(path)
    out = {
        "ai": {**DEFAULTS["ai"], **user.get("ai", {})},
        "watch": {**DEFAULTS["watch"], **user.get("watch", {})},
        "protected": {"names": list(user.get("protected", {}).get("names", []))},
        "rules": copy.deepcopy(user.get("rules", [])),
    }
    for sec in RAW_SECTIONS:
        if sec in user:
            out[sec] = copy.deepcopy(user[sec])
    return out


def save_section(section: str, value, path: Path | None = None) -> Path:
    """Cambia una sola sección del archivo del usuario y guarda (conservando el resto)."""
    cfg = load_editable(path)
    cfg[section] = value
    return save(cfg, path)


def validate(cfg: dict) -> None:
    """Lanza ValueError con un mensaje legible si algo no es válido."""
    from .watch import compile_rules
    ai = cfg["ai"]
    mx, hi = parse_size(ai["mem_max"]), parse_size(ai["mem_high"])
    parse_size(ai["swap_max"])
    if hi > mx:
        raise ValueError("El freno de la terminal IA no puede ser mayor que el máximo")
    from .limits import cpu_quota
    cpu_quota(ai["cpu"])  # auto, 0 (sin tope) o un %
    if int(ai.get("tasks") or 0) < 0:
        raise ValueError("El máximo de procesos no puede ser negativo")
    for name, prof in cfg.get("perfiles", {}).items():
        if not isinstance(prof, dict):
            raise ValueError(f"El perfil '{name}' debe ser una tabla [perfiles.{name}]")
        for k in ("mem_max", "mem_high", "swap_max"):
            if prof.get(k) not in (None, ""):
                parse_size(prof[k])
        if "cpu" in prof:
            cpu_quota(prof["cpu"])
    from .groups import validate as validate_group
    for name, g in cfg.get("grupos", {}).items():
        validate_group(name, g)
    for k in ("leak_growth", "leak_min_rss"):
        if k in cfg["watch"]:
            parse_size(cfg["watch"][k])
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
    for sec in ("perfiles", "grupos"):
        for name, table in cfg.get(sec, {}).items():
            lines.append(f"[{sec}.{_key(name)}]")
            lines += [f"{_key(k)} = {_v(v)}" for k, v in table.items() if v not in (None, "")]
            lines.append("")
    if cfg.get("wrap"):
        lines.append("[wrap]")
        lines += [f"{_key(k)} = {_v(v)}" for k, v in cfg["wrap"].items()]
        lines.append("")
    return "\n".join(lines)


def _key(k: str) -> str:
    import re
    return k if re.match(r"^[A-Za-z0-9_-]+$", k) else json.dumps(k, ensure_ascii=False)


def save(cfg: dict, path: Path | None = None) -> Path:
    """Valida y guarda. La primera vez deja una copia del archivo original en config.toml.bak."""
    path = path or CONFIG_FILE
    # Lo que quien guarda no conoce (claves nuevas, grupos, perfiles) se conserva del archivo actual
    current = load_editable(path)
    cfg = dict(cfg)
    for sec in ("ai", "watch"):
        cfg[sec] = {**current[sec], **cfg.get(sec, {})}
    for sec in RAW_SECTIONS:
        if sec not in cfg and sec in current:
            cfg[sec] = current[sec]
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
