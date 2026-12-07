#!/usr/bin/env python3
"""Pulizia delle mail dei bookmaker su più account Gmail.

Ogni account lavora in una di due modalità.

PULIZIA (default) - sposta nel Cestino le mail che sono tutte e tre:
  - da un dominio bookmaker della lista
  - più vecchie di `eta_minima` (default 2 mesi), senza allegati
  - con oggetto che non sembra di iscrizione (benvenuto, registrazione, ...)

FILTRO PROMO (account con `filtro_promo = true`) - su tutte le mail
dei bookmaker senza allegati, di qualunque età:
  - promo inutili (sondaggi, classifiche, "scopri i nostri giochi", ...) -> Cestino
  - promo interessanti (bonus ricarica, freebet, cashback, ...) -> etichetta "Promo bonus"
  - le altre restano dove sono e vengono elencate, per ritoccare le parole chiave
Se l'oggetto contiene sia parole inutili che interessanti vince "inutile"
(es. "Classifica: in palio un bonus" -> Cestino). Le mail di iscrizione non
vengono mai cestinate.

Il Cestino di Gmail tiene le mail per 30 giorni. Di default gira in modalità
prova (non tocca nulla); aggiungi --esegui per agire davvero.

Usa solo la libreria standard di Python (3.11+), nessuna installazione.
"""

import argparse
import email
import imaplib
import os
import re
import sys
import tomllib
from email.header import decode_header, make_header
from pathlib import Path

IMAP_HOST = "imap.gmail.com"
BATCH = 200          # mail per lettura intestazioni
BATCH_CESTINO = 50   # mail per spostamento/etichetta (Gmail rifiuta gruppi troppo grandi)

# Valori predefiniti del filtro promo: si possono sovrascrivere in config.toml
# nella sezione [filtro_promo].
FILTRO_PROMO_DEFAULT = {
    "etichetta": "Promo bonus",
    "parole_interessanti": [
        "ricarica", "ricarichi", "deposito", "deposita", "versamento",
        "bonus", "freebet", "free bet", "scommessa gratuita", "scommesse gratis",
        "rimborso", "rimborsiamo", "cashback", "giri gratis", "free spin",
        "freespin", "quota maggiorata", "quote maggiorate", "quota boost",
        "raddoppia", "raddoppiamo", "gioca e ricevi", "ti regaliamo",
        "in regalo", "omaggio", "gratis",
    ],
    "parole_inutili": [
        "sondaggio", "questionario", "la tua opinione", "cosa ne pensi",
        "feedback", "recensione", "valuta", "classifica", "classifiche",
        "leaderboard", "torneo", "tornei", "scopri i nostri giochi",
        "nuovi giochi", "nuovo gioco", "nuove slot", "nuova slot", "guarda",
        "novità", "newsletter", "pronostic", "risultati", "highlights",
        "calendario", "palinsesto", "scarica l'app",
    ],
    # Cosa fare con le mail che non rientrano in nessuna lista: "lascia" o "cestino"
    "non_classificate": "lascia",
}


# ---------------------------------------------------------------- config

def carica_config(percorso: Path) -> dict:
    with percorso.open("rb") as f:
        cfg = tomllib.load(f)
    if not cfg.get("account"):
        sys.exit("Nessun [[account]] nel file di configurazione.")
    cfg["filtro_promo"] = {**FILTRO_PROMO_DEFAULT, **cfg.get("filtro_promo", {})}
    return cfg


def password_per(account: dict) -> str:
    pw = (account.get("password") or "").replace(" ", "")
    if pw:
        return pw
    nome = account["email"].split("@")[0]
    var = "GMAIL_PW_" + re.sub(r"[^A-Za-z0-9]", "_", nome).upper()
    pw = os.environ.get(var, "").replace(" ", "")
    if not pw:
        raise RuntimeError(f"password mancante (né in config né in ${var})")
    return pw


# ---------------------------------------------------------------- regole

def _or(parole: list[str]) -> str:
    return " OR ".join(f'"{p}"' if " " in p else p for p in parole)


def _mittenti(cfg: dict) -> str:
    # Ogni voce può essere un dominio (snai.it) o il nome del mittente (Fastbet).
    return " OR ".join(f'from:"{d}"' if " " in d else f"from:{d}"
                       for d in cfg["bookmakers"]["domini"])


def costruisci_query(cfg: dict) -> str:
    """Query della modalità pulizia (sintassi di ricerca Gmail, via X-GM-RAW)."""
    eta = cfg.get("eta_minima", "2m")
    return (f"({_mittenti(cfg)}) older_than:{eta} -has:attachment "
            f"-subject:({_or(cfg['protezione']['parole_oggetto'])})")


def slug_etichetta(nome: str) -> str:
    """'Promo bonus' -> 'promo-bonus', come la vuole la ricerca Gmail."""
    return re.sub(r"[\s/]+", "-", nome.strip().lower())


def query_filtro_promo(cfg: dict) -> str:
    etichetta = slug_etichetta(cfg["filtro_promo"]["etichetta"])
    return f"({_mittenti(cfg)}) -has:attachment -label:{etichetta}"


def contiene(oggetto: str, parole: list[str]) -> bool:
    o = oggetto.lower()
    return any(p.lower() in o for p in parole)


def oggetto_protetto(oggetto: str, parole: list[str]) -> bool:
    """Controllo di sicurezza locale, in aggiunta al filtro di Gmail."""
    return contiene(oggetto, parole)


def classifica(oggetto: str, filtro: dict) -> str:
    """'inutile', 'interessante' o 'altro'. 'inutile' ha la precedenza."""
    if contiene(oggetto, filtro["parole_inutili"]):
        return "inutile"
    if contiene(oggetto, filtro["parole_interessanti"]):
        return "interessante"
    return "altro"


# ---------------------------------------------------------------- IMAP

def decodifica(valore: str | None) -> str:
    if not valore:
        return ""
    try:
        return str(make_header(decode_header(valore)))
    except Exception:
        return valore


def cartella_speciale(conn: imaplib.IMAP4_SSL, flag: str) -> str:
    """Trova il nome (localizzato) di '[Gmail]/Tutti i messaggi', '[Gmail]/Cestino'..."""
    _, righe = conn.list()
    for r in righe:
        r = r.decode()
        if flag in r:
            m = re.search(r'"([^"]+)"\s*$', r) or re.search(r"(\S+)\s*$", r)
            return m.group(1)
    raise RuntimeError(f"cartella con flag {flag} non trovata")


def cerca(conn: imaplib.IMAP4_SSL, query: str) -> list[bytes]:
    conn.literal = query.encode("utf-8")
    typ, dati = conn.uid("SEARCH", "CHARSET", "UTF-8", "X-GM-RAW")
    if typ != "OK":
        raise RuntimeError(f"ricerca fallita: {dati}")
    return dati[0].split() if dati and dati[0] else []


def intestazioni(conn: imaplib.IMAP4_SSL, uids: list[bytes]):
    """Restituisce (uid, data, mittente, oggetto) senza segnare le mail come lette."""
    for i in range(0, len(uids), BATCH):
        gruppo = b",".join(uids[i:i + BATCH]).decode()
        typ, dati = conn.uid(
            "FETCH", gruppo, "(UID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])"
        )
        if typ != "OK":
            raise RuntimeError(f"lettura intestazioni fallita: {dati}")
        for parte in dati:
            if not isinstance(parte, tuple):
                continue
            m = re.search(rb"UID (\d+)", parte[0])
            if not m:
                continue
            msg = email.message_from_bytes(parte[1])
            yield (
                m.group(1),
                decodifica(msg.get("Date")),
                decodifica(msg.get("From")),
                decodifica(msg.get("Subject")),
            )


def _sposta_gruppo(conn: imaplib.IMAP4_SSL, gruppo: str, cestino: str) -> bool:
    """Prova MOVE; se Gmail lo rifiuta, ripiega su COPY + cancellazione."""
    try:
        typ, _ = conn.uid("MOVE", gruppo, cestino)
        if typ == "OK":
            return True
    except imaplib.IMAP4.error:
        pass
    try:
        typ, _ = conn.uid("COPY", gruppo, cestino)
        if typ != "OK":
            return False
        conn.uid("STORE", gruppo, "+FLAGS", "(\\Deleted)")
        conn.expunge()
        return True
    except imaplib.IMAP4.error:
        return False


def _etichetta_gruppo(conn: imaplib.IMAP4_SSL, gruppo: str, etichetta: str) -> bool:
    """In Gmail copiare in una 'cartella' equivale ad aggiungere l'etichetta."""
    try:
        typ, _ = conn.uid("COPY", gruppo, etichetta)
        return typ == "OK"
    except imaplib.IMAP4.error:
        return False


def _a_gruppi(uids: list[bytes], azione) -> tuple[int, int]:
    """Applica `azione` a gruppi; se un gruppo fallisce riprova una mail alla volta."""
    ok = ko = 0
    for i in range(0, len(uids), BATCH_CESTINO):
        blocco = uids[i:i + BATCH_CESTINO]
        if azione(b",".join(blocco).decode()):
            ok += len(blocco)
            continue
        for uid in blocco:
            if azione(uid.decode()):
                ok += 1
            else:
                ko += 1
    return ok, ko


def sposta_nel_cestino(conn: imaplib.IMAP4_SSL, uids: list[bytes]) -> tuple[int, int]:
    """Sposta in '[Gmail]/Cestino'. Restituisce (spostate, fallite)."""
    cestino = f'"{cartella_speciale(conn, chr(92) + "Trash")}"'
    return _a_gruppi(uids, lambda g: _sposta_gruppo(conn, g, cestino))


def applica_etichetta(conn: imaplib.IMAP4_SSL, uids: list[bytes], nome: str) -> tuple[int, int]:
    etichetta = f'"{nome}"'
    conn.create(etichetta)  # se esiste già Gmail risponde NO: va bene così
    return _a_gruppi(uids, lambda g: _etichetta_gruppo(conn, g, etichetta))


# ---------------------------------------------------------------- modalità

def _riga(data: str, mittente: str, oggetto: str) -> str:
    return f"    - {data[:16]:16} | {mittente[:35]:35} | {oggetto[:70]}"


def _avviso(fallite: int, cosa: str) -> None:
    if fallite:
        print(f"  ATTENZIONE: {fallite} mail non {cosa} (Gmail le ha rifiutate). Rilancia più tardi.")


def modalita_pulizia(conn, cfg: dict, esegui: bool, dettagli: bool) -> int:
    uids = cerca(conn, costruisci_query(cfg))
    parole = cfg["protezione"]["parole_oggetto"]
    da_cancellare = []
    for uid, data, mittente, oggetto in intestazioni(conn, uids):
        if oggetto_protetto(oggetto, parole):
            continue
        da_cancellare.append(uid)
        if dettagli:
            print(_riga(data, mittente, oggetto))

    print(f"  Trovate {len(da_cancellare)} mail da eliminare.")
    if da_cancellare and esegui:
        spostate, fallite = sposta_nel_cestino(conn, da_cancellare)
        print(f"  Spostate nel Cestino: {spostate}")
        _avviso(fallite, "spostate")
        return spostate
    return len(da_cancellare)


def modalita_filtro_promo(conn, cfg: dict, esegui: bool, dettagli: bool) -> int:
    filtro = cfg["filtro_promo"]
    protette = cfg["protezione"]["parole_oggetto"]
    cestinare_altre = filtro.get("non_classificate", "lascia") == "cestino"
    gruppi = {"inutile": [], "interessante": [], "altro": []}

    uids = cerca(conn, query_filtro_promo(cfg))
    for uid, data, mittente, oggetto in intestazioni(conn, uids):
        cat = classifica(oggetto, filtro)
        if cat != "interessante" and oggetto_protetto(oggetto, protette):
            continue  # iscrizione/sicurezza: mai nel cestino
        gruppi[cat].append((uid, _riga(data, mittente, oggetto)))

    titoli = {
        "inutile": "Promo inutili -> Cestino",
        "interessante": f"Promo interessanti -> etichetta '{filtro['etichetta']}'",
        "altro": "Non classificate -> " + ("Cestino" if cestinare_altre else "lasciate dove sono"),
    }
    for cat in ("interessante", "inutile", "altro"):
        print(f"  {titoli[cat]}: {len(gruppi[cat])}")
        # le non classificate si elencano sempre: servono per ritoccare le parole chiave
        if dettagli or (cat == "altro" and not cestinare_altre):
            for _, riga in gruppi[cat]:
                print(riga)

    if not esegui:
        return len(gruppi["inutile"]) + len(gruppi["interessante"])

    toccate = 0
    if gruppi["interessante"]:
        ok, ko = applica_etichetta(conn, [u for u, _ in gruppi["interessante"]], filtro["etichetta"])
        print(f"  Etichettate: {ok}")
        _avviso(ko, "etichettate")
        toccate += ok
    da_cestinare = gruppi["inutile"] + (gruppi["altro"] if cestinare_altre else [])
    if da_cestinare:
        ok, ko = sposta_nel_cestino(conn, [u for u, _ in da_cestinare])
        print(f"  Spostate nel Cestino: {ok}")
        _avviso(ko, "spostate")
        toccate += ok
    return toccate


# ---------------------------------------------------------------- elenco mittenti

BATCH_MITTENTI = 500

# Domini di posta personale: mai proposti nella riga unica.
PROVIDER_GENERICI = {
    "gmail.com", "googlemail.com", "libero.it", "virgilio.it", "hotmail.it",
    "hotmail.com", "outlook.it", "outlook.com", "live.it", "live.com", "msn.com",
    "yahoo.it", "yahoo.com", "icloud.com", "me.com", "alice.it", "tim.it",
    "tiscali.it", "fastwebnet.it", "email.it", "inwind.it", "aruba.it", "pec.it",
    "legalmail.it", "tin.it", "protonmail.com", "proton.me",
}


def raccogli_mittenti(account: dict, conteggi: dict) -> int:
    """Aggiunge a `conteggi` i mittenti di tutte le mail dell'account (sola lettura)."""
    from email.utils import parseaddr
    indirizzo = account["email"]
    print(f"\n=== {indirizzo}: lettura mittenti ===")
    conn = imaplib.IMAP4_SSL(IMAP_HOST)
    try:
        conn.login(indirizzo, password_per(account))
        conn.select(f'"{cartella_speciale(conn, chr(92) + "All")}"', readonly=True)
        typ, dati = conn.uid("SEARCH", "ALL")
        uids = dati[0].split() if typ == "OK" and dati and dati[0] else []
        print(f"  {len(uids)} mail da leggere...")
        for i in range(0, len(uids), BATCH_MITTENTI):
            gruppo = b",".join(uids[i:i + BATCH_MITTENTI]).decode()
            typ, dati = conn.uid("FETCH", gruppo, "(BODY.PEEK[HEADER.FIELDS (FROM)])")
            if typ != "OK":
                continue
            for parte in dati:
                if not isinstance(parte, tuple):
                    continue
                msg = email.message_from_bytes(parte[1])
                nome, addr = parseaddr(decodifica(msg.get("From")))
                addr = addr.lower()
                dominio = addr.rsplit("@", 1)[-1] if "@" in addr else (addr or "(sconosciuto)")
                voce = conteggi.setdefault(dominio, {"n": 0, "esempio": "", "account": set()})
                voce["n"] += 1
                voce["account"].add(indirizzo)
                if not voce["esempio"]:
                    voce["esempio"] = f"{nome} <{addr}>" if nome else addr
            print(f"  ...{min(i + BATCH_MITTENTI, len(uids))}/{len(uids)}", end="\r")
        print()
        return len(uids)
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def gia_in_lista(dominio: str, esempio: str, lista: list[str]) -> bool:
    testo = f"{dominio} {esempio}".lower().replace(" ", "")
    return any(v.lower().replace(" ", "") in testo for v in lista)


def elenca_mittenti(cfg: dict, file_uscita: Path, minimo: int) -> None:
    conteggi: dict = {}
    errori = 0
    for account in cfg["account"]:
        try:
            raccogli_mittenti(account, conteggi)
        except Exception as e:
            errori += 1
            print(f"  ERRORE: {e}")

    lista = cfg["bookmakers"]["domini"]
    ordinati = sorted(conteggi.items(), key=lambda kv: -kv[1]["n"])
    righe = [
        "# Mittenti trovati in tutti gli account, dal più frequente.",
        "# [IN LISTA] = già coperto da config.toml.",
        "# Per aggiungere un mittente copia la sua riga dentro 'domini = [ ... ]'",
        "# di config.toml; per toglierne uno cancella la sua voce da lì.",
        "# ATTENZIONE: non aggiungere domini di posta generici (gmail.com, libero.it,",
        "# hotmail.it...): cancelleresti le mail di persone vere.",
        "",
    ]
    for dominio, v in ordinati:
        if v["n"] < minimo:
            continue
        stato = "[IN LISTA]" if gia_in_lista(dominio, v["esempio"], lista) else ""
        righe.append(f'  "{dominio}",{" " * max(1, 32 - len(dominio))}# {v["n"]:>5} mail  '
                     f'{stato:10} {v["esempio"][:60]}')
    # Riga unica, pronta da incollare in 'domini = [ ... ]': solo i mittenti non
    # ancora in lista, senza i provider di posta generici.
    nuovi = [d for d, v in ordinati
             if v["n"] >= minimo and "@" not in d and "." in d
             and not gia_in_lista(d, v["esempio"], lista)
             and not any(d == g or d.endswith("." + g) for g in PROVIDER_GENERICI)]
    riga_unica = ", ".join(f'"{d}"' for d in nuovi) + ("," if nuovi else "")
    righe += [
        "",
        "# ---- RIGA UNICA DA COPIARE: mittenti NON ancora in lista (senza gmail.com & co.)",
        "# Cancella da questa riga quelli che NON sono bookmaker, poi incollala in",
        "# config.toml subito dopo 'domini = ['",
        riga_unica,
    ]
    file_uscita.write_text("\n".join(righe) + "\n", encoding="utf-8")

    print("\nMittenti più frequenti (elenco completo nel file):")
    for riga in righe[7:47]:
        print(riga)
    print(f"\nTrovati {len(ordinati)} domini diversi. Elenco completo salvato in: {file_uscita}")
    print(f"\nRIGA UNICA - {len(nuovi)} mittenti non ancora in lista "
          "(togli quelli che non sono bookmaker prima di incollarla):\n")
    print(riga_unica)
    if errori:
        print(f"Account con errori: {errori}")


def elabora_account(account: dict, cfg: dict, esegui: bool, dettagli: bool) -> int:
    indirizzo = account["email"]
    filtro = bool(account.get("filtro_promo"))
    print(f"\n=== {indirizzo} ({'filtro promo' if filtro else 'pulizia'}) ===")
    conn = imaplib.IMAP4_SSL(IMAP_HOST)
    try:
        conn.login(indirizzo, password_per(account))
        conn.select(f'"{cartella_speciale(conn, chr(92) + "All")}"', readonly=not esegui)
        if filtro:
            return modalita_filtro_promo(conn, cfg, esegui, dettagli)
        return modalita_pulizia(conn, cfg, esegui, dettagli)
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-c", "--config", default=Path(__file__).with_name("config.toml"),
                    type=Path, help="file di configurazione (default: config.toml)")
    ap.add_argument("--esegui", action="store_true",
                    help="agisce davvero (senza: solo anteprima)")
    ap.add_argument("-q", "--silenzioso", action="store_true",
                    help="non elencare le singole mail, solo i totali")
    ap.add_argument("--mittenti", action="store_true",
                    help="elenca tutti i mittenti di tutti gli account (non tocca nulla)")
    ap.add_argument("--minimo", type=int, default=1, metavar="N",
                    help="con --mittenti: mostra solo i mittenti con almeno N mail")
    args = ap.parse_args()

    cfg = carica_config(args.config)
    if args.mittenti:
        elenca_mittenti(cfg, args.config.with_name("mittenti.txt"), args.minimo)
        return
    _, errori = esegui_su_account(cfg, args.esegui, not args.silenzioso)
    sys.exit(1 if errori else 0)


def esegui_su_account(cfg: dict, esegui: bool, dettagli: bool) -> tuple[int, int]:
    """Pulizia/filtro su tutti gli account di cfg. Restituisce (totale, errori)."""
    if not esegui:
        print("MODALITÀ PROVA: nessuna mail verrà toccata. Usa --esegui per agire davvero.")
    totale, errori = 0, 0
    for account in cfg["account"]:
        try:
            totale += elabora_account(account, cfg, esegui, dettagli)
        except Exception as e:
            errori += 1
            print(f"  ERRORE: {e}")
    azione = "gestite" if esegui else "da gestire (anteprima)"
    print(f"\nTotale mail {azione}: {totale}" + (f" — account con errori: {errori}" if errori else ""))
    return totale, errori


if __name__ == "__main__":
    main()
