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
        self._invia(404, b"non trovato", "text/plain")

    # ---- POST
    def do_POST(self):
        if self.path == "/accedi":
            return self._accedi()
        if not self._autenticato():
            return self._json({"errore": "accesso richiesto"}, 401)
        if self.path == "/api/avvia":
            return self._avvia()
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
    <span>Esegui davvero<span class="desc">Pulizia o filtro promo secondo l'account: sposta nel Cestino (recuperabili 30 giorni) ed etichetta.</span></span></label>
  <label class="riga"><input type="radio" name="op" value="mittenti">
    <span>Elenco mittenti<span class="desc">Tutti i mittenti, con la riga pronta da incollare nel config. Non tocca nulla.</span></span></label>
  <label class="riga" id="riga-minimo" hidden><span class="email">Solo mittenti con almeno</span>
    <input type="number" id="minimo" min="1" value="1"><span>mail</span></label>
  <label class="riga"><input type="radio" name="op" value="analisi">
    <span>Analisi promo<span class="desc">Promo buone e in scadenza dell'account in [analisi] del config (le caselle sopra non contano). Non tocca nulla.</span></span></label>
  <label class="riga" id="riga-invia" hidden><input type="checkbox" id="invia">
    <span>Invia anche la mail di riepilogo</span></label>
  <label class="riga" id="riga-dettagli"><input type="checkbox" id="dettagli" checked>
    <span>Elenca le singole mail</span></label>
  <div class="azioni" style="margin-top:10px">
    <button id="avvia" type="button">Avvia anteprima</button>
    <span class="stato" id="stato"></span>
  </div>
</section>

<section class="card">
  <div class="testa"><h2>Risultati</h2>
  <button class="secondario" id="copia" type="button">Copia</button></div>
  <pre id="out">Nessuna operazione ancora.</pre>
</section>
</main>
<script>
const $ = s => document.querySelector(s);
const out = $("#out"), stato = $("#stato"), avvia = $("#avvia");
let timer = null;

function op() { return document.querySelector("input[name=op]:checked").value; }

function aggiornaPulsante() {
  const o = op();
  avvia.textContent = {anteprima: "Avvia anteprima", esegui: "Esegui davvero", mittenti: "Elenca mittenti", analisi: "Analizza promo"}[o];
  avvia.className = o === "esegui" ? "pericolo" : "";
  $("#riga-minimo").hidden = o !== "mittenti";
  $("#riga-dettagli").hidden = o === "mittenti" || o === "analisi";
  $("#riga-invia").hidden = o !== "analisi";
}
document.querySelectorAll("input[name=op]").forEach(r => r.addEventListener("change", aggiornaPulsante));

async function api(percorso, dati) {
  const r = await fetch(percorso, dati === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(dati)});
  if (r.status === 401) { location.reload(); throw new Error("accesso"); }
  const j = await r.json();
  if (!r.ok) throw new Error(j.errore || r.statusText);
  return j;
}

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

function mostra(s) {
  const inFondo = out.scrollHeight - out.scrollTop - out.clientHeight < 40;
  out.textContent = s.testo || "Nessuna operazione ancora.";
  if (inFondo) out.scrollTop = out.scrollHeight;
  avvia.disabled = s.in_corso;
  stato.className = "stato" + (s.in_corso ? " attivo" : "");
  stato.textContent = s.in_corso ? s.titolo + " in corso…" : "";
}

async function controlla() {
  try {
    const s = await api("/api/stato");
    mostra(s);
    clearTimeout(timer);
    if (s.in_corso) timer = setTimeout(controlla, 1000);
  } catch (e) { if (e.message !== "accesso") { stato.className = "stato err"; stato.textContent = e.message; } }
}

avvia.onclick = async () => {
  const account = [...document.querySelectorAll("#account input:checked")].map(x => +x.value);
  if (!account.length && op() !== "analisi") { stato.className = "stato err"; stato.textContent = "Seleziona almeno un account."; return; }
  if (op() === "esegui" && !confirm(`Agire davvero su ${account.length} account?\\nLe mail andranno nel Cestino (recuperabili per 30 giorni).`)) return;
  try {
    await api("/api/avvia", {account, operazione: op(), dettagli: $("#dettagli").checked, invia: $("#invia").checked, minimo: +$("#minimo").value});
    out.scrollTop = 0;
    controlla();
  } catch (e) { stato.className = "stato err"; stato.textContent = e.message; }
};

$("#copia").onclick = async () => {
  try { await navigator.clipboard.writeText(out.textContent); $("#copia").textContent = "Copiato"; }
  catch { const r = document.createRange(); r.selectNodeContents(out);
          const s = getSelection(); s.removeAllRanges(); s.addRange(r); $("#copia").textContent = "Selezionato"; }
  setTimeout(() => $("#copia").textContent = "Copia", 1500);
};

$("#esci").onclick = async () => { await fetch("/esci", {method: "POST"}); location.reload(); };

aggiornaPulsante();
caricaAccount();
controlla();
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
