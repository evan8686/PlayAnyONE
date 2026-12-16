"""PlayAnyONE 蓝牙协议层（TheONE Sing）（已在 Sing 61 键真机上实测通过）。

BLE MIDI 标准服务；每包 80 80 + MIDI 数据。
亮灯 A2 <note-21> 01，熄灯 A2 <note-21> 00，全熄 SysEx 16 02 00，
会话启动 SysEx F0 00 20 2B 69 00 00 55 F7。
自动演奏用普通 Note On/Off（通道 1）发给琴出声。
"""
from __future__ import annotations

import asyncio
import threading

MIDI_SERVICE = "03b80e5a-ede8-4b33-a751-6ce34ec4c700"
MIDI_CHAR = "7772e5db-3868-4112-a1a9-f2669d106bf3"


def packet(midi: bytes) -> bytes:
    return bytes([0x80, 0x80]) + midi


def sysex(*data: int) -> bytes:
    return packet(bytes([0xF0, 0x00, 0x20, 0x2B, 0x69, *data, 0xF7]))


def light_packet(note: int, on: bool = True) -> bytes:
    return packet(bytes([0xA2, note - 21, 1 if on else 0]))


def note_on_packet(note: int, velocity: int = 80) -> bytes:
    return packet(bytes([0x90, note, max(1, min(127, velocity))]))


def note_off_packet(note: int) -> bytes:
    return packet(bytes([0x80, note, 0]))


SESSION_START = sysex(0x00, 0x00, 0x55)
ALL_LIGHTS_OFF = sysex(0x16, 0x02, 0x00)


def parse_notifications(data: bytes):
    """解析 BLE MIDI 通知 -> [('on', pitch, vel) / ('off', pitch, vel) /
    ('sysex', hex)]。处理每条消息前的 timestamp 字节与 running status
    （与已实测的测试脚本同一实现）。"""
    msgs, status, i = [], None, 1
    while i < len(data):
        if data[i] & 0x80:
            i += 1
        if i >= len(data):
            break
        b = data[i]
        if b == 0xF0:
            j = data.find(0xF7, i)
            end = j + 1 if j >= 0 else len(data)
            msgs.append(("sysex", data[i:end].hex(" ").upper()))
            i, status = end, None
            continue
        if b & 0x80:
            if b >= 0xF0:
                i += 1
                continue
            status = b
            i += 1
        if status is None:
            i += 1
            continue
        kind = status & 0xF0
        need = 1 if kind in (0xC0, 0xD0) else 2
        if i + need > len(data):
            break
        d = data[i:i + need]
        i += need
        if kind == 0x90 and d[1] > 0:
            msgs.append(("on", d[0], d[1]))
        elif kind in (0x80, 0x90):
            msgs.append(("off", d[0], d[1]))
    return msgs


class MockPiano:
    """无琴模拟：记录所有发出的包，供自检和界面模拟模式用。"""

    def __init__(self):
        self.sent = []
        self.connected = True
        self.name = "模拟琴（无硬件）"

    def send(self, pkt: bytes):
        self.sent.append(pkt)

    def light(self, note, on=True):
        self.send(light_packet(note, on))

    def all_lights_off(self):
        self.send(ALL_LIGHTS_OFF)

    def note_on(self, note, velocity=80):
        self.send(note_on_packet(note, velocity))

    def note_off(self, note):
        self.send(note_off_packet(note))


class PianoConnection:
    """后台线程跑 asyncio + bleak；界面通过回调收按键/状态。

    on_note(kind, pitch, velocity)   kind='on'/'off'
    on_status(text, connected_bool)
    """

    def __init__(self, on_note, on_status):
        self.on_note = on_note
        self.on_status = on_status
        self.connected = False
        self.name = ""
        self._loop = None
        self._client = None
        self._queue = None
        self._thread = None
        self._stop = threading.Event()

    # ---- 界面线程调用 ----
    def connect(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def disconnect(self):
        self._stop.set()
        if self._loop:
            self._loop.call_soon_threadsafe(self._loop.stop)

    def send(self, pkt: bytes):
        if self._loop and self._queue is not None and self.connected:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, pkt)

    def light(self, note, on=True):
        self.send(light_packet(note, on))

    def all_lights_off(self):
        self.send(ALL_LIGHTS_OFF)

    def note_on(self, note, velocity=80):
        self.send(note_on_packet(note, velocity))

    def note_off(self, note):
        self.send(note_off_packet(note))

    # ---- 后台线程 ----
    def _run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._connect_and_serve())
        except Exception as exc:  # 连接失败/断线都回到界面提示
            self.connected = False
            self.on_status(f"连接失败或已断开：{exc}", False)
        finally:
            self.connected = False

    async def _connect_and_serve(self):
        from bleak import BleakClient, BleakScanner

        self.on_status("扫描蓝牙中…（琴要开机，手机官方 App 先关）", False)
        devices = await BleakScanner.discover(timeout=8.0, return_adv=True)
        target = None
        for dev, adv in devices.values():
            uuids = [u.lower() for u in (adv.service_uuids or [])]
            if MIDI_SERVICE in uuids:
                target = dev
                self.name = dev.name or adv.local_name or "The ONE Sing"
                break
        if target is None:
            self.on_status("没扫到琴：确认琴开机、没被手机 App 占着，再点连接", False)
            return
        self.on_status(f"连接 {self.name} …", False)
        disconnected = asyncio.Event()

        def _on_disconnect(_client):
            disconnected.set()

        async with BleakClient(target, disconnected_callback=_on_disconnect) as client:
            self._client = client
            self._queue = asyncio.Queue()

            async def writer():
                while True:
                    pkt = await self._queue.get()
                    try:
                        await client.write_gatt_char(MIDI_CHAR, pkt, response=False)
                    finally:
                        self._queue.task_done()

            writer_task = asyncio.ensure_future(writer())

            def on_notify(_sender, data: bytearray):
                for m in parse_notifications(bytes(data)):
                    if m[0] in ("on", "off"):
                        self.on_note(m[0], m[1], m[2])

            await client.start_notify(MIDI_CHAR, on_notify)
            self.connected = True
            self.send(SESSION_START)
            self.send(ALL_LIGHTS_OFF)
            self.on_status(f"已连接 {self.name}", True)
            try:
                while not self._stop.is_set() and not disconnected.is_set():
                    await asyncio.sleep(0.3)
            finally:
                self.connected = False
                try:
                    await client.write_gatt_char(MIDI_CHAR, ALL_LIGHTS_OFF,
                                                 response=False)
                    await client.stop_notify(MIDI_CHAR)
                except Exception:
                    pass
                writer_task.cancel()
        if not self._stop.is_set():
            self.on_status("琴已断开，点「连接琴」重连", False)
