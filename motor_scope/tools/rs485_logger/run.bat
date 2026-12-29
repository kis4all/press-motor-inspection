@echo off
rem GiJCY-0618 RS485 데이터 수집 실행
rem 사용법: run.bat COM3      (포트를 생략하면 COM3)
rem         run.bat sim       (장비 없이 시험)
chcp 65001 >nul
cd /d "%~dp0"
set PORT=%1
if "%PORT%"=="" set PORT=COM3
if /i "%PORT%"=="sim" (
    ".venv\Scripts\python.exe" -u motor_logger.py --simulate
) else (
    ".venv\Scripts\python.exe" -u motor_logger.py --port %PORT%
)
pause
