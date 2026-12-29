import threading
import datetime
import serial
import signal
import sys
import tkinter as tk
from tkinter import font, ttk
from pymodbus.client import ModbusTcpClient
from pymodbus.server import StartTcpServer
from pymodbus.datastore import ModbusSlaveContext, ModbusServerContext, ModbusSequentialDataBlock
from pymodbus.device import ModbusDeviceIdentification
from collections import deque
from queue import Queue, Empty
import time
import socket
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure
import matplotlib.animation as animation
import re
import openpyxl
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Border, Side, Alignment

# -------------------------------
# Windows 통신 안정화 설정
#  1) 콘솔 '빠른 편집 모드'(QuickEdit) 끄기: 콘솔 창을 클릭하면 print()가 멈추면서
#     Modbus 감시/TCP 응답 스레드까지 정지 → 통신 끊김의 주원인
#  2) 프로세스 우선순위 높임: GX Works2 등 다른 프로그램 실행 시 CPU 경합으로 응답 지연 방지
#  3) 타이머 해상도 1ms: sleep/타임아웃 지연 감소
# -------------------------------
def configure_windows_for_stable_comm():
    if sys.platform != "win32":
        return
    import ctypes
    kernel32 = ctypes.windll.kernel32
    try:
        STD_INPUT_HANDLE = -10
        ENABLE_QUICK_EDIT_MODE = 0x0040
        ENABLE_EXTENDED_FLAGS = 0x0080
        kernel32.GetStdHandle.restype = ctypes.c_void_p
        kernel32.GetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        kernel32.SetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        h = kernel32.GetStdHandle(STD_INPUT_HANDLE)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(h, ctypes.byref(mode)):
            kernel32.SetConsoleMode(h, (mode.value & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS)
            print("[INIT] 콘솔 빠른 편집 모드 해제")
    except Exception as e:
        print(f"[INIT] QuickEdit 해제 실패: {e}")
    try:
        HIGH_PRIORITY_CLASS = 0x00000080
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p   # 64비트 핸들
        kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        if kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), HIGH_PRIORITY_CLASS):
            print("[INIT] 프로세스 우선순위: 높음")
        else:
            print(f"[INIT] 우선순위 설정 실패: WinError {kernel32.GetLastError()}")
    except Exception as e:
        print(f"[INIT] 우선순위 설정 실패: {e}")
    try:
        ctypes.windll.winmm.timeBeginPeriod(1)
    except Exception:
        pass


# 상한/하한치 설정 (초기값)
UPPER_LIMIT = 240  # 상한치 (kg)
LOWER_LIMIT = 120  # 하한치 (kg)

# -------------------------------
# 상한/하한값 설정 팝업 함수
# -------------------------------
def open_limit_window(root):
    global UPPER_LIMIT, LOWER_LIMIT
    
    win = tk.Toplevel(root)
    win.title("상한/하한값 설정")
    win.geometry("300x200")

    tk.Label(win, text="상한치 (kg):", font=("Helvetica", 12)).pack(pady=5)
    upper_entry = tk.Entry(win, font=("Helvetica", 12))
    upper_entry.insert(0, str(UPPER_LIMIT))
    upper_entry.pack(pady=5)

    tk.Label(win, text="하한치 (kg):", font=("Helvetica", 12)).pack(pady=5)
    lower_entry = tk.Entry(win, font=("Helvetica", 12))
    lower_entry.insert(0, str(LOWER_LIMIT))
    lower_entry.pack(pady=5)

    def save_limits():
        global UPPER_LIMIT, LOWER_LIMIT
        try:
            UPPER_LIMIT = int(upper_entry.get())
            LOWER_LIMIT = int(lower_entry.get())
            tk.messagebox.showinfo("완료", f"상한: {UPPER_LIMIT} / 하한: {LOWER_LIMIT} 로 설정되었습니다.")
            win.destroy()
        except ValueError:
            tk.messagebox.showerror("에러", "숫자를 입력하세요.")

    tk.Button(win, text="저장", command=save_limits, font=("Helvetica", 12)).pack(pady=10)




# Modbus TCP 서버 정보
MODBUS_SERVER_IP = "192.168.1.108"
MODBUS_SERVER_PORT = 502
MODBUS_REGISTER = 0x4001  # 주소

# 시리얼 포트 정보
SERIAL_PORT_COM6 = "COM3"
BAUDRATE = 38400

# 레이저 TCP 서버 설정
TCP_IP = "0.0.0.0"  # 모든 인터페이스에서 접속 허용
TCP_PORT = 1000

# 송신할 데이터
SEND_DATA = bytes.fromhex("02 30 31 52 43 57 54 03")

# 프로그램 종료 플래그
running = True
previous_bit = 0

# 스레드 간 통신을 위한 큐
data_queue = Queue()
gui_queue = Queue()
graph_queue = Queue()

# 마지막 수신 데이터 저장 변수
last_received_data = None
last_received_lock = threading.Lock()

num_data = 1

# 그래프 데이터 저장
max_data_points = 50  # 그래프에 표시할 최대 데이터 포인트 수
sequence_numbers = deque(maxlen=max_data_points)  # X축: 순번
kg_values = deque(maxlen=max_data_points)         # Y축: kg 값


# 전역 데이터 저장소 (Modbus 레지스터)
store = ModbusSlaveContext(
    di=None, co=None,
    hr=ModbusSequentialDataBlock(0, [0]*10),
    ir=None
)
context = ModbusServerContext(slaves=store, single=True)

def initialize_modbus_registers():
    """서버 시작 시 초기값 설정"""
    store.setValues(3, 0, [7])  # 0번지
    #store.setValues(3, 1, [8])  # 1번지

def monitor_modbus_trigger():
    """1번지 값이 0 → 1 변할 때 시리얼 통신 트리거"""
    global previous_bit
    previous_bit = 0
    while running:
        try:
            current_value = store.getValues(3, 1, count=1)[0]
            if previous_bit == 0 and current_value == 1:
                print("[Modbus Trigger] 1번지 변경 감지. 시리얼 통신 시작.")
                store.setValues(3, 1, [0])  # 다시 0으로 (먼저 내려서 다음 트리거 누락 방지)
                current_value = 0
                serial_request_queue.put(True)  # 전용 시리얼 스레드가 순차 처리
            previous_bit = current_value
            time.sleep(0.1)
        except Exception as e:
            print(f"[Modbus Monitor Error] {e}")
            time.sleep(1)

def start_modbus_server():
    initialize_modbus_registers()
    id = ModbusDeviceIdentification()
    id.VendorName = 'Custom'
    id.ProductCode = 'WORM'
    id.VendorUrl = 'http://example.com'
    id.ProductName = 'Wormshaft Monitor'
    id.ModelName = 'ModbusServer'
    id.MajorMinorRevision = '1.0'

    threading.Thread(target=monitor_modbus_trigger, daemon=True).start()
    print("[Modbus] 서버 시작 중 (포트 5020)...")
    StartTcpServer(context, identity=id, address=("0.0.0.0", 5020))



def initialize_excel_file(filename):
    """새 Excel 파일 초기화"""
    wb = Workbook()
    ws = wb.active
    ws.title = "Pressure Data"
    
    # 헤더 설정
    headers = ["순번", "날짜", "시간", "측정값(kg)", "상태"]
    ws.append(headers)
    
    # 헤더 스타일 설정
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="4F81BD", end_color="4F81BD", fill_type="solid")
    thin_border = Border(left=Side(style='thin'), 
                        right=Side(style='thin'), 
                        top=Side(style='thin'), 
                        bottom=Side(style='thin'))
    
    for cell in ws[1]:
        cell.font = header_font
        cell.fill = header_fill
        cell.border = thin_border
        cell.alignment = Alignment(horizontal='center')
    
    # 열 너비 설정
    ws.column_dimensions['A'].width = 8
    ws.column_dimensions['B'].width = 12
    ws.column_dimensions['C'].width = 12
    ws.column_dimensions['D'].width = 15
    ws.column_dimensions['E'].width = 10
    
    wb.save(filename)

def save_data_to_excel():
    global num_data
    filename = datetime.datetime.now().strftime("%Y-%m-%d") + ".xlsx"
    filename = 'data\\' + filename
    
    # 파일이 없으면 초기화
    try:
        wb = openpyxl.load_workbook(filename)
    except FileNotFoundError:
        initialize_excel_file(filename)
        wb = openpyxl.load_workbook(filename)
    
    ws = wb.active
    num_data = ws.max_row  # 기존 데이터 다음 행부터 시작
    
    while running:
        try:
            save_data = data_queue.get(timeout=0.1)
            parts = save_data.strip().split("   ")
            if len(parts) >= 3:
                date_time = parts[0].split()
                date = date_time[0] if len(date_time) > 0 else ""
                time = date_time[1] if len(date_time) > 1 else ""
                value = parts[1] if len(parts) > 1 else ""
                status = parts[2] if len(parts) > 2 else ""
                
                # 상태에 따라 셀 색상 설정
                status_fill = PatternFill(start_color="FF0000", end_color="FF0000", fill_type="solid") if status == "NG" else \
                             PatternFill(start_color="00FF00", end_color="00FF00", fill_type="solid")
                
                # 데이터 행 추가
                row = [
                    str(num_data).zfill(3),
                    date,
                    time,
                    float(value) if value.replace('.', '', 1).isdigit() else value,
                    status
                ]
                ws.append(row)
                
                # 상태 셀 스타일 적용
                status_cell = ws.cell(row=ws.max_row, column=5)
                status_cell.fill = status_fill
                status_cell.font = Font(bold=True)
                status_cell.alignment = Alignment(horizontal='center')
                
                # 테두리 적용
                for col in range(1, 6):
                    ws.cell(row=ws.max_row, column=col).border = Border(
                        left=Side(style='thin'), right=Side(style='thin'),
                        top=Side(style='thin'), bottom=Side(style='thin')
                    )
                
                wb.save(filename)
                num_data += 1
                
        except Empty:
            continue
        except Exception as e:
            print(f"Excel save error: {e}")
            try:
                wb.save(filename)
            except:
                pass
            
            
def signal_handler(sig, frame):
    global running
    print("\nCtrl+C detected. 프로그램을 종료합니다.")
    running = False
    sys.exit(0)

def get_last_sequence_number(filename):
    try:
        with open(filename, "r") as file:
            lines = file.readlines()
            if lines:
                last_line = lines[-1]
                last_num = int(last_line.split(":")[0].strip())
                return last_num + 1
    except (FileNotFoundError, ValueError, IndexError):
        pass
    return 1

def read_modbus():
    global previous_bit
    client = ModbusTcpClient(MODBUS_SERVER_IP, port=MODBUS_SERVER_PORT)
    client.connect()
    print("2")
    
    try:
        while running:
            response = client.read_discrete_inputs(MODBUS_REGISTER, count=1, slave=8)
            
            if response and response.bits:
                current_bit = response.bits[0]
                
                if previous_bit == 0 and current_bit == 1:
                    threading.Thread(target=send_and_receive_serial).start()
                previous_bit = current_bit
            
            time.sleep(0.1)  # 100ms 간격으로 폴링
            
    finally:
        client.close()

def extract_kg_value(data_str):
    """문자열에서 kg 값을 추출하는 함수"""
    # 예상 형식: "XXX/YYY" (XXX는 번호, YYY는 kg 값)
    try:
        kg_value = float(data_str)
        kg_value = max(0, min(300, kg_value))
        # OK/NG 판정
        print(kg_value)
        status = "OK" if LOWER_LIMIT <= kg_value <= UPPER_LIMIT else "NG"
        return kg_value, status


        #parts = data_str.split('/')
        #if len(parts) == 2:
        #    kg_value = float(parts[1])
        #    # 0~300kg 범위로 제한
        #    kg_value = max(0, min(300, kg_value))
        #    # OK/NG 판정
        #    print(kg_value)
        #    status = "OK" if LOWER_LIMIT <= kg_value <= UPPER_LIMIT else "NG"
        #    return kg_value, status
    except (ValueError, IndexError):
        pass
    return 0.0, "NG"  # 오류 시 NG 처리

# -------------------------------
# 시리얼 포트 상시 오픈 관리
#  기존: 측정할 때마다 COM3 열기/닫기 → GX Works2 등이 COM 포트를 검색/점유하는 순간
#        열기 실패(Access denied) 발생. 이제 한 번 열어 계속 점유하고, 오류 시에만 재연결.
# -------------------------------
serial_request_queue = Queue()
_ser = None
_ser_lock = threading.Lock()

def _get_serial():
    global _ser
    if _ser is None or not _ser.is_open:
        _ser = serial.Serial(SERIAL_PORT_COM6, BAUDRATE, timeout=1, write_timeout=1)
        print(f"[Serial] {SERIAL_PORT_COM6} 연결됨")
    return _ser

def _close_serial():
    global _ser
    try:
        if _ser is not None:
            _ser.close()
    except Exception:
        pass
    _ser = None

def _serial_transaction():
    """명령 송신 후 응답 수신 (실패 시 포트 재오픈 후 1회 재시도)"""
    for attempt in range(2):
        with _ser_lock:
            try:
                ser = _get_serial()
                ser.reset_input_buffer()
                ser.write(SEND_DATA)
                # 원본(exe)과 동일하게 timeout(1초) 동안 전부 수신.
                # 응답 앞에 송신 명령 에코(02 ... 03)가 먼저 오므로 read_until(ETX)를 쓰면
                # 에코에서 끊겨 측정값(24~29번째 글자)을 못 받음 → NG
                data = ser.read(100)
                if data:
                    return data
                print("[Serial] 응답 없음")
            except Exception as e:
                print(f"[Serial] 통신 오류({attempt + 1}회): {e}")
                _close_serial()
        time.sleep(0.3)
    return b''

def serial_worker():
    """트리거 요청을 순차 처리 (동시 접근 방지)"""
    while running:
        try:
            serial_request_queue.get(timeout=0.5)
        except Empty:
            continue
        send_and_receive_serial()

def send_and_receive_serial():
    global last_received_data
    global num_data

    try:
        received_data = _serial_transaction().hex()
        
        try:
            ascii_data = bytes.fromhex(received_data).decode('ascii')
        except Exception:
            ascii_data = "[Invalid Data]"
        
        now = datetime.datetime.now()
        formatted_time = now.strftime("%Y-%m-%d %H:%M:%S")
        
        save_data = f"{formatted_time}   {ascii_data[24:29]}\n"
        
        # kg 값과 상태 추출
        with last_received_lock:
            # last_received_data = str(num_data).zfill(3) + "/" + ascii_data[24:27]
            last_received_data = ascii_data[24:27]
            kg_value, status = extract_kg_value(last_received_data)
        
        # 화면 출력용 데이터 (OK/NG 추가)
        display_data = f"{formatted_time}   {ascii_data[24:29]}   {status}\n"
        # 파일 저장용 데이터 (OK/NG 추가)
        save_data = f"{formatted_time}   {ascii_data[24:29]}   {status}\n"
        
        gui_queue.put(display_data)
        data_queue.put(save_data)
        
        '''
        # 마지막 수신 데이터 업데이트
        with last_received_lock:
            last_received_data = str(num_data).zfill(3) + "/" + ascii_data[24:27]
            kg_value, status = extract_kg_value(last_received_data)
        
        data_queue.put(save_data)
        gui_queue.put(save_data)
        '''
        
        # 그래프 업데이트를 위해 kg 값과 순번 전송
        # kg_value, status = extract_kg_value(last_received_data)
        graph_queue.put((num_data, kg_value))
        
    except Exception as e:
        print(f"Serial communication error: {e}")

def save_data_to_file():
    global num_data
    filename = datetime.datetime.now().strftime("%Y-%m-%d") + ".txt"
    filename = 'data\\' + filename
    num_data = get_last_sequence_number(filename)
    
    while running:
        try:
            save_data = data_queue.get(timeout=0.1)
            with open(filename, "a") as file:
                file.write(f"{str(num_data).zfill(3)} :  {save_data}")
            num_data += 1
        except Empty:
            continue
        except Exception as e:
            print(f"File save error: {e}")

REQUEST_STR = "TCP:Give me string"

def build_laser_response():
    """레이저에 보낼 값. 측정값이 없거나 숫자가 아니거나 범위를 벗어나면 "190".
    (기존 코드는 측정값이 없을 때/비정상일 때 int() 예외로 연결을 끊어버렸음)"""
    with last_received_lock:
        value = last_received_data
    try:
        v = int(float(value.strip()))
        if LOWER_LIMIT <= v <= UPPER_LIMIT:
            return value.strip()
    except (AttributeError, ValueError):
        pass
    return "190"

def handle_client(conn, addr):
    print(f"[NEW CONNECTION] {addr} connected.")
    try:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # 응답 즉시 전송
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        conn.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 10000, 3000))     # 죽은 연결 감지
    except Exception:
        pass

    buffer = ""
    try:
        while running:
            chunk = conn.recv(1024)
            if not chunk:
                break  # 클라이언트가 연결을 닫은 경우
            buffer += chunk.decode('utf-8', errors='ignore')

            # 요청이 쪼개지거나 여러 개가 붙어서 도착해도 요청 개수만큼 응답
            count = buffer.count(REQUEST_STR)
            if count:
                buffer = buffer[buffer.rfind(REQUEST_STR) + len(REQUEST_STR):]
                for _ in range(count):
                    response = build_laser_response()
                    conn.sendall(response.encode('utf-8'))
                    print(f"[{addr}] Sent: {response}")
            elif buffer.strip() and not REQUEST_STR.startswith(buffer.strip()):
                print(f"[{addr}] Received(unknown): {buffer.strip()}")
                conn.sendall(b"Invalid request")
                buffer = ""
    except ConnectionResetError:
        print(f"[{addr}] Connection reset by peer")
    except Exception as e:
        print(f"[{addr}] Error: {e}")
    finally:
        conn.close()
        print(f"[{addr}] Connection closed")
        
def tcp_server():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((TCP_IP, TCP_PORT))
        s.listen()
        print(f"[SERVER] TCP server started on port {TCP_PORT}")
        
        try:
            while running:
                try:
                    conn, addr = s.accept()
                    thread = threading.Thread(target=handle_client, args=(conn, addr))
                    thread.start()
                    print(f"[ACTIVE CONNECTIONS] {threading.active_count() - 1}")
                except socket.timeout:
                    if not running:
                        break
                    continue
        except KeyboardInterrupt:
            print("\n[SERVER] Shutting down server...")
        finally:
            s.close()

def update_gui(text_widget):
    def check_queue():
        try:
            while True:
                save_data = gui_queue.get_nowait()
                # NG인 경우 빨간색, OK인 경우 녹색으로 표시
                if "NG" in save_data:
                    text_widget.insert(tk.END, save_data, 'red')
                else:
                    text_widget.insert(tk.END, save_data, 'green')
                #text_widget.insert(tk.END, save_data)
                text_widget.yview_moveto(1.0)
        except Empty:
            pass
        if running:
            text_widget.after(100, check_queue)
    
    check_queue()

def update_graph(fig, ax, line):
    """그래프를 업데이트하는 함수 (X축: 순번, Y축: 0~300kg)"""
    def animate(i):
        try:
            while True:
                seq_num, kg_value = graph_queue.get_nowait()
                sequence_numbers.append(seq_num)
                kg_values.append(kg_value)
        except Empty:
            pass
        
        if sequence_numbers and kg_values:
            line.set_data(sequence_numbers, kg_values)
            
            # X축 범위 설정 (최근 100개 데이터 표시)
            if len(sequence_numbers) > 1:
                ax.set_xlim(max(1, sequence_numbers[0]), sequence_numbers[-1] + 1)
            
            # Y축 범위 고정 (0~300kg)
            ax.set_ylim(0, 300)
            
            ax.set_xlabel('Sequence Number')
            ax.set_ylabel('kg (0~300)')
            ax.set_title('Real-time kg Measurement by Sequence')
            ax.grid(True)
            
        return line,
    
    return animate

# -------------------------------
# start_gui 함수 수정
# -------------------------------
def start_gui():
    import matplotlib.pyplot as plt
    from tkinter import messagebox  # 추가
    
    plt.rcParams['font.family'] = 'Malgun Gothic'
    plt.rcParams['axes.unicode_minus'] = False
    
    root = tk.Tk()
    root.title("웜샤프트 압입력 모니터링 시스템")
    root.geometry("1200x800")
    root.state('zoomed')

    # 메뉴바 생성
    menubar = tk.Menu(root)
    root.config(menu=menubar)
    setting_menu = tk.Menu(menubar, tearoff=0)
    menubar.add_cascade(label="설정", menu=setting_menu)
    setting_menu.add_command(label="상한/하한값 설정", command=lambda: open_limit_window(root))

    # 메인 프레임 생성
    main_frame = ttk.Frame(root)
    main_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

    # 텍스트 위젯 프레임
    text_frame = ttk.Frame(main_frame)
    text_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    # 그래프 프레임
    graph_frame = ttk.Frame(main_frame)
    graph_frame.pack(side=tk.RIGHT, fill=tk.BOTH, expand=False, padx= 8, pady=12)

    # 텍스트 위젯
    text_widget = tk.Text(text_frame, wrap=tk.WORD, height=20, width=40)
    custom_font = font.Font(family="Helvetica", size=20)
    text_widget.configure(font=custom_font)
    text_widget.pack(fill=tk.BOTH, expand=True, pady=10)

    # 그래프 생성
    fig = Figure(figsize=(6, 4), dpi=100)  
    ax = fig.add_subplot(111)
    ax.axhline(y=UPPER_LIMIT, color='blue', linestyle='--', label='Upper Limit')
    ax.axhline(y=LOWER_LIMIT, color='blue', linestyle='--', label='Lower Limit')
    line, = ax.plot([], [], 'g-', marker='o', markersize=4)
    ax.grid(True)
    ax.set_ylabel('kg (0~300)')
    ax.set_title('웜샤프트 압입력 추이', fontsize=14)
    ax.set_ylim(0, 300)
    ax.set_xticklabels([])

    canvas = FigureCanvasTkAgg(fig, master=graph_frame)
    canvas.draw()
    canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

    # 백그라운드 스레드 실행
    threading.Thread(target=start_modbus_server, daemon=True).start()
    threading.Thread(target=serial_worker, daemon=True).start()
    save_thread = threading.Thread(target=save_data_to_excel, daemon=True)
    tcp_thread = threading.Thread(target=tcp_server, daemon=True)
    save_thread.start()
    tcp_thread.start()
    
    update_gui(text_widget)

    ani = animation.FuncAnimation(
        fig, update_graph(fig, ax, line),
        interval=200, blit=True,
        save_count=max_data_points,
        cache_frame_data=True
    )
    
    def on_closing():
        global running
        running = False
        root.destroy()
        sys.exit(0)
    
    root.protocol("WM_DELETE_WINDOW", on_closing)
    root.mainloop()

    save_thread.join(timeout=1)
    tcp_thread.join(timeout=1)
    print("프로그램을 정상적으로 종료합니다.")

if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal_handler)
    configure_windows_for_stable_comm()
    start_gui()