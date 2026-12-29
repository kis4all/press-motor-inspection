@echo off
rem 1) press.bat (Modbus server, port 5020)  2) run_viewer.bat once the server is up
rem Press window in front, viewer behind. Details: start_all.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0start_all.ps1" %*
