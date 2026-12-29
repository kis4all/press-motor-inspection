# 프레스 + 모터검사 통합 프로그램

웜샤프트 압입력 모니터링과 모터 전류 파형 검사를 한 프로그램, 한 화면에서 실행합니다.

## 실행

`run.bat`을 실행합니다. 화면은 위아래로 스크롤합니다.

- 위: 웜샤프트 압입력 목록과 추이 그래프
- 아래: 모터 전류 파형, FFT, 판정, 설정

마우스 휠은 화면을 스크롤합니다. 그래프 확대/축소는 `Ctrl` + 휠입니다.

| 옵션 | 내용 |
|---|---|
| `run.bat --auto` | `▶ 시작`을 누르지 않아도 모터 자동 검사를 바로 시작 (자동 모드 체크는 기본값) |
| `run.bat --data-dir 폴더` | 시험용: 측정 데이터를 다른 폴더에 저장 (공유 폴더로 옮기지 않음) |
| `run.bat --archive-dir 폴더` | 파형을 옮길 공유 폴더 변경 |

오류와 접속 기록은 `logs\app.log`에 남습니다.

## 설치

Windows와 Python 3.13이 필요합니다. 저장소 폴더에서 PowerShell로 실행합니다.

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 폴더 구성

| 경로 | 내용 |
|---|---|
| `app.py` | 통합 창 |
| `press_server\press_core.py` | 압입력 측정, 엑셀 저장, 레이저 TCP 응답, Modbus 서버 (화면 없음) |
| `press_server\press_panel.py` | 압입력 화면 |
| `press_server\test_press_core.py` | 장비 없이 하는 시험 |
| `motor_scope\viewer.py` | 모터 전류 파형 수집, 화면, 자동 검사 |
| `motor_scope\wave_archive.py` | 지난 날짜의 파형을 공유 폴더로 옮김. 시험은 `test_wave_archive.py` |
| `motor_scope\judge.py` | OK/NG 판정. 기준은 `judge_config.json`, 설명은 `README_판정.txt` |
| `motor_scope\settings\` | 오실로스코프 원래 설정 백업 |
| `motor_scope\analysis\` | 저장된 측정 데이터 분석 스크립트 |
| `motor_scope\tools\rs485_logger\` | 모터 검사기 RS485 수집 프로그램 |
| `motor_scope\tools\docbuild\` | 매뉴얼 md → docx/pdf 변환 |

### 통합 전 프로그램 (현장 확인이 끝나면 삭제 예정)

`start_all.bat`, `start_all.ps1`, `press_server\press.bat`, `press_server\press_laser_server_v2.py`,
`motor_scope\run_viewer.bat`과 두 폴더의 `requirements.txt`입니다. 폴더별 `.venv`를 따로 씁니다.
같은 포트를 쓰므로 통합 프로그램과 동시에 실행할 수 없습니다.

## 장비 연결 설정

| 항목 | 현재 값 | 바꾸는 곳 |
|---|---|---|
| 압입력 측정기 시리얼 포트 | COM3, 38400 bps | `press_core.py`의 `SERIAL_PORT`, `BAUDRATE` |
| Modbus TCP 서버 | 포트 5020 | `press_core.py`의 `MODBUS_PORT`, `viewer.py`의 `MB_PORT` |
| 레이저 TCP 서버 | 포트 1000 | `press_core.py`의 `LASER_PORT` |
| 오실로스코프 | 192.168.1.51, 채널 C4 | `run.bat`에 `--ip`, `--ch` 옵션 |

Modbus 번지 (0부터 셈):

| 번지 | 용도 |
|---|---|
| 1 | 1을 쓰면 압입력 측정 (프로그램이 0으로 되돌림) |
| 5 | 모터 전원: 1 = 투입, 2 = 차단 |
| 6 | 모터 판정 결과: 0 = 검사 중, 1 = OK, 2 = NG, 3 = 중단, 4 = 판정 없음 |

다른 장비가 접속하려면 Windows 방화벽에서 `pythonw.exe`의 인바운드 연결이 허용되어야 합니다.
장비가 연결된 네트워크가 "공용"으로 바뀌면 접속이 막힐 수 있습니다.

## 측정 데이터

`press_server\data\`(날짜별 엑셀), `motor_scope\data\`(날짜별 CSV와 파형), `motor_scope\captures\`에 저장됩니다.
Git에는 올라가지 않으므로 따로 백업하세요.

### 파형 자동 이동

날짜가 바뀌면 전날까지의 자동 검사 파형(`.npz`)을 `Z:\검단공장\27_오운식\data\square-motor\날짜\`로 옮깁니다.

- 복사본이 원본과 같은지 확인한 뒤에만 이 PC의 파형을 지웁니다. CSV와 `captures\`는 이 PC에 그대로 둡니다.
- 1분마다 폴더 접근을 확인하고, 안 되면 창 맨 아래에 빨간 오류 창을 띄웁니다. 복구되면 자동으로 사라지고 밀린 파형을 옮깁니다.
- 폴더에 접근할 수 없어도 압입력 측정과 파형 검사는 계속됩니다. 이 PC의 디스크가 가득 차면 파형만 저장되지 않고, CSV의 비고에 `파형 저장 실패`로 남습니다.
- 프로그램이 꺼져 있었으면 다음에 실행할 때 옮깁니다.
