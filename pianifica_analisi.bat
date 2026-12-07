@echo off
rem Crea (o aggiorna) l'attivita' pianificata che ogni mattina alle 8:00 lancia analisi_giornaliera.bat.
rem Se il PC e' spento alle 8, parte appena lo accendi. Per cambiare orario modifica 08:00 qui sotto.
set "CARTELLA=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
 "$a = New-ScheduledTaskAction -Execute '%CARTELLA%analisi_giornaliera.bat' -WorkingDirectory '%CARTELLA%';" ^
 "$t = New-ScheduledTaskTrigger -Daily -At 08:00;" ^
 "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries;" ^
 "Register-ScheduledTask -TaskName 'Analisi promo bookmaker' -Action $a -Trigger $t -Settings $s -Force | Out-Null"
if errorlevel 1 (
  echo.
  echo ERRORE: attivita' non creata. Vedi il README per crearla a mano.
) else (
  echo.
  echo Fatto: l'analisi partira' ogni mattina alle 8:00.
  echo Per toglierla: Utilita' di pianificazione, attivita' "Analisi promo bookmaker", Elimina.
)
pause
