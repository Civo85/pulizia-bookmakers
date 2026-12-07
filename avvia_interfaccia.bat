@echo off
rem Avvia l'interfaccia web di pulizia-bookmakers.
rem Se config.toml non e' in questa cartella, aggiungi alla riga sotto:
rem   -c "C:\percorso\config.toml"
cd /d "%~dp0"
py interfaccia.py
pause
