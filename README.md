# SmartHome-Pico-W-Wokwi

哈尔滨工程大学《创新认知与实践（一）》综合设计 —— 基于 Raspberry Pi Pico W 的智能家居监控与安防系统（Wokwi 仿真）。

## 功能

- 环境监控：DHT22 采集温湿度，SSD1306 OLED 四行显示
- 安全控制：4×4 矩阵键盘密码开锁（1234 + #），SG90 舵机模拟锁舌，开锁 5 s 后自动回位；按 A 布防（红灯 1 Hz 慢闪），布防状态下按任意数字键触发入侵报警
- 智能指示：光敏 ADC 自动开客厅灯（双阈值迟滞），温度超过 30 ℃ 蜂鸣器每 8 s 重报一次
- 云端接入：EMQX 公共 broker，网页看板查看温湿度 / 门锁 / 布防 / 客厅灯 / 光照，并支持远程 open / lock / arm / disarm

## 文件

| 文件 | 说明 |
| --- | --- |
| main.py | 主程序（含内联精简 MQTT 客户端，约 710 行） |
| diagram.json | Wokwi 电路图（板型 board-pi-pico-w） |
| ssd1306.py | OLED 驱动 |
| dht.py | DHT22 驱动 |
| cloud_dashboard.html | 本地网页看板（mqtt.js / WebSocket 8084） |

## 使用

1. 打开 <https://wokwi.com/projects/new/micropython-pi-pico>，板型务必选 **Raspberry Pi Pico W**（part type 必须是 `board-pi-pico-w`，否则没有 WiFi 能力）
2. 把上面四个文件分别贴进 Wokwi 的 main.py / diagram.json / ssd1306.py / dht.py
3. 用浏览器直接打开 cloud_dashboard.html，点 Start 运行仿真

## 关键参数

`PASSWORD='1234'`、`TEMP_ALARM=30`、`LIGHT_ON=40000`、`LIGHT_JUMP=15000`、`RELOCK_MS=5000`、`HOT_REPEAT_MS=8000`、`PUB_MS=3000`

## 已知限制

- Wokwi 公共 IoT 网关偶发断连（`MQTT 断开: -1`、`ECONNRESET`），属网关侧稳定性问题
- Wokwi 标签切到后台会被浏览器节流，仿真暂停，看板显示“设备离线”
