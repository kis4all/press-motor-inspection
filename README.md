# 프레스 + 모터검사 통합 프로그램

웜샤프트 압입력 모니터링 서버와 모터 전류 파형 검사 뷰어를 한 번에 실행합니다.

## 실행 흐름

```
start_all.bat → start_all.ps1
  1) press_server\press.bat        → press_laser_server_v2.py (Modbus TCP 서버)
  2) 포트 5020이 열릴 때까지 대기 (최대 60초)
  3) motor_scope\run_viewer.bat    → viewer.py (모터 전류 뷰어, OK/NG 판정)
  4) 프레스 창을 앞으로, 뷰어 창을 뒤로 배치
```

이미 실행 중인 프로그램은 다시 실행하지 않고 창 배치만 바꿉니다.

## 폴더 구성

| 경로 | 내용 |
|---|---|
| `press_server\` | 압입력 측정, 엑셀 저장, 레이저 TCP 응답, Modbus 서버 |
| `motor_scope\` | 오실로스코프 파형 수집과 판정. 판정 기준은 `judge_config.json`, 설명은 `README_판정.txt` |
| `motor_scope\settings\` | 오실로스코프 원래 설정 백업 |
| `motor_scope\analysis\` | 저장된 측정 데이터 분석 스크립트 |
| `motor_scope\tools\rs485_logger\` | 모터 검사기 RS485 수집 프로그램 |
| `motor_scope\tools\docbuild\` | 매뉴얼 md → docx/pdf 변환 |

## 설치

Windows와 Python 3.13이 필요합니다. 두 프로그램은 패키지 버전이 달라 가상환경을 따로 씁니다.
저장소 폴더에서 PowerShell로 실행합니다.

```powershell
py -3.13 -m venv press_server\.venv
press_server\.venv\Scripts\python.exe -m pip install -r press_server\requirements.txt

py -3.13 -m venv motor_scope\.venv
motor_scope\.venv\Scripts\python.exe -m pip install -r motor_scope\requirements.txt
```

설치 후 `start_all.bat`을 실행합니다. 바탕화면 바로가기는 이 파일을 대상으로 만들고, 아이콘은 `ddmvs-scope-sine.ico`를 지정합니다.

## 장비 연결 설정

| 항목 | 현재 값 | 바꾸는 곳 |
|---|---|---|
| 압입력 측정기 시리얼 포트 | COM3, 38400 bps | `press_laser_server_v2.py`의 `SERIAL_PORT_COM6`, `BAUDRATE` |
| Modbus TCP 서버 | 포트 5020 | `press_laser_server_v2.py`, `start_all.ps1`, `viewer.py` |
| 레이저 TCP 서버 | 포트 1000 | `press_laser_server_v2.py`의 `TCP_PORT` |
| 오실로스코프 | 192.168.1.51, 채널 C4 | `run_viewer.bat`에 `--ip`, `--ch` 옵션 |

다른 장비가 접속하려면 Windows 방화벽에서 포트 5020과 1000의 인바운드 연결이 허용되어야 합니다.

## 측정 데이터

`press_server\data\`, `motor_scope\data\`, `motor_scope\captures\`에 저장됩니다. Git에는 올라가지 않으므로 따로 백업하세요.
