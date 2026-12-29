# ============================================================================
# Wokwi 智能家居综合项目 —— "智能小屋"（Raspberry Pi Pico W / MicroPython）
# 三大必做子系统 + 跨系统联动 + 时间分片多任务 + MQTT 云端接入
#
# 硬件板型：board-pi-pico-w（必须是 Pico W，普通 Pico 没有 WiFi）
# 云端：broker.emqx.io:1883（公共 broker，Wokwi-GUEST 虚拟网络可直连）
#   上报 smarthome/csh/state  JSON 状态（温湿度/门锁/布防/客厅灯/光照/报警）
#   订阅 smarthome/csh/cmd    指令：open / lock / arm / disarm
# ============================================================================
from machine import Pin, I2C, ADC, PWM
import dht
import ssd1306
import time
import network
import socket
import struct
import random

# ============ 内联 MQTT 客户端（标准 umqtt.simple 源码，免装库） ============
class MQTTException(Exception):
    pass


class MQTTClient:
    def __init__(self, client_id, server, port=0, user=None, password=None,
                 keepalive=0, ssl=False, ssl_params={}):
        if port == 0:
            port = 8883 if ssl else 1883
        self.client_id = client_id
        self.sock = None
        self.server = server
        self.port = port
        self.ssl = ssl
        self.ssl_params = ssl_params
        self.pid = 0
        self.cb = None
        self.user = user
        self.pswd = password
        self.keepalive = keepalive
        self.lw_topic = None
        self.lw_msg = None
        self.lw_qos = 0
        self.lw_retain = False

    def _send_str(self, s):
        if isinstance(s, str):
            s = s.encode()
        self.sock.write(struct.pack("!H", len(s)))
        self.sock.write(s)

    def _recv_len(self):
        n = 0
        sh = 0
        while 1:
            b = self.sock.read(1)[0]
            n |= (b & 0x7F) << sh
            if not b & 0x80:
                return n
            sh += 7

    def set_callback(self, f):
        self.cb = f

    def set_last_will(self, topic, msg, retain=False, qos=0):
        assert 0 <= qos <= 2
        assert topic
        self.lw_topic = topic
        self.lw_msg = msg
        self.lw_qos = qos
        self.lw_retain = retain

    def connect(self, clean_session=True):
        self.sock = socket.socket()
        addr = socket.getaddrinfo(self.server, self.port)[0][-1]
        self.sock.connect(addr)
        if self.ssl:
            import ussl
            self.sock = ussl.wrap_socket(self.sock, **self.ssl_params)
        premsg = bytearray(b"\x10\0\0\0\0\0")
        msg = bytearray(b"\x04MQTT\x04\x02\0\0")
        sz = 10 + 2 + len(self.client_id)
        msg[6] = clean_session << 1
        if self.user is not None:
            sz += 2 + len(self.user) + 2 + len(self.pswd)
            msg[6] |= 0xC0
        if self.keepalive:
            assert self.keepalive < 65536
            msg[7] |= self.keepalive >> 8
            msg[8] |= self.keepalive & 0x00FF
        if self.lw_topic:
            sz += 2 + len(self.lw_topic) + 2 + len(self.lw_msg)
            msg[6] |= 0x4 | (self.lw_qos & 0x1) << 3 | (self.lw_qos & 0x2) << 3
            msg[6] |= self.lw_retain << 5
        i = 1
        while sz > 0x7F:
            premsg[i] = (sz & 0x7F) | 0x80
            sz >>= 7
            i += 1
        premsg[i] = sz
        self.sock.write(premsg, i + 2)
        self.sock.write(msg)
        self._send_str(self.client_id)
        if self.lw_topic:
            self._send_str(self.lw_topic)
            self._send_str(self.lw_msg)
        if self.user is not None:
            self._send_str(self.user)
            self._send_str(self.pswd)
        resp = self.sock.read(4)
        assert resp[0] == 0x20 and resp[1] == 0x02
        if resp[3] != 0:
            raise MQTTException(resp[3])
        return resp[2] & 1

    def disconnect(self):
        self.sock.write(b"\xe0\0")
        self.sock.close()

    def ping(self):
        self.sock.write(b"\xc0\0")

    def publish(self, topic, msg, retain=False, qos=0):
        if isinstance(topic, str):
            topic = topic.encode()
        if isinstance(msg, str):
            msg = msg.encode()
        pkt = bytearray(b"\x30\0\0\0")
        pkt[0] |= qos << 1 | retain
        sz = 2 + len(topic) + len(msg)
        if qos > 0:
            sz += 2
        assert sz < 2097152
        i = 1
        while sz > 0x7F:
            pkt[i] = (sz & 0x7F) | 0x80
            sz >>= 7
            i += 1
        pkt[i] = sz
        if qos == 0:
            # 一次 write 写出完整报文：仿真器多次分段写会把 payload 写坏
            self.sock.write(bytes(pkt[:i + 1]) + struct.pack("!H", len(topic)) + topic + msg)
        else:
            self.sock.write(pkt, i + 1)
            self._send_str(topic)
        if qos > 0:
            self.pid += 1
            pid = self.pid
            struct.pack_into("!H", pkt, 0, pid)
            self.sock.write(pkt, 2)
            self.sock.write(msg)
        if qos == 1:
            while 1:
                op = self.wait_msg()
                if op == 0x40:
                    sz = self.sock.read(1)
                    assert sz == b"\x02"
                    rcv_pid = self.sock.read(2)
                    rcv_pid = rcv_pid[0] << 8 | rcv_pid[1]
                    if pid == rcv_pid:
                        return
        elif qos == 2:
            assert 0

    def subscribe(self, topic, qos=0):
        assert self.cb is not None, "Subscribe callback is not set"
        pkt = bytearray(b"\x82\0\0\0")
        self.pid += 1
        struct.pack_into("!BH", pkt, 1, 2 + 2 + len(topic) + 1, self.pid)
        self.sock.write(pkt)
        self._send_str(topic)
        self.sock.write(qos.to_bytes(1, "little"))
        while 1:
            op = self.wait_msg()
            if op == 0x90:
                resp = self.sock.read(4)
                assert resp[1] == pkt[2] and resp[2] == pkt[3]
                if resp[3] == 0x80:
                    raise MQTTException(resp[3])
                return

    def wait_msg(self):
        res = self.sock.read(1)
        self.sock.setblocking(True)
        if res is None:
            return None
        if res == b"":
            raise OSError(-1)
        if res == b"\xd0":  # PINGRESP
            sz = self.sock.read(1)[0]
            assert sz == 0
            return None
        op = res[0]
        if op & 0xF0 != 0x30:
            return op
        sz = self._recv_len()
        topic_len = self.sock.read(2)
        topic_len = (topic_len[0] << 8) | topic_len[1]
        topic = self.sock.read(topic_len)
        sz -= topic_len + 2
        if op & 6:
            pid = self.sock.read(2)
            pid = pid[0] << 8 | pid[1]
            sz -= 2
        msg = self.sock.read(sz)
        self.cb(topic, msg)
        if op & 6 == 2:
            pkt = bytearray(b"\x40\x02\0\0")
            struct.pack_into("!H", pkt, 2, pid)
            self.sock.write(pkt)
        elif op & 6 == 4:
            assert 0
        return op

    def check_msg(self):
        self.sock.setblocking(False)
        return self.wait_msg()
# ============ 内联 MQTT 客户端结束 ============

# ======================= 1. 引脚分配（按实际接线） =======================
# OLED  SDA=GP4  SCL=GP5          DHT22  SDA=GP3
# 光敏  AO=GP26                  蜂鸣器 =GP2
# 舵机  PWM=GP15  V+=VBUS
# 红灯  A=GP11   绿灯 A=GP12       客厅灯 A=GP13
# 键盘  行 R1~R4=GP16/17/18/19    列 C1~C4=GP20/21/22/GP6
#       注：Pico 没有引出 GP23，C4 必须另找空闲脚，这里用 GP6
# 说明：不使用门磁按钮。入侵检测改为"布防状态下有人碰键盘"。
i2c = I2C(0, sda=Pin(4), scl=Pin(5), freq=400000)
oled = ssd1306.SSD1306_I2C(128, 64, i2c)
sensor = dht.DHT22(Pin(3))

servo = PWM(Pin(15))
servo.freq(50)
led_red = Pin(11, Pin.OUT)
led_green = Pin(12, Pin.OUT)
ROWS = [Pin(p, Pin.OUT) for p in (16, 17, 18, 19)]
COLS = [Pin(p, Pin.IN, Pin.PULL_UP) for p in (20, 21, 22, 6)]
KEYS = [['1', '2', '3', 'A'],
        ['4', '5', '6', 'B'],
        ['7', '8', '9', 'C'],
        ['*', '0', '#', 'D']]

ldr = ADC(Pin(26))
buzzer = PWM(Pin(2))
buzzer.freq(1000)
buzzer.duty_u16(0)
led_room = Pin(13, Pin.OUT)

# ============================ 2. 全局参数 ============================
PASSWORD = '1234'
TEMP_ALARM = 30
LIGHT_ON = 40000        # Wokwi 光敏：越暗读数越大，>40000 判为天黑
LIGHT_JUMP = 15000
ALARM_MS = 3000
RELOCK_MS = 5000
HOT_REPEAT_MS = 8000

# ---- 云端参数 ----
BROKER = 'broker.emqx.io'
BROKER_PORT = 1883
WIFI_SSID = 'Wokwi-GUEST'
WIFI_PASS = ''
PREFIX = 'smarthome/csh'
TOPIC_STATE = PREFIX + '/state'
TOPIC_CMD = PREFIX + '/cmd'
CLIENT_ID = 'smarthome-csh-%04d' % random.randint(0, 9999)
PUB_MS = 3000           # 上报周期

# ============================ 3. 全局状态 ============================
temp = 0.0
humi = 0.0
light_val = 0
light_ref = 0
locked = True
armed = False
alarm_on = False
alarm_reason = ''
alarm_until = 0
alarm_cnt = 0
key_buf = ''
temp_hot = False
hot_next = 0
relock_at = 0
mqtt = None
pending_cmd = ''
wlan = None


# ======================= 4. 执行器与传感器驱动 =======================
def set_servo(angle):
    """舵机 0~180°：0°=上锁，90°=开锁"""
    servo.duty_ns(int(500000 + (angle / 180) * 2000000))


def read_env():
    global temp, humi
    try:
        sensor.measure()
        temp = sensor.temperature()
        humi = sensor.humidity()
    except OSError:
        pass


def beep(freq, ms):
    buzzer.freq(freq)
    buzzer.duty_u16(20000)
    time.sleep_ms(ms)
    buzzer.duty_u16(0)


# ---------------- 安全控制：键盘扫描 + 密码校验 ----------------
def scan_keypad():
    for ri in range(4):
        for rp in ROWS:
            rp.value(1)
        ROWS[ri].value(0)
        time.sleep_ms(2)
        for ci in range(4):
            if COLS[ci].value() == 0:
                for rp in ROWS:
                    rp.value(1)
                return KEYS[ri][ci]
    for rp in ROWS:
        rp.value(1)
    return None


def unlock_door():
    """开锁：舵机弹开 + 绿灯 + 自动撤防 + 解除报警 + 5 秒自动回锁"""
    global locked, armed, alarm_on, relock_at
    locked = False
    set_servo(90)
    led_green.value(1)
    led_red.value(0)
    alarm_on = False
    buzzer.duty_u16(0)
    armed = False
    relock_at = time.ticks_add(time.ticks_ms(), RELOCK_MS)


def lock_door():
    """上锁：舵机回位 + 灭绿灯 + 取消自动回锁"""
    global locked, relock_at
    locked = True
    relock_at = 0
    set_servo(0)
    led_green.value(0)
    led_red.value(0)


def handle_key(k):
    global key_buf, armed
    print('KEY', k)
    if armed and k != 'A':
        trigger_alarm('INTRUDE')
    if k == '*':
        key_buf = ''
        beep(1500, 40)
    elif k == 'A':
        armed = not armed
        key_buf = ''
        beep(1800 if armed else 900, 60)
        print('布防状态 ->', 'ON' if armed else 'OFF')
    elif k == '#':
        if key_buf == PASSWORD:
            if locked:
                unlock_door()
                start_melody(WELCOME)
                print('密码正确 -> 开锁 %d 秒后自动回锁' % (RELOCK_MS // 1000))
            else:
                lock_door()
                print('密码正确 -> 上锁')
            key_buf = ''
            beep(2200, 60)
        else:
            key_buf = ''
            trigger_alarm('KEY')
    elif k.isdigit() and len(key_buf) < 4:
        key_buf += k
        beep(2600, 30)


def auto_relock(now):
    global relock_at
    if relock_at and time.ticks_diff(now, relock_at) >= 0:
        relock_at = 0
        lock_door()
        print('开锁超时 -> 门锁自动回位')


# ------------------- 智能指示：自动灯光 + 报警 -------------------
_lamp_on = False


def auto_light():
    global _lamp_on
    on = light_val > LIGHT_ON
    if on != _lamp_on:
        _lamp_on = on
        print('客厅灯 ->', 'ON' if on else 'OFF', 'light=%d' % light_val)
    led_room.value(1 if on else 0)


def trigger_alarm(reason):
    global alarm_on, alarm_until, alarm_reason, alarm_cnt
    if not alarm_on:
        alarm_cnt += 1
        print('报警触发:', reason)
    alarm_on = True
    alarm_reason = reason
    alarm_until = time.ticks_add(time.ticks_ms(), ALARM_MS)


def update_alarm(now):
    global alarm_on
    if not alarm_on:
        return
    if time.ticks_diff(alarm_until, now) <= 0:
        alarm_on = False
        buzzer.duty_u16(0)
        led_red.value(0)
        return
    on = (now // 250) % 2
    buzzer.freq(1000)
    buzzer.duty_u16(32768 if on else 0)
    led_red.value(on)


# ---------------------- 创意拓展：非阻塞音乐 ----------------------
WELCOME = [(523, 150), (659, 150), (784, 150), (1047, 300)]


def start_melody(notes):
    global melody, mel_idx, mel_next, mel_on
    melody = list(notes)
    mel_idx = 0
    mel_on = len(melody) > 0
    mel_next = time.ticks_ms()


def update_melody(now):
    global mel_idx, mel_next, mel_on
    if not mel_on or alarm_on:
        return
    if time.ticks_diff(now, mel_next) > 0:
        if mel_idx >= len(melody):
            mel_on = False
            buzzer.duty_u16(0)
            return
        f, d = melody[mel_idx]
        buzzer.freq(f)
        buzzer.duty_u16(20000)
        mel_idx += 1
        mel_next = time.ticks_add(now, d)


# --------------------- 跨系统联动判断（L2/L3） ---------------------
def check_logic(now):
    global light_ref, temp_hot, hot_next
    if temp > TEMP_ALARM:
        if not temp_hot:
            temp_hot = True
            hot_next = time.ticks_add(now, HOT_REPEAT_MS)
            trigger_alarm('TEMP')
        elif time.ticks_diff(now, hot_next) >= 0:
            hot_next = time.ticks_add(now, HOT_REPEAT_MS)
            trigger_alarm('TEMP')
    else:
        temp_hot = False

    if armed and abs(light_val - light_ref) > LIGHT_JUMP:
        trigger_alarm('LIGHT')
    light_ref = light_val


def update_status_led(now):
    if alarm_on:
        return
    if armed:
        led_red.value(1 if (now % 1000) < 80 else 0)
    else:
        led_red.value(0)


# ---------------------------- OLED 界面 ----------------------------
def show_oled():
    oled.fill(0)
    oled.text('T:%.1fC H:%.0f%%' % (temp, humi), 0, 0)
    oled.text('Lock:%s Arm:%s' % ('SET' if locked else 'OPN',
                                  'ON' if armed else 'OFF'), 0, 16)
    oled.text('L:%5d B:%-4s' % (light_val, key_buf), 0, 32)
    if alarm_on:
        oled.text('ALARM!' + alarm_reason, 0, 48)
    else:
        oled.text('%s Intrude:%d' % ('NET' if mqtt else '---', alarm_cnt), 0, 48)
    oled.show()


# ========================= 5. 云端（WiFi + MQTT） =========================
def wifi_up():
    try:
        return wlan is not None and wlan.isconnected()
    except Exception:
        return False


def wifi_connect(timeout=15):
    global wlan
    try:
        if wlan is None:
            wlan = network.WLAN(network.STA_IF)
            wlan.active(True)
        if wlan.isconnected():
            return True
        wlan.connect(WIFI_SSID, WIFI_PASS)
        t0 = time.time()
        while not wlan.isconnected() and (time.time() - t0) < timeout:
            time.sleep_ms(200)
    except Exception as e:
        print('WiFi 异常:', e)
        return False
    if wlan.isconnected():
        print('WiFi 已连接', wlan.ifconfig()[0])
        return True
    print('WiFi 连接超时（仿真网络偶发，稍后自动重试）')
    return False


def on_cmd(topic, msg):
    """MQTT 回调：只登记命令，真正执行交给主循环，避免在收包上下文里做动作"""
    global pending_cmd
    try:
        s = msg.decode().strip().lower()
    except Exception:
        return
    print('云端收到指令:', s)
    pending_cmd = s


def mqtt_drop():
    global mqtt
    try:
        if mqtt:
            mqtt.disconnect()
    except Exception:
        pass
    mqtt = None


def mqtt_connect():
    global mqtt
    if not wifi_up():
        return False
    try:
        c = MQTTClient(CLIENT_ID, BROKER, BROKER_PORT, keepalive=60)
        c.set_callback(on_cmd)
        c.connect()
        c.subscribe(TOPIC_CMD)
        mqtt = c
        print('MQTT 已连接 %s ，主题前缀 %s' % (BROKER, PREFIX))
        return True
    except Exception as e:
        print('MQTT 连接失败:', e)
        mqtt = None
        return False


def state_json():
    return ('{"t":%.1f,"h":%.0f,"lock":%d,"arm":%d,"lamp":%d,"ldr":%d,'
            '"alarm":"%s","cnt":%d,"up":%d}') % (
        temp, humi,
        1 if locked else 0,
        1 if armed else 0,
        1 if _lamp_on else 0,
        light_val,
        alarm_reason if alarm_on else '',
        alarm_cnt,
        (time.ticks_ms() // 1000) % 100000)


def publish_state():
    if not mqtt:
        return
    try:
        # 上报前恢复阻塞：check_msg 会把 socket 切成非阻塞，非阻塞写可能只发半包
        mqtt.sock.setblocking(True)
        mqtt.publish(TOPIC_STATE, state_json(), retain=True)
        mqtt.sock.setblocking(False)
    except OSError as e:
        print('上报失败，断开重连:', e)
        mqtt_drop()


def do_cmd(c):
    """执行云端指令"""
    global armed
    if c == 'open':
        unlock_door()
        start_melody(WELCOME)
        print('云端指令：远程开锁')
    elif c == 'lock':
        lock_door()
        print('云端指令：远程上锁')
    elif c == 'arm':
        armed = True
        print('云端指令：远程布防')
    elif c == 'disarm':
        armed = False
        print('云端指令：远程撤防')
    else:
        print('未知指令:', c)


# ============================= 6. 启动 =============================
set_servo(0)
led_green.value(0)
led_red.value(0)
led_room.value(0)

melody = []
mel_idx = 0
mel_next = 0
mel_on = False

light_val = ldr.read_u16()
light_ref = light_val
read_env()
show_oled()
print('智能小屋启动：T=%.1fC H=%.0f%% Light=%d' % (temp, humi, light_val))
print('密码 1234 后按 # 开锁；A 布防/撤防；* 清空输入')

print('正在连接 WiFi ...')
if wifi_connect():
    print('正在连接 MQTT ...')
    mqtt_connect()

# ==================== 7. 时间分片主循环（无长延时） ====================
t_env = time.ticks_ms()
t_key = time.ticks_ms()
t_light = time.ticks_ms()
t_disp = time.ticks_ms()
t_net = time.ticks_ms()
t_pub = time.ticks_ms()
t_retry = time.ticks_ms()
prev_key = None
last_key_ms = 0

while True:
    now = time.ticks_ms()

    # ① 键盘：50 ms 一次
    if time.ticks_diff(now, t_key) >= 50:
        t_key = now
        k = scan_keypad()
        if k != prev_key:
            if k is not None and time.ticks_diff(now, last_key_ms) > 120:
                handle_key(k)
                last_key_ms = now
            prev_key = k

    # ② 环境：2 s 一次
    if time.ticks_diff(now, t_env) >= 2000:
        t_env = now
        read_env()

    # ③ 灯光与联动：300 ms 一次
    if time.ticks_diff(now, t_light) >= 300:
        t_light = now
        light_val = ldr.read_u16()
        auto_light()
        check_logic(now)

    # ④ 报警、回锁、状态灯、提示音
    auto_relock(now)
    update_alarm(now)
    update_status_led(now)
    update_melody(now)

    # ⑤ 云端收指令：50 ms 一次（非阻塞）
    if time.ticks_diff(now, t_net) >= 50:
        t_net = now
        if mqtt:
            try:
                mqtt.check_msg()
            except OSError as e:
                print('MQTT 断开:', e)
                mqtt_drop()
        if pending_cmd:
            c = pending_cmd
            pending_cmd = ''
            do_cmd(c)

    # ⑥ 云端上报：3 s 一次
    if time.ticks_diff(now, t_pub) >= PUB_MS:
        t_pub = now
        publish_state()

    # ⑦ 断线重连：10 s 试一次
    if mqtt is None and time.ticks_diff(now, t_retry) >= 10000:
        t_retry = now
        if wifi_up() or wifi_connect(8):
            mqtt_connect()

    # ⑧ 刷屏：500 ms 一次
    if time.ticks_diff(now, t_disp) >= 500:
        t_disp = now
        show_oled()

    time.sleep_ms(5)
