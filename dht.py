# dht.py —— DHT11 / DHT22 单总线驱动（纯 MicroPython 实现，RP2040 通用）
# 官方 rp2 固件不带 dht 模块，因此工程自带本文件，main.py 里 import dht 即可。
# 原理：主机拉低总线 ≥18ms 发起始信号 → 释放总线 → 从机回 80us 低 + 80us 高
#       之后连续 40 个数据位，每位 = 50us 低 + (26us 高=0 / 70us 高=1)
import time
from machine import Pin, time_pulse_us

_RESP = 200          # 响应超时（us）
_BIT = 300           # 单位超时（us）


class DHTBase:
    def __init__(self, pin):
        self.pin = pin
        self.buf = bytearray(5)

    def measure(self):
        buf = self.buf
        pin = self.pin
        # 1) 主机起始信号：拉低 18ms 以上
        pin.init(Pin.OUT, Pin.PULL_UP)
        pin.value(0)
        time.sleep_ms(20)
        # 2) 释放总线，交还给从机（内部上拉）
        pin.init(Pin.IN, Pin.PULL_UP)
        # 3) 从机响应：约 80us 低 + 80us 高
        if time_pulse_us(pin, 0, _RESP) < 0:
            raise OSError("DHT 无响应")
        if time_pulse_us(pin, 1, _RESP) < 0:
            raise OSError("DHT 无响应")
        # 4) 逐位读 40 bit：先过掉 50us 低电平，再量高电平宽度
        for i in range(40):
            if time_pulse_us(pin, 0, _BIT) < 0:
                raise OSError("DHT 读位超时")
            t = time_pulse_us(pin, 1, _BIT)
            if t < 0:
                raise OSError("DHT 读位超时")
            if i % 8 == 0:
                buf[i // 8] = 0
            buf[i // 8] <<= 1
            if t > 50:            # 高电平 >50us 判为 1
                buf[i // 8] |= 1
        # 5) 校验和
        if (buf[0] + buf[1] + buf[2] + buf[3]) & 0xFF != buf[4]:
            raise OSError("DHT 校验失败")
        return buf


class DHT11(DHTBase):
    def temperature(self):
        return self.buf[2]

    def humidity(self):
        return self.buf[0]


class DHT22(DHTBase):
    def temperature(self):
        t = ((self.buf[2] & 0x7F) << 8) | self.buf[3]
        if self.buf[2] & 0x80:
            t = -t
        return t / 10.0

    def humidity(self):
        return (((self.buf[0] << 8) | self.buf[1]) / 10.0)