@echo off
rem Lanciato ogni mattina dall'attivita' pianificata: analizza le promo e invia il riepilogo.
rem Se config.toml non e' in questa cartella, aggiungi -c "C:\percorso\config.toml" dopo analisi.py
cd /d "%~dp0"
py analisi.py >> analisi.log 2>&1
