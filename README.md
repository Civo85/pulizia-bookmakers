# Pulizia mail bookmaker (multi-account Gmail)

Script Python che si collega a più account Gmail e gestisce le mail dei bookmaker.

- **Pulizia** (default): sposta nel Cestino le mail dei bookmaker più vecchie di
  2 mesi, senza allegati e che non sono di iscrizione/conferma account.
- **Filtro promo** (account con `filtro_promo = true`): le promo interessanti
  (bonus ricarica, freebet, cashback...) ricevono l'etichetta "Promo bonus",
  quelle inutili (sondaggi, classifiche, "scopri i nostri giochi"...) vanno
  subito nel Cestino.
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

## Esecuzione automatica mensile
- **Windows**: Utilità di pianificazione → Crea attività di base → Mensile →
  Programma `py`, argomenti `pulizia.py --esegui -q`, "Inizia in" = questa cartella.
- **Mac/Linux** (`crontab -e`):

      0 10 1 * * cd /percorso/pulizia-bookmakers && python3 pulizia.py --esegui -q >> pulizia.log 2>&1

## Test
    python3 -m unittest discover tests

I test usano un server Gmail simulato, nessuna connessione reale.
