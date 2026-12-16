"""生成示例 MIDI（与 example.musicxml 同曲：《小星星》前四小节）。

轨道1 旋律（带 lyric 事件），轨道2 伴奏。运行：python generate_examples.py
"""
import struct
from pathlib import Path

PPQ = 480
MELODY = [(60, 1, "一"), (60, 1, "闪"), (67, 1, "一"), (67, 1, "闪"),
          (69, 1, "亮"), (69, 1, "晶"), (67, 2, "晶"),
          (65, 1, "满"), (65, 1, "天"), (64, 1, "都"), (64, 1, "是"),
          (62, 1, "小"), (62, 1, "星"), (60, 2, "星")]
ACCOMP = [([48, 52, 55], 2), ([48, 52, 55], 2), ([53, 57, 60], 2), ([48, 52, 55], 2),
          ([53, 57, 60], 2), ([48, 52, 55], 2), ([43, 47, 50], 2), ([48, 52, 55], 2)]


def vlq(n):
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append(0x80 | (n & 0x7F))
        n >>= 7
    return bytes(reversed(out))


def track(events):
    """events: [(tick, bytes)]，自动算 delta。"""
    data, last = b"", 0
    for tick, payload in sorted(events, key=lambda e: e[0]):
        data += vlq(tick - last) + payload
        last = tick
    data += vlq(0) + b"\xff\x2f\x00"
    return b"MTrk" + struct.pack(">I", len(data)) + data


def meta(kind, payload):
    return bytes([0xFF, kind]) + vlq(len(payload)) + payload


def main():
    tempo_us = 600_000  # 100 BPM
    conductor = track([
        (0, meta(0x03, "Conductor".encode())),
        (0, meta(0x51, tempo_us.to_bytes(3, "big"))),
        (0, meta(0x58, bytes([4, 2, 24, 8]))),
    ])
    ev, tick = [(0, meta(0x03, "Melody 旋律".encode()))], 0
    for pitch, beats, lyric in MELODY:
        ev.append((tick, meta(0x05, lyric.encode("utf-8"))))
        ev.append((tick, bytes([0x90, pitch, 88])))
        ev.append((tick + beats * PPQ, bytes([0x80, pitch, 0])))
        tick += beats * PPQ
    melody = track(ev)
    ev, tick = [(0, meta(0x03, "Accompaniment 伴奏".encode()))], 0
    for pitches, beats in ACCOMP:
        for p in pitches:
            ev.append((tick, bytes([0x91, p, 64])))
            ev.append((tick + beats * PPQ, bytes([0x81, p, 0])))
        tick += beats * PPQ
    accomp = track(ev)
    header = b"MThd" + struct.pack(">IHHH", 6, 1, 3, PPQ)
    out = Path(__file__).with_name("example.mid")
    out.write_bytes(header + conductor + melody + accomp)
    print("wrote", out)


if __name__ == "__main__":
    main()
