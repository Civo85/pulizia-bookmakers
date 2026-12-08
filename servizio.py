#!/usr/bin/env python3
"""Servizio sempre acceso (pensato per Docker): interfaccia web + analisi
automatica delle promo agli orari scelti.

    python3 servizio.py -c /dati/config.toml

- L'interfaccia web è sempre raggiungibile su http://IP-DEL-PC:8765
- L'analisi (analisi.py, con invio della mail di riepilogo) parte da sola agli
  orari in [analisi] orari = ["08:00"]. Se il servizio era spento a quell'ora,
  recupera appena riparte (entro 12 ore). Le esecuzioni già fatte sono
  ricordate in stato.json, accanto a config.toml, così un riavvio non manda
  la mail due volte.
- Tutto l'output finisce anche nel log (docker compose logs).

La pulizia NON parte mai da sola: si lancia dall'interfaccia.
"""

import argparse
import datetime as dt
import json
import sys
import threading
import time
from pathlib import Path

import analisi
import interfaccia
import pulizia

CONTROLLO_SECONDI = 30
RECUPERO_ORE = 12   # se si riparte entro 12 ore dall'orario, l'analisi viene recuperata


def leggi_stato(percorso: Path) -> dict:
    try:
        return json.loads(percorso.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def scrivi_stato(percorso: Path, stato: dict) -> None:
    try:
        percorso.write_text(json.dumps(stato, indent=2), encoding="utf-8")
    except OSError as e:
        print(f"[pianificatore] impossibile salvare {percorso}: {e}", flush=True)


def orari_da_config(cfg: dict) -> list[dt.time]:
    valori = cfg.get("analisi", {}).get("orari", ["08:00"])
    if isinstance(valori, str):
        valori = [valori]
    orari = []
    for v in valori:
        try:
            orari.append(dt.datetime.strptime(str(v).strip(), "%H:%M").time())
        except ValueError:
            print(f"[pianificatore] orario non valido ignorato: {v!r} (formato HH:MM)", flush=True)
    return orari


def da_eseguire(adesso: dt.datetime, orari: list[dt.time], stato: dict) -> str | None:
    """Chiave dell'esecuzione dovuta ora (es. '2026-12-07 08:00'), o None."""
    for orario in orari:
        previsto = dt.datetime.combine(adesso.date(), orario)
        chiave = f"{previsto:%Y-%m-%d %H:%M}"
        if previsto <= adesso < previsto + dt.timedelta(hours=RECUPERO_ORE) \
                and chiave not in stato.get("eseguite", []):
            return chiave
    return None


def pianificatore(srv: interfaccia.Server, file_stato: Path, ferma: threading.Event) -> None:
    while not ferma.is_set():
        try:
            cfg = pulizia.carica_config(srv.config)  # riletto ogni volta: modifiche subito attive
            if cfg.get("analisi", {}).get("account"):
                stato = leggi_stato(file_stato)
                chiave = da_eseguire(dt.datetime.now(), orari_da_config(cfg), stato)
                if chiave and srv.lavoro.avvia(f"Analisi automatica delle {chiave[-5:]}",
                                               lambda c=cfg: analisi.esegui_analisi(c, True)):
                    # segnata subito: anche se fallisce non riprova a raffica
                    stato["eseguite"] = (stato.get("eseguite", []) + [chiave])[-60:]
                    scrivi_stato(file_stato, stato)
        except Exception as e:
            print(f"[pianificatore] errore: {e}", flush=True)
        ferma.wait(CONTROLLO_SECONDI)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-c", "--config", default=Path("/dati/config.toml"), type=Path)
    ap.add_argument("-p", "--porta", type=int, default=interfaccia.PORTA)
    args = ap.parse_args()

    if not args.config.exists():
        sys.exit(f"Config non trovato: {args.config}. Copia config.toml nella cartella dati/.")
    cfg = pulizia.carica_config(args.config)
    codice, casuale = interfaccia.codice_accesso(cfg)

    srv = interfaccia.Server(("0.0.0.0", args.porta), args.config.resolve(), codice)
    srv.lavoro = interfaccia.Lavoro(eco=True)
    srv.pianificazione = True

    an = cfg.get("analisi", {})
    print(f"Servizio avviato — {dt.datetime.now():%d/%m/%Y %H:%M} (fuso: {time.tzname[0]})")
    print(f"  Interfaccia: porta {args.porta}")
    print(f"  Codice di accesso: {codice}" + ("  (casuale: imposta [interfaccia] codice_accesso "
                                              "nel config per averne uno fisso)" if casuale else ""))
    if an.get("account"):
        orari = ", ".join(o.strftime("%H:%M") for o in orari_da_config(cfg))
        print(f"  Analisi automatica: {an['account']} alle {orari}")
    else:
        print("  Analisi automatica: disattivata (manca [analisi] account nel config)")
    sys.stdout.flush()

    ferma = threading.Event()
    threading.Thread(target=pianificatore,
                     args=(srv, args.config.with_name("stato.json"), ferma), daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        ferma.set()


if __name__ == "__main__":
    main()
