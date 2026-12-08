# Pulizia mail bookmaker (multi-account Gmail)

Script Python che si collega a più account Gmail e gestisce le mail dei bookmaker.

- **Pulizia** (default): sposta nel Cestino le mail dei bookmaker più vecchie di
  2 mesi, senza allegati e che non sono di iscrizione/conferma account.
- **Filtro promo** (account con `filtro_promo = true`): le promo interessanti
  (bonus ricarica, freebet, cashback...) ricevono l'etichetta "Promo bonus",
  quelle inutili (sondaggi, classifiche, "scopri i nostri giochi"...) vanno
  subito nel Cestino.
- **Analisi promo** (`analisi.py`, automatica ogni mattina): trova le promo
  buone e quelle in scadenza e ti manda una mail di riepilogo. Solo lettura.
- **Elenco mittenti** (`--mittenti`): mostra tutti i mittenti delle tue mail, per
  decidere quali aggiungere alla lista dei bookmaker.

Il Cestino di Gmail conserva le mail per 30 giorni. Solo libreria standard,
Python 3.11+.

## Setup (una volta)
1. Per ogni account Gmail: attiva la verifica in 2 passaggi e crea una
   **password per le app** su https://myaccount.google.com/apppasswords
   (controlla in alto a destra di essere sull'account giusto).
2. `cp config.example.toml config.toml` e inserisci email + password per le app.
   `config.toml` è escluso da git: le password restano solo sul tuo computer.

## Uso
    python3 pulizia.py                     # anteprima: mostra cosa farebbe
    python3 pulizia.py --esegui            # agisce davvero
    python3 pulizia.py --mittenti          # elenca i mittenti (crea mittenti.txt)
    python3 pulizia.py --mittenti --minimo 5

Su Windows usa `py` al posto di `python3`.

## Interfaccia web (anche dal telefono)
La pagina ha due schede:
- **Pulizia**: account da spuntare, operazioni (anteprima, esegui davvero,
  elenco mittenti) e l'elenco dei **mittenti bookmaker** modificabile
  (aggiungi, togli, incolla la riga di "Elenco mittenti").
- **Analisi**: analisi promo con eventuale invio della mail, **orari** dell'invio
  automatico (con Docker) e **parole chiave** delle promo buone e inutili.

Le modifiche fatte dalla pagina vengono scritte in `config.toml` cambiando
solo la lista interessata (password, commenti e resto restano intatti); la
versione precedente viene salvata in `config.toml.bak`. I domini di posta
personale (gmail.com, libero.it...) vengono rifiutati.

    python3 interfaccia.py          # su Windows: doppio clic su avvia_interfaccia.bat

Nel terminale compaiono l'indirizzo e il codice di accesso. Dal PC apri
`http://localhost:8765`; dal telefono, collegato allo **stesso Wi-Fi**, apri
l'indirizzo `http://192.168.x.x:8765` mostrato. Scegli gli account con le
caselle, l'operazione (anteprima, esegui, elenco mittenti) e leggi i risultati
nella pagina. La finestra del terminale deve restare aperta mentre la usi.

- Al primo avvio Windows chiede se consentire l'accesso alla rete: scegli
  **Reti private**.
- Il codice di accesso è casuale a ogni avvio; per averne uno fisso aggiungi in
  `config.toml` la sezione `[interfaccia]` con `codice_accesso = "..."`.
- `--solo-pc` rende la pagina raggiungibile solo dal PC.
- Le password restano sul PC: il telefono vede solo la pagina.

## Con Docker (PC sempre acceso) — consigliato
Un container tiene sempre accesa l'interfaccia web e lancia da solo l'analisi
promo agli orari di `[analisi] orari` (default `["08:00"]`). La pulizia non
parte mai da sola.

    git clone https://github.com/Civo85/pulizia-bookmakers
    cd pulizia-bookmakers
    mkdir dati
    cp /percorso/del/tuo/config.toml dati/
    docker compose up -d --build

- Interfaccia: `http://IP-DEL-PC-DOCKER:8765` (codice: imposta
  `[interfaccia] codice_accesso` nel config, altrimenti è casuale e lo trovi nel log).
- Log: `docker compose logs -f`
- Aggiornare: `git pull && docker compose up -d --build`
- Modifiche a `dati/config.toml` valgono subito, senza riavviare.
- Se il container era spento all'orario dell'analisi, la recupera appena
  riparte (entro 12 ore), senza mai mandare la mail due volte (`dati/stato.json`).
- In questo caso i file `.bat` di Windows non servono.

## Analisi promo automatica (ogni mattina)
In `config.toml` aggiungi la sezione `[analisi]` (vedi `config.example.toml`)
con l'account da analizzare. Poi prova:

    python3 analisi.py --prova     # mostra il riepilogo, non invia nulla
    python3 analisi.py             # analizza e invia la mail di riepilogo

La mail parte dallo stesso account (stessa password per le app) e arriva
all'account stesso, o a `destinatario` se indicato. Contiene prima le promo
in scadenza entro `giorni_scadenza` giorni, poi le altre promo buone, ognuna
con il link per aprirla in Gmail. Le promo già scadute e quelle inutili
(classifiche, sondaggi...) non compaiono.

L'analisi ragiona per settimana (lunedì–domenica):
- promo ricevute da lunedì: sempre proposte; se non indicano una scadenza
  valgono fino a domenica ("fine settimana");
- promo delle settimane precedenti: proposte solo se hanno una scadenza
  scritta non ancora passata (promo a cavallo di settimana), cercate fino a
  `giorni_recenti` giorni fa (default 30).

**Perché una promo non compare?** Nella scheda Analisi (o con
`python3 analisi.py --perche domusbet`) scrivi il nome del bookmaker o una
parola dell'oggetto: per ogni mail trovata viene spiegato se il mittente è in
lista, quale parola l'ha classificata, quale frase ha dato la scadenza e
quindi se è proposta o esclusa.

**Pianificazione su Windows**: doppio clic su `pianifica_analisi.bat`. Crea
l'attività "Analisi promo bookmaker" che ogni giorno alle 8:00 lancia
`analisi_giornaliera.bat` (se il PC è spento, parte all'accensione). L'esito
di ogni esecuzione è in `analisi.log`.

Se il `.bat` non funziona, creala a mano: Utilità di pianificazione → Crea
attività di base → Giornaliera, 8:00 → Avvio programma
`analisi_giornaliera.bat` (con "Inizia in" = questa cartella); poi nelle
proprietà, scheda Impostazioni, spunta "Esegui l'attività appena possibile
dopo l'avvio pianificato non eseguito".

Come riconosce le scadenze: date e frasi nel testo della mail ("fino al
15/12", "scade il 10 dicembre", "solo oggi", "entro domenica", "ultime 48
ore"); se ce ne sono più d'una vale la più vicina. È un riconoscimento
automatico: controlla sempre le condizioni nella mail originale.

## Esecuzione automatica mensile della pulizia
- **Windows**: Utilità di pianificazione → Crea attività di base → Mensile →
  Programma `py`, argomenti `pulizia.py --esegui -q`, "Inizia in" = questa cartella.
- **Mac/Linux** (`crontab -e`):

      0 10 1 * * cd /percorso/pulizia-bookmakers && python3 pulizia.py --esegui -q >> pulizia.log 2>&1

## Test
    python3 -m unittest discover tests

I test usano un server Gmail simulato, nessuna connessione reale.
