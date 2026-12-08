"""Modifica mirata di config.toml dall'interfaccia web.

Sostituisce solo il valore di una chiave (es. [bookmakers] domini = [...]) e
lascia intatto tutto il resto: account, password, commenti, ordine. Prima di
scrivere controlla che il risultato sia un TOML valido con il valore voluto,
salva una copia del file precedente in config.toml.bak e poi scrive in modo
atomico (file temporaneo + rinomina).
"""

import json
import os
import re
import threading
import tomllib
from pathlib import Path

_LOCK = threading.Lock()


def valore_toml(valore) -> str:
    """Stringhe, interi, booleani e liste di stringhe in sintassi TOML."""
    if isinstance(valore, bool):
        return "true" if valore else "false"
    if isinstance(valore, int):
        return str(valore)
    if isinstance(valore, str):
        return json.dumps(valore, ensure_ascii=False)  # le stringhe JSON sono TOML validi
    if isinstance(valore, list):
        elementi = [valore_toml(v) for v in valore]
        if sum(len(e) + 2 for e in elementi) <= 60:
            return "[" + ", ".join(elementi) + "]"
        righe, riga = [], ""
        for e in elementi:
            if riga and len(riga) + len(e) + 2 > 76:
                righe.append(riga.rstrip())
                riga = ""
            riga += f"{e}, "
        if riga:
            righe.append(riga.rstrip())
        return "[\n" + "\n".join(f"  {r}" for r in righe) + "\n]"
    raise TypeError(f"tipo non gestito: {type(valore)}")


def _sezione(testo: str, nome: str) -> tuple[int, int] | None:
    """(inizio, fine) del corpo della sezione [nome], esclusa l'intestazione."""
    m = re.search(rf"^[ \t]*\[[ \t]*{re.escape(nome)}[ \t]*\][ \t]*(#[^\n]*)?$", testo, re.M)
    if not m:
        return None
    inizio = m.end() + 1 if m.end() < len(testo) else m.end()
    prossima = re.search(r"^[ \t]*\[", testo[inizio:], re.M)
    return inizio, inizio + prossima.start() if prossima else len(testo)


def _fine_valore(testo: str, i: int) -> int:
    """Indice subito dopo il valore che inizia in posizione i."""
    while i < len(testo) and testo[i] in " \t":
        i += 1
    if i >= len(testo) or testo[i] != "[":
        fine = testo.find("\n", i)
        return len(testo) if fine == -1 else fine
    profondita, j, virgolette = 0, i, None
    while j < len(testo):
        c = testo[j]
        if virgolette:
            if c == "\\" and virgolette == '"':
                j += 1
            elif c == virgolette:
                virgolette = None
        elif c in "\"'":
            virgolette = c
        elif c == "#":  # commento fino a fine riga (può contenere [ ])
            fine = testo.find("\n", j)
            j = len(testo) if fine == -1 else fine
            continue
        elif c == "[":
            profondita += 1
        elif c == "]":
            profondita -= 1
            if profondita == 0:
                return j + 1
        j += 1
    raise ValueError("lista non chiusa in config.toml")


def imposta(testo: str, sezione: str, chiave: str, valore) -> str:
    """Restituisce il testo con [sezione] chiave = valore (aggiunta se manca)."""
    riga = f"{chiave} = {valore_toml(valore)}"
    span = _sezione(testo, sezione)
    if span is None:
        return testo.rstrip("\n") + f"\n\n[{sezione}]\n{riga}\n"
    inizio, fine = span
    m = re.compile(rf"^[ \t]*{re.escape(chiave)}[ \t]*=", re.M).search(testo, inizio, fine)
    if not m:
        return testo[:inizio] + riga + "\n" + testo[inizio:]
    return testo[:m.start()] + riga + testo[_fine_valore(testo, m.end()):]


def salva(percorso: Path, sezione: str, chiave: str, valore) -> None:
    """Scrive la modifica su disco, con verifica e copia di sicurezza."""
    with _LOCK:
        originale = percorso.read_text(encoding="utf-8")
        nuovo = imposta(originale, sezione, chiave, valore)
        letto = tomllib.loads(nuovo)  # errore se il risultato non è TOML valido
        if letto.get(sezione, {}).get(chiave) != valore:
            raise ValueError("verifica fallita: il config non è stato modificato")
        percorso.with_name(percorso.name + ".bak").write_text(originale, encoding="utf-8")
        temporaneo = percorso.with_name(percorso.name + ".tmp")
        temporaneo.write_text(nuovo, encoding="utf-8")
        os.replace(temporaneo, percorso)
