"""SSD1306 OLED 驱动（I2C 接口，128x64）
精简版：只保留本项目用到的接口，与官方 ssd1306.py 的调用方式一致
    oled = SSD1306_I2C(128, 64, i2c)
    oled.fill(0) / oled.text(s, x, y) / oled.show()
显存按 MONO_VLSB 组织，与 SSD1306 的 GDDRAM 页结构一一对应，刷屏时整块写入
"""
import framebuf


class SSD1306_I2C:
    def __init__(self, width, height, i2c, addr=0x3C):
        self.width = width
        self.height = height
        self.i2c = i2c
        self.addr = addr
        self.buffer = bytearray(width * height // 8)
        self.fb = framebuf.FrameBuffer(self.buffer, width, height, framebuf.MONO_VLSB)
        # ---- 上电初始化序列（128x64，I2C，内部电荷泵） ----
        self._cmd(0xAE)                          # 关显示
        self._cmd(0xD5); self._cmd(0x80)         # 时钟分频
        self._cmd(0xA8); self._cmd(height - 1)   # 多路复用比 = 行数
        self._cmd(0xD3); self._cmd(0x00)         # 显示偏移 0
        self._cmd(0x40)                          # 起始行 0
        self._cmd(0x8D); self._cmd(0x14)         # 电荷泵开启
        self._cmd(0x20); self._cmd(0x00)         # 水平寻址模式
        self._cmd(0xA1)                          # 段重映射（左右方向）
        self._cmd(0xC8)                          # COM 反向扫描（上下方向）
        self._cmd(0xDA); self._cmd(0x12 if height == 64 else 0x02)
        self._cmd(0x81); self._cmd(0xCF)         # 对比度
        self._cmd(0xD9); self._cmd(0xF1)         # 预充电周期
        self._cmd(0xDB); self._cmd(0x40)         # VCOMH
        self._cmd(0xA4)                          # 按显存内容显示
        self._cmd(0xA6)                          # 正常显示（非反色）
        self._cmd(0x2E)                          # 关滚动
        self._cmd(0xAF)                          # 开显示
        self.fill(0)
        self.show()

    def _cmd(self, c):
        self.i2c.writeto(self.addr, bytes([0x00, c]))

    def fill(self, c):
        self.fb.fill(c)

    def text(self, s, x, y):
        self.fb.text(s, x, y)

    def pixel(self, x, y, c):
        self.fb.pixel(x, y, c)

    def show(self):
        self._cmd(0x21); self._cmd(0x00); self._cmd(self.width - 1)
        self._cmd(0x22); self._cmd(0x00); self._cmd(self.height // 8 - 1)
        buf = bytearray(len(self.buffer) + 1)
        buf[0] = 0x40
        buf[1:] = self.buffer
        self.i2c.writeto(self.addr, buf)