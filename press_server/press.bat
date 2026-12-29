@echo off
rem Press server (Modbus port 5020, laser TCP port 1000, serial COM3)
cd /d "%~dp0"
if not exist data mkdir data
start "" ".venv\Scripts\pythonw.exe" "press_laser_server_v2.py"
exit
