#!/usr/bin/env python3
"""Interfaccia web per pulizia.py: scegli account e operazione, guarda i risultati.

Avvio:   py interfaccia.py                  (o python3 interfaccia.py)
         py interfaccia.py -c C:\\percorso\\config.toml
Poi apri nel browser l'indirizzo che compare nel terminale. Dal telefono funziona
se è collegato allo stesso Wi-Fi del PC. Lascia aperta la finestra del terminale
finché usi la pagina; chiudila (o Ctrl+C) per spegnere l'interfaccia.

Accesso protetto da un codice: quello in config.toml ([interfaccia] codice_accesso)
oppure, se manca, un codice casuale mostrato nel terminale a ogni avvio.

Solo libreria standard di Python (3.11+).
"""

import argparse
import contextlib
import hmac
import json
import secrets
import socket
import sys
import threading
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import analisi
import modifica_config
import pulizia

PORTA = 8765
MAX_TENTATIVI = 8        # codici sbagliati prima del blocco
BLOCCO_SECONDI = 120


# ---------------------------------------------------------------- lavoro in corso

class Uscita:
    """Raccoglie l'output di pulizia.py; '\\r' sovrascrive l'ultima riga (avanzamento)."""

    def __init__(self, lavoro):
        self.lavoro = lavoro
        self.sovrascrivi = False  # dopo un '\r' il testo successivo rimpiazza la riga

    def write(self, s: str) -> int:
        if self.lavoro.eco:  # copia anche sul terminale/log (usato in Docker)
            sys.__stdout__.write(s)
            sys.__stdout__.flush()
        with self.lavoro.lock:
            for k, parte in enumerate(s.split("\r")):
                if k:
                    self.sovrascrivi = True
                if not parte:
                    continue
                if self.sovrascrivi and not parte.startswith("\n"):
                    t = self.lavoro.testo
                    self.lavoro.testo = t[: t.rfind("\n") + 1]
                self.sovrascrivi = False
                self.lavoro.testo += parte
        return len(s)

    def flush(self):
        pass


class Lavoro:
    """Una sola operazione alla volta, eseguita in un thread separato."""

    def __init__(self, eco: bool = False):
        self.lock = threading.Lock()
        self.eco = eco
        self.testo = ""
        self.in_corso = False
        self.titolo = ""

    def avvia(self, titolo: str, funzione) -> bool:
        with self.lock:
            if self.in_corso:
                return False
            self.in_corso, self.titolo = True, titolo
            self.testo = f"{titolo} — avviata alle {time.strftime('%H:%M:%S')}\n"

        def corpo():
            try:
                with contextlib.redirect_stdout(Uscita(self)):
                    funzione()
            except Exception as e:  # errore di configurazione, ecc.
                Uscita(self).write(f"\nERRORE: {e}\n")
            finally:
                with self.lock:
                    self.testo += f"\n— Finito alle {time.strftime('%H:%M:%S')}\n"
                    self.in_corso = False

        threading.Thread(target=corpo, daemon=True).start()
        return True

    def stato(self) -> dict:
        with self.lock:
            return {"in_corso": self.in_corso, "titolo": self.titolo, "testo": self.testo}


# ---------------------------------------------------------------- server

class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, indirizzo, config: Path, codice: str):
        super().__init__(indirizzo, Gestore)
        self.config = config
        self.codice = codice
        self.sessioni: set[str] = set()
        self.errori_accesso = 0
        self.bloccato_fino = 0.0
        self.lavoro = Lavoro()
        self.pianificazione = False  # True quando gira dentro servizio.py (Docker)


class Gestore(BaseHTTPRequestHandler):
    server: Server

    def log_message(self, *args):  # niente log di ogni richiesta nel terminale
        pass

    # ---- utilità
    def _invia(self, codice: int, corpo: bytes, tipo: str, extra: dict | None = None):
        self.send_response(codice)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(corpo)

    def _json(self, dati, codice=200):
        self._invia(codice, json.dumps(dati).encode(), "application/json; charset=utf-8")

    def _html(self, testo: str, extra=None):
        self._invia(200, testo.encode(), "text/html; charset=utf-8", extra)

    def _corpo(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(min(n, 100_000))

    def _autenticato(self) -> bool:
        c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        s = c.get("sessione")
        return bool(s) and s.value in self.server.sessioni

    def _config(self) -> dict:
        return pulizia.carica_config(self.server.config)  # riletto ogni volta

    # ---- GET
    def do_GET(self):
        if self.path.startswith("/api/") and not self._autenticato():
            return self._json({"errore": "accesso richiesto"}, 401)
        if self.path == "/":
            return self._html(PAGINA if self._autenticato() else pagina_accesso())
        if self.path == "/api/account":
            try:
                cfg = self._config()
            except Exception as e:
                return self._json({"errore": f"config non leggibile: {e}"}, 500)
            return self._json([
                {"i": i, "email": a["email"],
                 "modalita": "filtro promo" if a.get("filtro_promo") else "pulizia"}
                for i, a in enumerate(cfg["account"])
            ])
        if self.path == "/api/stato":
            return self._json(self.server.lavoro.stato())
        if self.path == "/api/impostazioni":
            try:
                cfg = self._config()
            except Exception as e:
                return self._json({"errore": f"config non leggibile: {e}"}, 500)
            an = cfg.get("analisi", {})
            orari = an.get("orari", ["08:00"])
            return self._json({
                "domini": cfg["bookmakers"]["domini"],
                "parole_interessanti": cfg["filtro_promo"]["parole_interessanti"],
                "parole_inutili": cfg["filtro_promo"]["parole_inutili"],
                "orari": [orari] if isinstance(orari, str) else orari,
                "analisi_account": an.get("account", ""),
                "account": [a["email"] for a in cfg["account"]],
                "pianificazione": self.server.pianificazione,
            })
        self._invia(404, b"non trovato", "text/plain")

    # ---- POST
    def do_POST(self):
        if self.path == "/accedi":
            return self._accedi()
        if not self._autenticato():
            return self._json({"errore": "accesso richiesto"}, 401)
        if self.path == "/api/avvia":
            return self._avvia()
        if self.path == "/api/impostazioni":
            return self._salva_impostazioni()
        if self.path == "/esci":
            c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
            if c.get("sessione"):
                self.server.sessioni.discard(c["sessione"].value)
            return self._json({"ok": True})
        self._invia(404, b"non trovato", "text/plain")

    def _accedi(self):
        srv = self.server
        if time.time() < srv.bloccato_fino:
            return self._html(pagina_accesso("Troppi tentativi: riprova tra qualche minuto."))
        codice = parse_qs(self._corpo().decode(errors="replace")).get("codice", [""])[0].strip()
        if not hmac.compare_digest(codice.encode(), srv.codice.encode()):
            srv.errori_accesso += 1
            if srv.errori_accesso >= MAX_TENTATIVI:
                srv.errori_accesso, srv.bloccato_fino = 0, time.time() + BLOCCO_SECONDI
            return self._html(pagina_accesso("Codice sbagliato."))
        srv.errori_accesso = 0
        token = secrets.token_urlsafe(32)
        srv.sessioni.add(token)
        self._invia(303, b"", "text/plain", {
            "Location": "/",
            "Set-Cookie": f"sessione={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000",
        })

    def _avvia(self):
        try:
            richiesta = json.loads(self._corpo() or b"{}")
            cfg = self._config()
        except Exception as e:
            return self._json({"errore": str(e)}, 400)

        op = richiesta.get("operazione")
        if op == "perche":
            cerca = str(richiesta.get("testo") or "").replace('"', " ").strip()[:100]
            if not cerca:
                return self._json({"errore": "Scrivi cosa cercare (es. domusbet)."}, 400)
            if not self.server.lavoro.avvia(f'Perché "{cerca}"', lambda: analisi.spiega(cfg, cerca)):
                return self._json({"errore": "C'è già un'operazione in corso."}, 409)
            return self._json({"ok": True})
        if op == "analisi":  # usa l'account di [analisi], non le caselle
            invia = bool(richiesta.get("invia"))
            titolo = "Analisi promo" + (" con invio mail" if invia else "")
            if not self.server.lavoro.avvia(titolo, lambda: analisi.esegui_analisi(cfg, invia)):
                return self._json({"errore": "C'è già un'operazione in corso."}, 409)
            return self._json({"ok": True})

        scelti = {int(i) for i in richiesta.get("account", [])}
        cfg["account"] = [a for i, a in enumerate(cfg["account"]) if i in scelti]
        if not cfg["account"]:
            return self._json({"errore": "Seleziona almeno un account."}, 400)

        dettagli = bool(richiesta.get("dettagli", True))
        if op == "anteprima":
            titolo, fn = "Anteprima", lambda: pulizia.esegui_su_account(cfg, False, dettagli)
        elif op == "esegui":
            titolo, fn = "Esecuzione", lambda: pulizia.esegui_su_account(cfg, True, dettagli)
        elif op == "mittenti":
            minimo = max(1, int(richiesta.get("minimo") or 1))
            uscita = self.server.config.with_name("mittenti.txt")
            titolo, fn = "Elenco mittenti", lambda: pulizia.elenca_mittenti(cfg, uscita, minimo)
        else:
            return self._json({"errore": "Operazione sconosciuta."}, 400)

        if not self.server.lavoro.avvia(titolo, fn):
            return self._json({"errore": "C'è già un'operazione in corso."}, 409)
        self._json({"ok": True})

    def _salva_impostazioni(self):
        try:
            richiesta = json.loads(self._corpo() or b"{}")
            campo = richiesta.get("campo")
            if campo == "analisi_account":
                email = str(richiesta.get("valori") or "").strip()
                if email.lower() not in {a["email"].lower() for a in self._config()["account"]}:
                    raise ValueError("Scegli uno degli account del config.")
                modifica_config.salva(self.server.config, "analisi", "account", email)
                return self._json({"ok": True, "valori": email})
            if campo not in CAMPI_MODIFICABILI:
                raise ValueError("Campo sconosciuto.")
            valori = pulisci_valori(campo, richiesta.get("valori"))
            sezione, chiave = CAMPI_MODIFICABILI[campo]
            if campo == "orari" and self.server.pianificazione:
                segna_orari_passati(self.server.config.with_name("stato.json"), valori)
            modifica_config.salva(self.server.config, sezione, chiave, valori)
        except Exception as e:
            return self._json({"errore": str(e)}, 400)
        self._json({"ok": True, "valori": valori})


# ---------------------------------------------------------------- impostazioni

CAMPI_MODIFICABILI = {
    "domini": ("bookmakers", "domini"),
    "parole_interessanti": ("filtro_promo", "parole_interessanti"),
    "parole_inutili": ("filtro_promo", "parole_inutili"),
    "orari": ("analisi", "orari"),
}


def pulisci_valori(campo: str, valori) -> list[str]:
    """Controlla e normalizza una lista arrivata dalla pagina."""
    if not isinstance(valori, list) or len(valori) > 500:
        raise ValueError("Elenco non valido.")
    puliti, visti = [], set()
    for v in valori:
        if not isinstance(v, str):
            raise ValueError("Elenco non valido.")
        v = v.strip()
        if not v or v.lower() in visti:
            continue
        if len(v) > 100 or any(ord(c) < 32 for c in v):
            raise ValueError(f"Voce non valida: {v[:30]!r}")
        if campo == "domini" and "@" not in v and any(
                v.lower() == g or v.lower().endswith("." + g) for g in pulizia.PROVIDER_GENERICI):
            raise ValueError(f"{v} è un servizio di posta personale: cancelleresti le mail di "
                             "persone vere. Se vuoi un singolo mittente scrivi l'indirizzo completo.")
        if campo == "orari":
            try:
                v = time.strftime("%H:%M", time.strptime(v, "%H:%M"))
            except ValueError:
                raise ValueError(f"Orario non valido: {v} (formato HH:MM, es. 13:00)") from None
        visti.add(v.lower())
        puliti.append(v)
    if campo == "orari" and not puliti:
        raise ValueError("Serve almeno un orario.")
    if campo == "orari":
        puliti.sort()
    return puliti


def segna_orari_passati(file_stato: Path, orari: list[str]) -> None:
    """Un orario nuovo già passato oggi non deve far partire la mail subito."""
    try:
        stato = json.loads(file_stato.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stato = {}
    adesso = time.strftime("%H:%M")
    oggi = time.strftime("%Y-%m-%d")
    eseguite = stato.get("eseguite", [])
    for o in orari:
        if o <= adesso and f"{oggi} {o}" not in eseguite:
            eseguite.append(f"{oggi} {o}")
    stato["eseguite"] = eseguite[-60:]
    try:
        file_stato.write_text(json.dumps(stato, indent=2), encoding="utf-8")
    except OSError:
        pass


# ---------------------------------------------------------------- pagine

STILE = """
:root{--bg:#f6f7f9;--card:#fff;--txt:#1d2433;--sub:#5b6475;--bordo:#dde1e8;
--acc:#2f6fdf;--acc-txt:#fff;--peri:#c62f2f;--ok:#1f8a4c;--pre:#0f1520;--pre-txt:#d7dde8}
@media (prefers-color-scheme:dark){:root{--bg:#10141b;--card:#181e28;--txt:#e6e9ef;
--sub:#98a2b3;--bordo:#2a3240;--acc:#5b8ff0;--peri:#ef5a5a;--ok:#3fbf73;--pre:#0a0e14}}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--txt);
font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:760px;margin:0 auto;padding:16px}
h1{font-size:1.35rem;margin:8px 0 16px}
h2{font-size:1rem;margin:0 0 10px;color:var(--sub);font-weight:600}
.card{background:var(--card);border:1px solid var(--bordo);border-radius:12px;
padding:14px 16px;margin-bottom:14px}
label.riga{display:flex;align-items:center;gap:10px;padding:8px 0;cursor:pointer}
label.riga+label.riga{border-top:1px solid var(--bordo)}
input[type=checkbox],input[type=radio]{width:20px;height:20px;accent-color:var(--acc);flex:none}
.email{flex:1;min-width:0;overflow-wrap:anywhere}
.badge{font-size:.75rem;padding:2px 8px;border-radius:99px;border:1px solid var(--bordo);
color:var(--sub);white-space:nowrap}
.desc{display:block;font-size:.85rem;color:var(--sub)}
.azioni{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
button{font:inherit;border:0;border-radius:10px;padding:11px 18px;cursor:pointer;
background:var(--acc);color:var(--acc-txt);font-weight:600}
button.secondario{background:transparent;color:var(--acc);border:1px solid var(--bordo)}
button.pericolo{background:var(--peri)}
button:disabled{opacity:.5;cursor:default}
.link{background:none;color:var(--sub);padding:4px;font-weight:400;text-decoration:underline}
.stato{font-size:.9rem;color:var(--sub)}
.stato.attivo{color:var(--acc)} .stato.err{color:var(--peri)}
pre{background:var(--pre);color:var(--pre-txt);border-radius:10px;padding:12px;margin:0;
max-height:60vh;overflow:auto;font:13px/1.4 ui-monospace,Consolas,monospace;
white-space:pre-wrap;overflow-wrap:anywhere}
.testa{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px}
.testa h2{margin:0}
input[type=number],input[type=password]{font:inherit;padding:8px 10px;border-radius:8px;
border:1px solid var(--bordo);background:var(--bg);color:var(--txt)}
input[type=number]{width:72px}
.stato.ok{color:var(--ok)}
.schede{display:flex;gap:4px;background:var(--card);border:1px solid var(--bordo);
border-radius:12px;padding:4px;margin-bottom:14px;position:sticky;top:8px;z-index:2}
.schede button{flex:1;background:transparent;color:var(--sub);padding:10px;border-radius:9px}
.schede button[aria-selected=true]{background:var(--acc);color:var(--acc-txt)}
.aggiungi{display:flex;gap:8px;margin:10px 0}
.aggiungi input,input[type=time]{flex:1;min-width:0;font:inherit;padding:9px 10px;border-radius:8px;
border:1px solid var(--bordo);background:var(--bg);color:var(--txt)}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{display:inline-flex;align-items:center;gap:2px;padding:3px 4px 3px 10px;border-radius:99px;
border:1px solid var(--bordo);background:var(--bg);font-size:.9rem;max-width:100%}
.chip span{overflow-wrap:anywhere}
.chip button{background:none;color:var(--sub);padding:2px 7px;font-size:1.05rem;line-height:1;border-radius:99px}
.chip button:hover{color:var(--peri)}
select{font:inherit;padding:8px 10px;border-radius:8px;border:1px solid var(--bordo);
background:var(--bg);color:var(--txt);max-width:60%}
.riga-orario{display:flex;gap:10px;align-items:center;margin-top:8px;max-width:320px}
"""


def pagina_accesso(messaggio: str = "") -> str:
    avviso = f'<p class="stato err">{messaggio}</p>' if messaggio else ""
    return f"""<!doctype html><html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pulizia bookmaker</title><style>{STILE}</style></head><body><main>
<h1>Pulizia bookmaker</h1>
<form class="card" method="post" action="/accedi">
<h2>Codice di accesso</h2>
<p class="desc">Lo trovi nella finestra del terminale dove hai avviato l'interfaccia.</p>
<div class="azioni"><input type="password" name="codice" inputmode="numeric"
autocomplete="current-password" autofocus required>
<button type="submit">Entra</button></div>{avviso}
</form></main></body></html>"""


PAGINA = """<!doctype html><html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pulizia bookmaker</title><style>""" + STILE + """</style></head><body><main>
<div class="testa"><h1>Pulizia bookmaker</h1>
<button class="link" id="esci" type="button">Esci</button></div>

<nav class="schede" role="tablist">
  <button type="button" role="tab" data-scheda="pulizia">Pulizia</button>
  <button type="button" role="tab" data-scheda="analisi">Analisi</button>
</nav>

<!-- ============================== PULIZIA -->
<div id="scheda-pulizia" class="scheda" role="tabpanel">
<section class="card">
  <div class="testa"><h2>Account</h2>
  <button class="link" id="tutti" type="button">Seleziona tutti</button></div>
  <div id="account"><p class="stato">Caricamento…</p></div>
</section>

<section class="card">
  <h2>Operazione</h2>
  <label class="riga"><input type="radio" name="op" value="anteprima" checked>
    <span>Anteprima<span class="desc">Mostra cosa verrebbe fatto, senza toccare nulla.</span></span></label>
  <label class="riga"><input type="radio" name="op" value="esegui">
    <span>Esegui davvero<span class="desc">Account "pulizia": Cestino per le promo più vecchie di 2 mesi. Account "filtro promo": Cestino per le inutili, etichetta per le buone.</span></span></label>
  <label class="riga"><input type="radio" name="op" value="mittenti">
    <span>Elenco mittenti<span class="desc">Tutti i mittenti, con la riga pronta da incollare qui sotto. Non tocca nulla.</span></span></label>
  <label class="riga" id="riga-minimo" hidden><span class="email">Solo mittenti con almeno</span>
    <input type="number" id="minimo" min="1" value="1"><span>mail</span></label>
  <label class="riga" id="riga-dettagli"><input type="checkbox" id="dettagli" checked>
    <span>Elenca le singole mail</span></label>
  <div class="azioni" style="margin-top:10px">
    <button id="avvia" type="button">Avvia anteprima</button>
  </div>
</section>

<section class="card" id="ed-domini">
  <h2>Mittenti bookmaker</h2>
  <p class="desc">Le mail di questi mittenti vengono pulite e analizzate. Va bene il dominio
  (snai.it) o il nome come appare in Gmail (Fastbet). Puoi incollare anche la riga di "Elenco mittenti".</p>
</section>
</div>

<!-- ============================== ANALISI -->
<div id="scheda-analisi" class="scheda" role="tabpanel" hidden>
<section class="card">
  <h2>Analisi promo</h2>
  <p class="desc">Trova le promo buone e quelle in scadenza. Solo lettura: non sposta e non cancella nulla.</p>
  <label class="riga"><span class="email">Account da analizzare</span>
    <select id="an-account" aria-label="Account da analizzare"></select></label>
  <span class="stato" id="stato-account"></span>
  <label class="riga"><input type="checkbox" id="invia">
    <span>Invia anche la mail di riepilogo</span></label>
  <div class="azioni" style="margin-top:10px">
    <button id="analizza" type="button">Analizza promo</button>
  </div>
</section>

<section class="card">
  <h2>Perché una promo non compare?</h2>
  <p class="desc">Scrivi il nome del bookmaker o una parola dell'oggetto: per ogni mail trovata
  ti spiego se è proposta o esclusa, e perché.</p>
  <div class="aggiungi"><input type="text" id="perche-testo" placeholder="es. domusbet" aria-label="Cosa cercare">
  <button class="secondario" id="perche" type="button">Controlla</button></div>
</section>

<section class="card">
  <h2>Invio automatico della mail</h2>
  <p class="desc" id="nota-orari"></p>
  <div id="orari" class="lista-orari"></div>
  <div class="azioni" style="margin-top:10px">
    <button class="secondario" id="aggiungi-orario" type="button">+ Aggiungi orario</button>
    <button id="salva-orari" type="button" disabled>Salva</button>
    <span class="stato" id="stato-orari"></span>
  </div>
</section>

<section class="card" id="ed-parole_interessanti">
  <h2>Parole delle promo buone</h2>
  <p class="desc">Se l'oggetto (o l'inizio del testo) contiene una di queste, la promo è "buona".</p>
</section>

<section class="card" id="ed-parole_inutili">
  <h2>Parole delle promo inutili</h2>
  <p class="desc">Hanno la precedenza: "Classifica: in palio un bonus" resta inutile.</p>
</section>
</div>

<!-- ============================== RISULTATI (comuni) -->
<section class="card" id="risultati">
  <div class="testa"><h2>Risultati <span class="stato" id="stato"></span></h2>
  <button class="secondario" id="copia" type="button">Copia</button></div>
  <pre id="out">Nessuna operazione ancora.</pre>
</section>
</main>
<script>
const $ = s => document.querySelector(s);
const out = $("#out"), stato = $("#stato"), avvia = $("#avvia"), analizza = $("#analizza");
let timer = null, impostazioni = null;

/* ---------- schede */
function mostraScheda(nome) {
  if (!["pulizia", "analisi"].includes(nome)) nome = "pulizia";
  document.querySelectorAll(".scheda").forEach(s => s.hidden = s.id !== "scheda-" + nome);
  document.querySelectorAll("[data-scheda]").forEach(b => b.setAttribute("aria-selected", b.dataset.scheda === nome));
  if (location.hash !== "#" + nome) history.replaceState(null, "", "#" + nome);
}
document.querySelectorAll("[data-scheda]").forEach(b => b.onclick = () => mostraScheda(b.dataset.scheda));
mostraScheda(location.hash.slice(1));

/* ---------- api */
async function api(percorso, dati) {
  const r = await fetch(percorso, dati === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(dati)});
  if (r.status === 401) { location.reload(); throw new Error("accesso"); }
  const j = await r.json();
  if (!r.ok) throw new Error(j.errore || r.statusText);
  return j;
}
function segnala(el, testo, tipo) { el.className = "stato" + (tipo ? " " + tipo : ""); el.textContent = testo; }

/* ---------- pulizia */
function op() { return document.querySelector("input[name=op]:checked").value; }
function aggiornaPulsante() {
  const o = op();
  avvia.textContent = {anteprima: "Avvia anteprima", esegui: "Esegui davvero", mittenti: "Elenca mittenti"}[o];
  avvia.className = o === "esegui" ? "pericolo" : "";
  $("#riga-minimo").hidden = o !== "mittenti";
  $("#riga-dettagli").hidden = o === "mittenti";
}
document.querySelectorAll("input[name=op]").forEach(r => r.addEventListener("change", aggiornaPulsante));

async function caricaAccount() {
  const box = $("#account");
  try {
    const lista = await api("/api/account");
    box.innerHTML = "";
    if (!lista.length) { box.innerHTML = '<p class="stato">Nessun account in config.toml.</p>'; return; }
    for (const a of lista) {
      const l = document.createElement("label");
      l.className = "riga";
      l.innerHTML = '<input type="checkbox" checked><span class="email"></span><span class="badge"></span>';
      l.querySelector("input").value = a.i;
      l.querySelector(".email").textContent = a.email;
      l.querySelector(".badge").textContent = a.modalita;
      box.appendChild(l);
    }
  } catch (e) { box.innerHTML = '<p class="stato err"></p>'; box.firstChild.textContent = e.message; }
}
$("#tutti").onclick = () => {
  const c = [...document.querySelectorAll("#account input")];
  const tutti = c.every(x => x.checked);
  c.forEach(x => x.checked = !tutti);
};

async function lancia(dati) {
  try {
    await api("/api/avvia", dati);
    $("#risultati").scrollIntoView({behavior: "smooth", block: "start"});
    controlla();
  } catch (e) { segnala(stato, e.message, "err"); }
}
avvia.onclick = () => {
  const account = [...document.querySelectorAll("#account input:checked")].map(x => +x.value);
  if (!account.length) { segnala(stato, "Seleziona almeno un account.", "err"); return; }
  if (op() === "esegui" && !confirm(`Agire davvero su ${account.length} account?\\nLe mail andranno nel Cestino (recuperabili per 30 giorni).`)) return;
  lancia({account, operazione: op(), dettagli: $("#dettagli").checked, minimo: +$("#minimo").value});
};
analizza.onclick = () => lancia({operazione: "analisi", invia: $("#invia").checked});
$("#perche").onclick = () => lancia({operazione: "perche", testo: $("#perche-testo").value});
$("#perche-testo").addEventListener("keydown", e => { if (e.key === "Enter") $("#perche").click(); });

/* ---------- editor di elenchi (mittenti, parole) */
function separa(testo) {
  const tra_virgolette = [...testo.matchAll(/"([^"]+)"|'([^']+)'/g)].map(m => m[1] || m[2]);
  return (tra_virgolette.length ? tra_virgolette : testo.split(/[,;\\n]+/)).map(s => s.trim()).filter(Boolean);
}

function editorElenco(campo, segnaposto) {
  const card = $("#ed-" + campo);
  card.insertAdjacentHTML("beforeend", `
    <div class="aggiungi"><input type="text" placeholder="${segnaposto}" aria-label="Aggiungi">
    <button class="secondario" type="button">Aggiungi</button></div>
    <div class="chips"></div>
    <div class="azioni" style="margin-top:10px">
      <button type="button" class="salva" disabled>Salva</button>
      <button type="button" class="link annulla" hidden>Annulla modifiche</button>
      <span class="stato"></span></div>`);
  const input = card.querySelector(".aggiungi input"), chips = card.querySelector(".chips");
  const salvaBtn = card.querySelector(".salva"), annulla = card.querySelector(".annulla");
  const msg = card.querySelector(".azioni .stato");
  let salvati = [...impostazioni[campo]], valori = [...salvati];

  function modificato() { return JSON.stringify(valori) !== JSON.stringify(salvati); }
  function disegna() {
    chips.innerHTML = "";
    for (const v of valori) {
      const c = document.createElement("span");
      c.className = "chip";
      c.innerHTML = '<span></span><button type="button" aria-label="Rimuovi">×</button>';
      c.firstChild.textContent = v;
      c.lastChild.onclick = () => { valori = valori.filter(x => x !== v); disegna(); };
      chips.appendChild(c);
    }
    if (!valori.length) chips.innerHTML = '<span class="stato">Elenco vuoto.</span>';
    salvaBtn.disabled = !modificato();
    annulla.hidden = !modificato();
    if (modificato()) segnala(msg, "Modifiche non salvate", "attivo"); else if (msg.textContent.startsWith("Modifiche")) segnala(msg, "");
  }
  function aggiungi() {
    const nuovi = separa(input.value);
    const presenti = new Set(valori.map(v => v.toLowerCase()));
    for (const n of nuovi) if (!presenti.has(n.toLowerCase())) { valori.push(n); presenti.add(n.toLowerCase()); }
    input.value = "";
    disegna();
  }
  card.querySelector(".aggiungi button").onclick = aggiungi;
  input.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); aggiungi(); } });
  annulla.onclick = () => { valori = [...salvati]; disegna(); };
  salvaBtn.onclick = async () => {
    salvaBtn.disabled = true;
    try {
      const r = await api("/api/impostazioni", {campo, valori});
      salvati = [...r.valori]; valori = [...r.valori];
      disegna(); segnala(msg, "Salvato ✓", "ok");
    } catch (e) { salvaBtn.disabled = false; segnala(msg, e.message, "err"); }
  };
  disegna();
}

/* ---------- orari */
function editorOrari() {
  const box = $("#orari"), salvaBtn = $("#salva-orari"), msg = $("#stato-orari");
  let salvati = [...impostazioni.orari];
  function valori() { return [...box.querySelectorAll("input")].map(i => i.value).filter(Boolean).sort(); }
  function aggiorna() {
    const cambiati = JSON.stringify(valori()) !== JSON.stringify([...salvati].sort());
    salvaBtn.disabled = !cambiati;
    if (cambiati) segnala(msg, "Modifiche non salvate", "attivo");
  }
  function riga(v) {
    const r = document.createElement("div");
    r.className = "riga-orario";
    r.innerHTML = '<input type="time" required><button type="button" class="link">Rimuovi</button>';
    r.firstChild.value = v;
    r.firstChild.oninput = aggiorna;
    r.lastChild.onclick = () => { if (box.children.length > 1) { r.remove(); aggiorna(); } };
    box.appendChild(r);
  }
  salvati.forEach(riga);
  $("#aggiungi-orario").onclick = () => { riga("18:00"); aggiorna(); };
  salvaBtn.onclick = async () => {
    salvaBtn.disabled = true;
    try {
      const r = await api("/api/impostazioni", {campo: "orari", valori: valori()});
      salvati = r.valori; box.innerHTML = ""; salvati.forEach(riga);
      segnala(msg, "Salvato ✓ — prossimo invio alle " + prossimo(salvati), "ok");
    } catch (e) { salvaBtn.disabled = false; segnala(msg, e.message, "err"); }
  };
}
function prossimo(orari) {
  const ora = new Date().toTimeString().slice(0, 5);
  const oggi = orari.find(o => o > ora);
  return oggi ? oggi + " di oggi" : orari[0] + " di domani";
}

function sceltaAccount() {
  const sel = $("#an-account"), msg = $("#stato-account");
  const attuale = impostazioni.analisi_account || "";
  sel.innerHTML = "";
  if (!attuale) sel.add(new Option("— scegli l'account —", ""));
  for (const e of impostazioni.account) sel.add(new Option(e, e));
  sel.value = impostazioni.account.find(e => e.toLowerCase() === attuale.toLowerCase()) || "";
  analizza.disabled = !sel.value;
  if (!attuale) segnala(msg, "Scegli l'account: senza, l'analisi e la mail automatica non partono.", "err");
  sel.onchange = async () => {
    if (!sel.value) return;
    try {
      const r = await api("/api/impostazioni", {campo: "analisi_account", valori: sel.value});
      impostazioni.analisi_account = r.valori;
      if (sel.options[0].value === "") sel.remove(0);
      analizza.disabled = false;
      segnala(msg, "Salvato ✓", "ok");
    } catch (e) { segnala(msg, e.message, "err"); }
  };
}

async function caricaImpostazioni() {
  try {
    impostazioni = await api("/api/impostazioni");
  } catch (e) { segnala(stato, e.message, "err"); return; }
  editorElenco("domini", "es. fastbet.it, Netwin");
  editorElenco("parole_interessanti", "es. ricarica, free bet");
  editorElenco("parole_inutili", "es. sondaggio, classifica");
  sceltaAccount();
  $("#nota-orari").textContent = impostazioni.pianificazione
    ? "Ogni giorno a questi orari ti arriva la mail di riepilogo. Le modifiche valgono subito."
    : "Attenzione: l'invio automatico funziona solo con Docker (servizio.py). Qui puoi comunque modificare gli orari.";
  editorOrari();
}

/* ---------- risultati */
function mostra(s) {
  const inFondo = out.scrollHeight - out.scrollTop - out.clientHeight < 40;
  out.textContent = s.testo || "Nessuna operazione ancora.";
  if (inFondo) out.scrollTop = out.scrollHeight;
  avvia.disabled = s.in_corso;
  analizza.disabled = s.in_corso || !(impostazioni && impostazioni.analisi_account);
  segnala(stato, s.in_corso ? s.titolo + " in corso…" : "", s.in_corso ? "attivo" : "");
}
async function controlla() {
  try {
    const s = await api("/api/stato");
    mostra(s);
    clearTimeout(timer);
    if (s.in_corso) timer = setTimeout(controlla, 1000);
  } catch (e) { if (e.message !== "accesso") segnala(stato, e.message, "err"); }
}

$("#copia").onclick = async () => {
  try { await navigator.clipboard.writeText(out.textContent); $("#copia").textContent = "Copiato"; }
  catch { const r = document.createRange(); r.selectNodeContents(out);
          const s = getSelection(); s.removeAllRanges(); s.addRange(r); $("#copia").textContent = "Selezionato"; }
  setTimeout(() => $("#copia").textContent = "Copia", 1500);
};
$("#esci").onclick = async () => { await fetch("/esci", {method: "POST"}); location.reload(); };
window.addEventListener("beforeunload", e => {
  if (document.querySelector(".salva:not([disabled])") || !$("#salva-orari").disabled) e.preventDefault();
});

aggiornaPulsante();
caricaAccount();
caricaImpostazioni().then(controlla);
</script></body></html>"""


# ---------------------------------------------------------------- avvio

def ip_locale() -> str:
    """IP del PC nella rete di casa (nessun dato viene inviato)."""
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    return "127.0.0.1"


def codice_accesso(cfg: dict) -> tuple[str, bool]:
    """(codice, è_casuale): quello del config o uno casuale di 6 cifre."""
    codice = str(cfg.get("interfaccia", {}).get("codice_accesso", "")).strip()
    if codice:
        return codice, False
    return f"{secrets.randbelow(10**6):06d}", True


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-c", "--config", default=Path(__file__).with_name("config.toml"),
                    type=Path, help="file di configurazione (default: config.toml)")
    ap.add_argument("-p", "--porta", type=int, default=PORTA)
    ap.add_argument("--solo-pc", action="store_true",
                    help="raggiungibile solo da questo PC, non dal telefono")
    args = ap.parse_args()

    cfg = pulizia.carica_config(args.config)  # verifica subito che il config sia valido
    codice, codice_casuale = codice_accesso(cfg)

    host = "127.0.0.1" if args.solo_pc else "0.0.0.0"
    srv = Server((host, args.porta), args.config.resolve(), codice)

    print("\nInterfaccia avviata. Tieni aperta questa finestra finché la usi.\n")
    print(f"  Da questo PC:   http://localhost:{args.porta}")
    if not args.solo_pc:
        print(f"  Dal telefono:   http://{ip_locale()}:{args.porta}   (stesso Wi-Fi)")
    print(f"\n  Codice di accesso: {codice}"
          + ("   (casuale: cambia a ogni avvio)" if codice_casuale else ""))
    print("\nPer chiudere: Ctrl+C o chiudi la finestra.\n")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nInterfaccia chiusa.")


if __name__ == "__main__":
    main()
