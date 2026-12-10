"""Historial de lo que hizo Riendas (qué cerró, congeló o avisó, cuándo y por qué)."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "riendas"
LOG_FILE = STATE_DIR / "historial.jsonl"
MAX_BYTES = 2 * 1024 * 1024

# Qué significa cada tipo de evento (para mostrarlo)
KINDS = {
    "cerrado": "cerró", "forzado": "forzó el cierre de", "congelado": "congeló", "reanudado": "reanudó",
    "parado": "paró", "aviso": "avisó de", "fuga": "posible fuga en", "huerfano": "cerró huérfano",
    "emergencia": "emergencia", "panico": "pánico", "agrupado": "metió en grupo", "limite": "cambió límite de",
    "ignorado": "ignoró", "ampliado": "dio más margen a", "servicio_off": "apagó el servicio",
    "servicio_on": "encendió el servicio", "radio_off": "apagó", "radio_on": "encendió",
}


def record(kind: str, target: str, reason: str = "", source: str = "", **extra) -> None:
    """Añade un evento. Nunca lanza excepciones: el historial no debe romper nada."""
    ev = {"t": round(time.time(), 1), "kind": kind, "target": target, "reason": reason, "source": source}
    ev.update({k: v for k, v in extra.items() if v is not None})
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > MAX_BYTES:
            lines = LOG_FILE.read_text(encoding="utf-8").splitlines()
            LOG_FILE.write_text("\n".join(lines[len(lines) // 2:]) + "\n", encoding="utf-8")
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
    except OSError:
        pass


def read(limit: int | None = None, since: float | None = None) -> list[dict]:
    try:
        lines = LOG_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if since is None or ev.get("t", 0) >= since:
            out.append(ev)
    return out[-limit:] if limit else out


def describe(ev: dict) -> str:
    verb = KINDS.get(ev.get("kind", ""), ev.get("kind", "?"))
    s = f"{verb} {ev.get('target', '')}".strip()
    if ev.get("freed"):
        from .config import human
        s += f" (~{human(ev['freed'])})"
    if ev.get("reason"):
        s += f": {ev['reason']}"
    return s
