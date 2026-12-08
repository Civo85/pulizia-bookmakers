#!/usr/bin/env python3
"""Analisi delle promo dei bookmaker: trova quelle "buone" e quelle in scadenza
e manda una mail di riepilogo. Pensato per girare in automatico ogni mattina.

Uso:   py analisi.py            analizza e invia la mail di riepilogo
       py analisi.py --prova    mostra il riepilogo a schermo, senza inviare
       py analisi.py --perche domusbet
                                spiega perché le mail con "domusbet" sono proposte o escluse
       py analisi.py -c C:\\percorso\\config.toml

Configurazione in config.toml, sezione [analisi] (vedi config.example.toml).
Non sposta, non cancella e non segna come lette le mail: legge soltanto.

Come decide:
  - "buona": l'oggetto (o l'inizio del testo) contiene una parola di
    [filtro_promo].parole_interessanti e nessuna di parole_inutili
  - scadenza: date e frasi nel testo tipo "scade il 15/12", "fino al 31 dicembre",
    "solo oggi", "entro domenica", "ultime 48 ore"; se ce ne sono più d'una vale
    la più vicina
  - "in scadenza": scade entro `giorni_scadenza` giorni (default 3)

Solo libreria standard di Python (3.11+).
"""

import argparse
import datetime as dt
import email
import html
import imaplib
import re
import smtplib
import sys
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

import pulizia

BATCH_CORPI = 20
MAX_TESTO = 6000  # caratteri di testo analizzati per mail

ANALISI_DEFAULT = {
    "account": "",            # account da analizzare (obbligatorio)
    "destinatario": "",       # a chi mandare il riepilogo (default: lo stesso account)
    "giorni_recenti": 30,     # promo delle settimane prima: cercate fino a N giorni fa,
                              # proposte solo se la scadenza scritta non è ancora passata
    "giorni_scadenza": 3,     # "in scadenza" = scade entro N giorni
    "invia_se_vuoto": False,  # mandare la mail anche se non c'è niente da segnalare
}


# ---------------------------------------------------------------- testo della mail

class _TestoDaHtml(HTMLParser):
    BLOCCHI = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "td", "table"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parti: list[str] = []
        self._salta = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self._salta += 1
        elif tag in self.BLOCCHI:
            self.parti.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head") and self._salta:
            self._salta -= 1

    def handle_data(self, data):
        if not self._salta:
            self.parti.append(data)


def html_in_testo(sorgente: str) -> str:
    p = _TestoDaHtml()
    try:
        p.feed(sorgente)
    except Exception:
        return re.sub(r"<[^>]+>", " ", sorgente)
    return "".join(p.parti)


def testo_della_mail(msg: email.message.Message) -> str:
    testo_semplice, testo_html = "", ""
    for parte in msg.walk():
        if parte.get_content_maintype() != "text" or parte.get_filename():
            continue
        try:
            contenuto = parte.get_payload(decode=True) or b""
            contenuto = contenuto.decode(parte.get_content_charset() or "utf-8", errors="replace")
        except (LookupError, AttributeError):
            continue
        if parte.get_content_subtype() == "plain" and not testo_semplice:
            testo_semplice = contenuto
        elif parte.get_content_subtype() == "html" and not testo_html:
            testo_html = contenuto
    # l'HTML di solito è più completo del testo semplice nelle newsletter
    testo = html_in_testo(testo_html) if testo_html else testo_semplice
    testo = html.unescape(testo).replace("\xa0", " ")
    testo = re.sub(r"[ \t]+", " ", testo)
    testo = re.sub(r"\s*\n\s*", "\n", testo)
    return testo.strip()[:MAX_TESTO]


# ---------------------------------------------------------------- scadenze

MESI = {"gen": 1, "feb": 2, "mar": 3, "apr": 4, "mag": 5, "giu": 6, "lug": 7,
        "ago": 8, "set": 9, "ott": 10, "nov": 11, "dic": 12}
GIORNI = {"luned": 0, "marted": 1, "mercoled": 2, "gioved": 3, "venerd": 4,
          "sabato": 5, "domenica": 6}

_PAROLA_CHIAVE = (r"(?:entro(?:\s+e\s+non\s+oltre)?|fino\s+a(?:l{1,2}['’]?|lle)?|"
                  r"scad\w*|valid[aoie]\s+(?:fino|entro)\w*(?:\s+a(?:l{1,2}['’]?)?)?|"
                  r"termin\w*|ultimo\s+giorno|\bal)")
_DATA_NUM = r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2}|\d{4}))?\b(?![/-]?\d|%)"
_DATA_NUM_PUNTO = r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b"
_DATA_TESTO = (r"\b(\d{1,2})\s*(?:°|º)?\s+(gen|feb|mar|apr|mag|giu|lug|ago|set|ott|nov|dic)"
               r"[a-z]*\.?(?:\s+(\d{4}))?\b")

RE_DATE = [
    re.compile(_PAROLA_CHIAVE + r"[^\n]{0,30}?" + d, re.I)
    for d in (_DATA_NUM, _DATA_NUM_PUNTO, _DATA_TESTO)
]
RE_OGGI = re.compile(
    r"\b(?:solo|soltanto|valid[aoie]\s+solo)\s+(?:per\s+)?oggi\b|\bscad\w*\s+oggi\b|"
    r"\bentro\s+(?:oggi|stasera|stanotte|mezzanotte)\b|\bultimo\s+giorno\b|\bultime\s+ore\b|"
    r"\boggi\s+è\s+l['’]ultimo\b|\bfino\s+a\s+(?:stasera|mezzanotte)\b", re.I)
RE_DOMANI = re.compile(
    r"\b(?:scad\w*|entro|fino\s+a|termina)\s+domani\b|\bdomani\s+è\s+l['’]ultimo\b", re.I)
RE_ORE = re.compile(r"\b(?:ultime|entro|solo|hai|restano|mancano|appena|ancora)\s+"
                    r"(?:ancora\s+|solo\s+|soltanto\s+)?(\d{1,3})\s*ore\b", re.I)
RE_SETTIMANA = re.compile(
    r"\b(?:entro|fino\s+a|scad\w*|termina|solo)\s+(?:il\s+|la\s+|questo\s+|questa\s+)?"
    r"(luned|marted|mercoled|gioved|venerd|sabato|domenica)", re.I)
RE_WEEKEND = re.compile(r"\b(?:solo\s+)?(?:questo|per\s+il|nel)\s+(?:weekend|fine\s*settimana)\b", re.I)


def _data_valida(g: int, m: int, a: int | None, base: dt.date) -> dt.date | None:
    if a is not None and a < 100:
        a += 2000
    try:
        d = dt.date(a or base.year, m, g)
    except ValueError:
        return None
    if a is None and d < base - dt.timedelta(days=7):
        d = d.replace(year=d.year + 1)  # "fino al 5/1" scritto a dicembre
    return d


def scadenze_candidate(testo: str, base: dt.date) -> list[tuple[dt.date, str]]:
    """Tutte le scadenze citate nel testo, ognuna con la frase che l'ha prodotta."""
    candidati: list[tuple[dt.date, str]] = []

    def aggiungi(d: dt.date, m: re.Match) -> None:
        candidati.append((d, " ".join(m.group(0).split())))

    for regex in RE_DATE:
        for m in regex.finditer(testo):
            g, mese, anno = m.group(1), m.group(2), m.group(3)
            mese = MESI[mese[:3].lower()] if mese.isalpha() else int(mese)
            d = _data_valida(int(g), mese, int(anno) if anno else None, base)
            if d:
                aggiungi(d, m)
    if m := RE_OGGI.search(testo):
        aggiungi(base, m)
    if m := RE_DOMANI.search(testo):
        aggiungi(base + dt.timedelta(days=1), m)
    for m in RE_ORE.finditer(testo):
        ore = int(m.group(1))
        if 1 <= ore <= 168:
            aggiungi(base + dt.timedelta(days=ore // 24), m)
    for m in RE_SETTIMANA.finditer(testo):
        giorno = GIORNI[m.group(1).lower()]
        aggiungi(base + dt.timedelta(days=(giorno - base.weekday()) % 7), m)
    if m := RE_WEEKEND.search(testo):
        aggiungi(base + dt.timedelta(days=(6 - base.weekday()) % 7), m)
    return [(d, f) for d, f in candidati if base <= d <= base + dt.timedelta(days=400)]


def trova_scadenza(testo: str, base: dt.date) -> dt.date | None:
    """La scadenza più vicina citata nel testo (non prima della data della mail)."""
    candidati = scadenze_candidate(testo, base)
    return min(d for d, _ in candidati) if candidati else None


# ---------------------------------------------------------------- analisi

@dataclass
class Promo:
    bookmaker: str
    oggetto: str
    ricevuta: dt.date
    scadenza: dt.date | None
    link: str
    presunta: bool = False  # nessuna scadenza nel testo: vale fino a domenica


    def giorni_rimasti(self, oggi: dt.date) -> int | None:
        return None if self.scadenza is None else (self.scadenza - oggi).days


def classifica_promo(oggetto: str, testo: str, filtro: dict) -> bool:
    """True se la promo è "buona"."""
    cat = pulizia.classifica(oggetto, filtro)
    if cat != "altro":
        return cat == "interessante"
    # oggetto vago ("Solo per te 🎁"): guarda l'inizio del testo
    inizio = testo[:500]
    return (pulizia.contiene(inizio, filtro["parole_interessanti"])
            and not pulizia.contiene(inizio, filtro["parole_inutili"]))


def settimana(oggi: dt.date) -> tuple[dt.date, dt.date]:
    """(lunedì, domenica) della settimana di `oggi`."""
    lunedi = oggi - dt.timedelta(days=oggi.weekday())
    return lunedi, lunedi + dt.timedelta(days=6)


def leggi_promo(conn, cfg: dict, account_email: str,
                oggi: dt.date | None = None) -> tuple[list[Promo], int]:
    """Promo buone non scadute. Restituisce (promo, quante mail analizzate).

    - ricevute da lunedì: sempre; senza scadenza scritta valgono fino a domenica
    - ricevute le settimane prima: solo se hanno una scadenza scritta non passata
      (promo "a cavallo" di settimana)
    """
    filtro = cfg["filtro_promo"]
    oggi = oggi or dt.date.today()
    lunedi, domenica = settimana(oggi)
    indietro = max(0, int(cfg.get("analisi", {}).get("giorni_recenti", 30)))
    inizio = min(lunedi, oggi - dt.timedelta(days=indietro))
    # after: con un timestamp (secondi) usa il nostro fuso orario, non quello di Google
    dal = int(dt.datetime.combine(inizio, dt.time()).timestamp())
    uids = pulizia.cerca(conn, f"({pulizia._mittenti(cfg)}) after:{dal}")
    buone: list[Promo] = []
    for i in range(0, len(uids), BATCH_CORPI):
        gruppo = b",".join(uids[i:i + BATCH_CORPI]).decode()
        typ, dati = conn.uid("FETCH", gruppo, "(UID X-GM-MSGID BODY.PEEK[])")
        if typ != "OK":
            raise RuntimeError(f"lettura mail fallita: {dati}")
        for parte in dati:
            if not isinstance(parte, tuple):
                continue
            msg = email.message_from_bytes(parte[1])
            oggetto = pulizia.decodifica(msg.get("Subject"))
            testo = testo_della_mail(msg)
            if not classifica_promo(oggetto, testo, filtro):
                continue
            try:
                ricevuta = parsedate_to_datetime(msg.get("Date")).astimezone().date()
            except (TypeError, ValueError):
                ricevuta = oggi
            scadenza = trova_scadenza(f"{oggetto}\n{testo}", ricevuta)
            presunta = scadenza is None
            if presunta:
                if ricevuta < lunedi:
                    continue  # settimana precedente e nessuna scadenza scritta: non più proposta
                scadenza = domenica  # le promo dei bookmaker girano sulla settimana
            if scadenza < oggi:
                continue  # già scaduta
            nome, indirizzo = parseaddr(pulizia.decodifica(msg.get("From")))
            m = re.search(rb"X-GM-MSGID (\d+)", parte[0])
            link = (f"https://mail.google.com/mail/?authuser={account_email}#all/{int(m.group(1)):x}"
                    if m else "https://mail.google.com/")
            buone.append(Promo(nome or indirizzo, oggetto, ricevuta, scadenza, link, presunta))
    return buone, len(uids)


def ordina(promo: list[Promo], oggi: dt.date, soglia: int) -> tuple[list[Promo], list[Promo]]:
    """Divide in (in scadenza, altre buone), le prime ordinate per scadenza."""
    chiave = lambda p: (p.scadenza or dt.date.max, p.presunta, -p.ricevuta.toordinal())  # noqa: E731
    in_scadenza = sorted((p for p in promo if p.scadenza and (p.scadenza - oggi).days <= soglia),
                         key=chiave)
    altre = sorted((p for p in promo if p not in in_scadenza), key=chiave)
    return in_scadenza, altre


# ---------------------------------------------------------------- riepilogo

GIORNI_IT = ["lun", "mar", "mer", "gio", "ven", "sab", "dom"]


def quando(p: Promo, oggi: dt.date) -> str:
    n = p.giorni_rimasti(oggi)
    if n is None:
        return "scadenza non indicata"
    data = f"{GIORNI_IT[p.scadenza.weekday()]} {p.scadenza:%d/%m}"
    if p.presunta:
        data += ", fine settimana"
    return {0: f"SCADE OGGI ({data})", 1: f"scade domani ({data})"}.get(n, f"scade {data} (tra {n} giorni)")


def riepilogo_testo(in_scad: list[Promo], altre: list[Promo], oggi: dt.date, soglia: int) -> str:
    lunedi, domenica = settimana(oggi)
    righe = [f"Promo della settimana {lunedi:%d/%m} – {domenica:%d/%m} (aggiornato {oggi:%d/%m})", ""]
    righe.append(f"IN SCADENZA (entro {soglia} giorni): {len(in_scad)}")
    for p in in_scad:
        righe += [f"  • {quando(p, oggi)} — {p.bookmaker}: {p.oggetto}", f"    {p.link}"]
    righe += ["", f"ALTRE PROMO BUONE: {len(altre)}"]
    for p in altre:
        righe += [f"  • {p.bookmaker}: {p.oggetto}  [{quando(p, oggi)}, ricevuta {p.ricevuta:%d/%m}]",
                  f"    {p.link}"]
    return "\n".join(righe)


def riepilogo_html(in_scad: list[Promo], altre: list[Promo], oggi: dt.date, soglia: int) -> str:
    e = html.escape
    lunedi, domenica = settimana(oggi)

    def blocco(p: Promo, evidenzia: bool) -> str:
        colore = "#c62f2f" if evidenzia and p.giorni_rimasti(oggi) in (0, 1) else "#5b6475"
        return (f'<tr><td style="padding:10px 0;border-bottom:1px solid #e5e7eb">'
                f'<div style="font-size:13px;color:{colore};font-weight:600">{e(quando(p, oggi))}</div>'
                f'<div style="font-size:15px;color:#1d2433;margin:2px 0"><b>{e(p.bookmaker)}</b> — '
                f'{e(p.oggetto)}</div>'
                f'<div style="font-size:12px;color:#5b6475">ricevuta il {p.ricevuta:%d/%m} · '
                f'<a href="{e(p.link)}" style="color:#2f6fdf">apri in Gmail</a></div></td></tr>')

    def sezione(titolo: str, lista: list[Promo], evidenzia: bool, vuoto: str) -> str:
        corpo = "".join(blocco(p, evidenzia) for p in lista) or \
            f'<tr><td style="padding:8px 0;color:#5b6475;font-size:14px">{vuoto}</td></tr>'
        return (f'<h2 style="font-size:16px;margin:22px 0 4px;color:#1d2433">{titolo}</h2>'
                f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0">{corpo}</table>')

    return (f'<div style="font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;'
            f'max-width:640px;margin:0 auto;padding:8px 4px">'
            f'<h1 style="font-size:20px;margin:0 0 4px;color:#1d2433">Promo della settimana</h1>'
            f'<div style="color:#5b6475;font-size:13px">lunedì {lunedi:%d/%m} – domenica {domenica:%d/%m}'
            f' · aggiornato {GIORNI_IT[oggi.weekday()]} {oggi:%d/%m}</div>'
            + sezione(f"⏰ In scadenza (entro {soglia} giorni) — {len(in_scad)}", in_scad, True,
                      "Nessuna promo buona in scadenza.")
            + sezione(f"✅ Altre promo buone — {len(altre)}", altre, False, "Nessuna.")
            + '<p style="color:#8a93a3;font-size:11px;margin-top:24px">Generato da '
              'pulizia-bookmakers/analisi.py. Promo ricevute da lunedì (senza scadenza scritta '
              'valgono fino a domenica) e promo delle settimane prima con una scadenza scritta '
              'non ancora passata. Scadenze riconosciute automaticamente dal testo: '
              'controlla sempre le condizioni nella mail originale.</p></div>')


def invia(account: dict, destinatario: str, oggetto: str, testo: str, corpo_html: str) -> None:
    msg = EmailMessage()
    msg["From"] = account["email"]
    msg["To"] = destinatario
    msg["Subject"] = oggetto
    msg.set_content(testo)
    msg.add_alternative(corpo_html, subtype="html")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
        s.login(account["email"], pulizia.password_per(account))
        s.send_message(msg)


def esegui_analisi(cfg: dict, invia_mail: bool, oggi: dt.date | None = None) -> bool:
    """Analizza e (se richiesto) invia il riepilogo. True se tutto ok."""
    an = {**ANALISI_DEFAULT, **cfg.get("analisi", {})}
    cfg["analisi"] = an
    if not an["account"]:
        print("ERRORE: in config.toml manca [analisi] account = \"...\"")
        return False
    account = next((a for a in cfg["account"] if a["email"].lower() == an["account"].lower()), None)
    if not account:
        print(f"ERRORE: l'account {an['account']} di [analisi] non è tra gli [[account]] del config.")
        return False

    oggi = oggi or dt.date.today()
    soglia = int(an["giorni_scadenza"])
    lunedi, domenica = settimana(oggi)
    print(f"=== Analisi promo: {account['email']} (settimana {lunedi:%d/%m} – {domenica:%d/%m}) ===")
    conn = imaplib.IMAP4_SSL(pulizia.IMAP_HOST)
    try:
        conn.login(account["email"], pulizia.password_per(account))
        conn.select(f'"{pulizia.cartella_speciale(conn, chr(92) + "All")}"', readonly=True)
        promo, analizzate = leggi_promo(conn, cfg, account["email"], oggi)
    finally:
        try:
            conn.logout()
        except Exception:
            pass

    in_scad, altre = ordina(promo, oggi, soglia)
    testo = riepilogo_testo(in_scad, altre, oggi, soglia)
    print(f"Mail dei bookmaker analizzate: {analizzate}\n")
    print(testo)

    if not invia_mail:
        print("\n(Prova: mail di riepilogo NON inviata.)")
        return True
    if not promo and not an["invia_se_vuoto"]:
        print("\nNiente da segnalare: mail non inviata.")
        return True
    destinatario = an["destinatario"] or account["email"]
    oggetto = (f"Promo della settimana ({GIORNI_IT[oggi.weekday()]} {oggi:%d/%m}): "
               f"{len(in_scad)} in scadenza, {len(altre)} altre buone")
    invia(account, destinatario, oggetto, testo, riepilogo_html(in_scad, altre, oggi, soglia))
    print(f"\nRiepilogo inviato a {destinatario}.")
    return True


def _parole_trovate(testo: str, parole: list[str]) -> list[str]:
    t = testo.lower()
    return [p for p in parole if p.lower() in t]


def _mittente_in_lista(nome: str, indirizzo: str, domini: list[str]) -> list[str]:
    """Voci della lista mittenti che corrispondono (stima: la ricerca vera la fa Gmail)."""
    testo = f"{nome} {indirizzo}".lower().replace(" ", "")
    dominio = indirizzo.lower().rsplit("@", 1)[-1]
    return [d for d in domini
            if dominio == d.lower() or dominio.endswith("." + d.lower())
            or d.lower().replace(" ", "") in testo]


def spiega(cfg: dict, cerca: str, oggi: dt.date | None = None, massimo: int = 10) -> bool:
    """Per le mail che contengono `cerca`, spiega passo per passo se e perché
    l'analisi le propone o le esclude. Solo lettura."""
    an = {**ANALISI_DEFAULT, **cfg.get("analisi", {})}
    account = next((a for a in cfg["account"] if a["email"].lower() == str(an["account"]).lower()), None)
    if not account:
        print("ERRORE: scegli prima l'account da analizzare.")
        return False
    oggi = oggi or dt.date.today()
    lunedi, domenica = settimana(oggi)
    filtro = cfg["filtro_promo"]
    soglia = int(an["giorni_scadenza"])
    indietro = max(int(an["giorni_recenti"]), (oggi - lunedi).days)
    cerca = cerca.replace('"', " ").strip()
    print(f"=== Mail con \"{cerca}\" su {account['email']}, ultimi {indietro} giorni ===")
    print(f"Settimana corrente: lunedì {lunedi:%d/%m} – domenica {domenica:%d/%m}\n")

    conn = imaplib.IMAP4_SSL(pulizia.IMAP_HOST)
    try:
        conn.login(account["email"], pulizia.password_per(account))
        conn.select(f'"{pulizia.cartella_speciale(conn, chr(92) + "All")}"', readonly=True)
        uids = pulizia.cerca(conn, f'"{cerca}" newer_than:{indietro + 1}d')
        if not uids:
            print("Nessuna mail trovata. Prova con un'altra parola (es. il nome del bookmaker).")
            return True
        uids = uids[-massimo:]  # le più recenti
        if len(uids) == massimo:
            print(f"(mostro le {massimo} più recenti)\n")
        typ, dati = conn.uid("FETCH", b",".join(uids).decode(), "(UID BODY.PEEK[])")
    finally:
        try:
            conn.logout()
        except Exception:
            pass

    messaggi = [email.message_from_bytes(p[1]) for p in dati if isinstance(p, tuple)]
    for n, msg in enumerate(reversed(messaggi), 1):
        oggetto = pulizia.decodifica(msg.get("Subject"))
        nome, indirizzo = parseaddr(pulizia.decodifica(msg.get("From")))
        testo = testo_della_mail(msg)
        try:
            ricevuta = parsedate_to_datetime(msg.get("Date")).astimezone().date()
        except (TypeError, ValueError):
            ricevuta = oggi
        print(f"{n}. {oggetto}")
        print(f"   Da: {nome} <{indirizzo}> — ricevuta {GIORNI_IT[ricevuta.weekday()]} {ricevuta:%d/%m}")

        voci = _mittente_in_lista(nome, indirizzo, cfg["bookmakers"]["domini"])
        if voci:
            print(f"   ✓ Mittente in lista ({', '.join(voci)})")
        else:
            dominio = indirizzo.rsplit("@", 1)[-1] if "@" in indirizzo else indirizzo
            print(f"   ✗ ESCLUSA: mittente non nella lista dei bookmaker. Se è un bookmaker, "
                  f"aggiungi \"{dominio}\" in Pulizia → Mittenti bookmaker.\n")
            continue

        inutili = _parole_trovate(oggetto, filtro["parole_inutili"])
        buone = _parole_trovate(oggetto, filtro["parole_interessanti"])
        if inutili:
            print(f"   ✗ ESCLUSA: promo inutile, l'oggetto contiene {', '.join(repr(p) for p in inutili)}"
                  " (le parole inutili hanno la precedenza).\n")
            continue
        if buone:
            print(f"   ✓ Promo buona: l'oggetto contiene {', '.join(repr(p) for p in buone)}")
        else:
            inizio = testo[:500]
            buone_t = _parole_trovate(inizio, filtro["parole_interessanti"])
            inutili_t = _parole_trovate(inizio, filtro["parole_inutili"])
            if buone_t and not inutili_t:
                print(f"   ✓ Promo buona: l'inizio del testo contiene {', '.join(repr(p) for p in buone_t)}")
            else:
                motivo = (f"l'inizio del testo contiene parole inutili ({', '.join(repr(p) for p in inutili_t)})"
                          if inutili_t else "né l'oggetto né l'inizio del testo contengono parole delle promo buone")
                print(f"   ✗ ESCLUSA: {motivo}.\n")
                continue

        candidati = scadenze_candidate(f"{oggetto}\n{testo}", ricevuta)
        if candidati:
            scadenza, frase = min(candidati)
            print(f"   • Scadenza {GIORNI_IT[scadenza.weekday()]} {scadenza:%d/%m}, dalla frase: \"{frase}\"")
            altre = sorted({f"{d:%d/%m} (\"{f}\")" for d, f in candidati if d != scadenza})
            if altre:
                print(f"     altre date trovate (vale la più vicina): {'; '.join(altre)}")
        elif ricevuta < lunedi:
            print("   ✗ ESCLUSA: ricevuta in una settimana precedente e senza scadenza scritta.\n")
            continue
        else:
            scadenza = domenica
            print(f"   • Nessuna scadenza scritta: vale fino a domenica {domenica:%d/%m}")

        if scadenza < oggi:
            print(f"   ✗ ESCLUSA: già scaduta ({scadenza:%d/%m}).\n")
        elif (scadenza - oggi).days <= soglia:
            print("   → PROPOSTA tra le promo IN SCADENZA.\n")
        else:
            print("   → PROPOSTA tra le ALTRE PROMO BUONE.\n")
    return True


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-c", "--config", default=Path(__file__).with_name("config.toml"), type=Path)
    ap.add_argument("--prova", action="store_true", help="mostra il riepilogo senza inviare la mail")
    ap.add_argument("--perche", metavar="TESTO",
                    help="spiega perché le mail che contengono TESTO sono proposte o escluse")
    args = ap.parse_args()
    print(f"[{dt.datetime.now():%d/%m/%Y %H:%M}]")
    try:
        cfg = pulizia.carica_config(args.config)
        ok = spiega(cfg, args.perche) if args.perche else esegui_analisi(cfg, invia_mail=not args.prova)
    except Exception as e:
        print(f"ERRORE: {e}")
        ok = False
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
