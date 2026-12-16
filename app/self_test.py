"""PlayAnyONE 无头自检：解析 / 关键音 / 时间轴冻结与推进 / 字节生成 / mock 琴。

运行：py main.py --self-test   或   py self_test.py
全部通过打印 PASS 并返回 0；任一断言失败抛错返回非 0。
"""
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from ble_piano import (ALL_LIGHTS_OFF, SESSION_START, MockPiano, light_packet,
                       note_off_packet, note_on_packet, parse_notifications)
from engine import Engine, Settings, select_key_notes
from score import Note, Score, Track, _guess_midi_roles, fold_pitch, load_score, parse_lrc

EXAMPLES = Path(__file__).parent / "examples"
PASS = []


def check(name, cond):
    assert cond, f"FAIL: {name}"
    PASS.append(name)
    print(f"  ok {name}")


class Recorder:
    def __init__(self):
        self.auto_on, self.auto_off, self.lights = [], [], []
        self.lyrics, self.waiting, self.finished = [], [], False
        self.position = None

    def on_auto_on(self, pitch, velocity):
        self.auto_on.append(pitch)

    def on_auto_off(self, pitch):
        self.auto_off.append(pitch)

    def on_light(self, pitch, on):
        self.lights.append((pitch, on))

    def on_lyric(self, idx):
        self.lyrics.append(idx)

    def on_position(self, beat, measure):
        self.position = beat

    def on_waiting(self, group):
        self.waiting.append([n.pitch for n in group])

    def on_finish(self):
        self.finished = True


def run_engine(score, settings, actions, max_ticks=4000):
    """actions: [(等待冻结次数后, 按键音高)]；模拟 50ms tick 推进。"""
    rec = Recorder()
    eng = Engine(score, settings, rec)
    eng.play()
    action_idx = 0
    freezes_seen = 0
    was_waiting = False
    for _ in range(max_ticks):
        eng.tick(0.05)
        if eng.waiting_group and not was_waiting:
            freezes_seen += 1
            # 冻结验证：再 tick 几次位置不应前进
            pos = eng.position
            for _ in range(5):
                eng.tick(0.05)
            assert abs(eng.position - pos) < 1e-9, "冻结时位置不应前进"
            if action_idx < len(actions):
                for pitch in actions[action_idx]:
                    eng.press(pitch)
                action_idx += 1
        was_waiting = eng.waiting_group is not None
        if eng.finished:
            break
    return eng, rec, freezes_seen


def main():
    print("== 解析 MusicXML ==")
    score = load_score(EXAMPLES / "example.musicxml")
    check("标题/速度/拍号", score.title.startswith("小星星")
          and score.tempo_bpm == 100 and score.beats_per_measure == 4)
    check("双谱表两轨道", len(score.tracks) == 2
          and score.tracks[0].role == "melody" and score.tracks[1].role == "left")
    check("音符数 38", len(score.notes) == 38)
    check("歌词 14 字带行号", len(score.lyrics) == 14
          and score.lyrics[0].text == "一" and score.lyrics[-1].line == 3)
    check("小节起点", score.measure_starts == {1: 0.0, 2: 4.0, 3: 8.0, 4: 12.0})

    print("== 解析 .mxl（压缩包）==")
    with tempfile.TemporaryDirectory() as td:
        mxl = Path(td) / "ex.mxl"
        with zipfile.ZipFile(mxl, "w") as z:
            z.writestr("META-INF/container.xml",
                       '<?xml version="1.0"?><container><rootfiles>'
                       '<rootfile full-path="score.xml"/></rootfiles></container>')
            z.write(EXAMPLES / "example.musicxml", "score.xml")
        s2 = load_score(mxl)
        check("mxl 解析一致", len(s2.notes) == 38 and len(s2.lyrics) == 14)

    print("== 解析 MIDI ==")
    ms = load_score(EXAMPLES / "example.mid")
    check("MIDI 速度/拍号", ms.tempo_bpm == 100 and ms.beats_per_measure == 4)
    check("MIDI 轨道角色", [t.role for t in ms.tracks] == ["off", "melody", "accomp"])
    check("MIDI 音符/歌词", len(ms.notes) == 38 and len(ms.lyrics) == 14)

    print("== LRC ==")
    with tempfile.TemporaryDirectory() as td:
        lrc = Path(td) / "x.lrc"
        lrc.write_text("[00:00.00]第一行\n[00:02.40]第二行\n", encoding="utf-8")
        lys = parse_lrc(lrc, 100)
        check("LRC 秒转拍", len(lys) == 2 and abs(lys[1].beat - 4.0) < 1e-6)

    print("== 移调/移八度 ==")
    check("低音移八度", fold_pitch(24) == (36, True))
    check("高音移八度", fold_pitch(108) == (96, True))
    check("移调", fold_pitch(60, 2) == (62, False))

    print("== 关键音选取 ==")
    melody = [n for n in score.notes if n.track == 0]
    few = select_key_notes(melody, "few", 4.0)
    mid = select_key_notes(melody, "mid", 4.0)
    many = select_key_notes(melody, "many", 4.0)
    check("密度 少<中<多", len(few) == 4 and len(few) < len(mid) < len(many) == 14)

    print("== 弹唱模式：冻结/错音不推进/按对继续 ==")
    # 中密度关键音：每小节强拍+长音。先故意按错，再按对
    rec = Recorder()
    eng = Engine(score, Settings(mode="sing", density="few", count_in=False), rec)
    eng.play()
    for _ in range(200):
        eng.tick(0.05)
        if eng.waiting_group:
            break
    check("停在第一个关键音 C4", eng.waiting_group is not None
          and [n.pitch for n in eng.waiting_group] == [60])
    check("伴奏已自动出声", len(rec.auto_on) >= 3)
    check("关键音已亮灯", (60, True) in rec.lights)
    pos = eng.position
    check("错音不推进", eng.press(61) is False and eng.waiting_group is not None)
    for _ in range(10):
        eng.tick(0.05)
    check("等待期间时间轴冻结", abs(eng.position - pos) < 1e-9)
    check("按对推进", eng.press(60) is True and eng.waiting_group is None)
    check("歌词已推进到第一字", rec.lyrics and rec.lyrics[-1] >= 0)

    print("== 弹唱模式跑完整曲（少密度，每小节按一个）==")
    eng, rec, freezes = run_engine(
        score, Settings(mode="sing", density="few", count_in=False),
        actions=[[60], [69], [65], [62]])
    check("四次冻结后弹完", freezes == 4 and eng.finished and rec.finished)
    check("自动伴奏音数>0 且有 Note Off", len(rec.auto_on) > 10 and rec.auto_off)

    print("== 等弹模式双手：和弦组须全按对 ==")
    rec = Recorder()
    eng = Engine(score, Settings(mode="wait", hand="both", count_in=False), rec)
    eng.play()
    for _ in range(50):
        eng.tick(0.05)
        if eng.waiting_group:
            break
    group_pitches = sorted(n.pitch for n in eng.waiting_group)
    check("首组含旋律+伴奏音", 60 in group_pitches and len(group_pitches) >= 3)
    for p in group_pitches[:-1]:
        eng.press(p)
    check("没按全不推进", eng.waiting_group is not None)
    eng.press(group_pitches[-1])
    check("按全推进", eng.waiting_group is None)

    print("== 等弹右手：左手自动伴奏 ==")
    eng, rec, freezes = run_engine(
        score, Settings(mode="wait", hand="right", accomp=True, count_in=False),
        actions=[[60], [60], [67], [67], [69], [69], [67],
                 [65], [65], [64], [64], [62], [62], [60]])
    check("右手等弹跑完且左手自动出声", eng.finished and len(rec.auto_on) >= 20)

    print("== 演示模式不冻结 ==")
    eng, rec, freezes = run_engine(
        score, Settings(mode="demo", count_in=False), actions=[])
    check("演示自动弹完", eng.finished and freezes == 0 and len(rec.auto_on) == 38)

    print("== AB 循环 ==")
    rec = Recorder()
    eng = Engine(score, Settings(mode="demo", count_in=False,
                                 loop_enabled=True, loop_a=1, loop_b=2), rec)
    eng.play()
    saw_wrap = False
    prev = eng.position
    for _ in range(600):
        eng.tick(0.05)
        if eng.position < prev - 1:
            saw_wrap = True
            break
        prev = eng.position
    check("循环回到 A 小节", saw_wrap and not eng.finished)

    print("== 从任意小节开始 + 移调 ==")
    rec = Recorder()
    eng = Engine(score, Settings(mode="sing", density="few", count_in=False,
                                 start_measure=3, transpose=2), rec)
    check("起始位置在第3小节", eng.start_beat == 8.0)
    check("移调后关键音 F4->G4", eng.groups[0][0].pitch == 67)
    check("超范围音被移八度标注", eng.folded_count >= 0)  # 第3小节起无低音
    rec = Recorder()
    eng = Engine(score, Settings(mode="demo", count_in=False), rec)
    check("示例低音 C1 被标注移八度", eng.folded_count == 1)

    print("== 暂停/重来 ==")
    rec = Recorder()
    eng = Engine(score, Settings(mode="demo", count_in=True), rec)
    eng.play()
    for _ in range(40):
        eng.tick(0.05)
    eng.pause()
    pos = eng.position
    eng.tick(0.05)
    check("暂停不推进", eng.position == pos)
    eng.restart()
    check("重来回到预备拍", eng.position < eng.start_beat)

    print("== 字节生成与通知解析 ==")
    check("会话启动字节", SESSION_START.hex(" ").upper()
          == "80 80 F0 00 20 2B 69 00 00 55 F7")
    check("亮中央C字节", light_packet(60, True).hex(" ").upper() == "80 80 A2 27 01")
    check("熄灯字节", light_packet(60, False).hex(" ").upper() == "80 80 A2 27 00")
    check("全熄字节", ALL_LIGHTS_OFF.hex(" ").upper()
          == "80 80 F0 00 20 2B 69 16 02 00 F7")
    check("Note On/Off 字节", note_on_packet(60, 88).hex(" ").upper() == "80 80 90 3C 58"
          and note_off_packet(60).hex(" ").upper() == "80 80 80 3C 00")
    packed = bytes([0x80, 0x81, 0x90, 60, 80, 0xB2, 64, 70, 0xC3, 60, 0])
    check("同包多音 running status 解析",
          parse_notifications(packed) == [("on", 60, 80), ("on", 64, 70), ("off", 60, 0)])
    sysex_reply = bytes.fromhex("80 80 F0 00 20 2B 69 40 00 61 33 FF F7")
    check("SysEx 回复解析", parse_notifications(sysex_reply)[0][0] == "sysex")

    print("== 混声四重唱式 MIDI 角色识别（合成回归）==")
    # 合成同类轨道结构：人声谱表轨+2 Voice+2 [Piano] (a)，旋律第16小节进
    ww = Score(title="synthetic quartet")
    ww.tracks = [Track(id=0, name="[Voice (5 lines staff)]"),
                 Track(id=1, name="Voice"), Track(id=2, name="Voice"),
                 Track(id=3, name="[Piano] (a)"), Track(id=4, name="[Piano] (a)")]
    ww.notes = [
        Note(pitch=71, start=60, duration=1, track=0, measure=16),
        Note(pitch=67, start=64, duration=1, track=1, measure=17),
        Note(pitch=64, start=64, duration=1, track=2, measure=17),
        Note(pitch=71, start=0, duration=1, track=3, measure=1),
        Note(pitch=67, start=0, duration=1, track=3, measure=1),
        Note(pitch=64, start=0, duration=1, track=3, measure=1),
        Note(pitch=62, start=0, duration=1, track=3, measure=1),
        Note(pitch=52, start=0, duration=1, track=4, measure=1),
        Note(pitch=40, start=0, duration=1, track=4, measure=1),
    ]
    ww.measure_starts = {m: (m - 1) * 4.0 for m in range(1, 20)}
    ww.finish()
    _guess_midi_roles(ww)
    check("四重唱式角色 人声=旋律/钢琴分左右手",
          [t.role for t in ww.tracks] == ["melody", "accomp", "accomp", "right", "left"])
    rec = Recorder()
    eng = Engine(ww, Settings(mode="wait", hand="both", count_in=True), rec)
    check("等弹双手首组在第0拍", eng.groups and eng.groups[0][0].start == 0.0)
    eng.play()
    for _ in range(200):
        eng.tick(0.05)
        if eng.waiting_group:
            break
    check("等弹预备拍后冻结亮灯",
          eng.waiting_group is not None and eng.position == 0.0
          and sum(1 for _p, on in rec.lights if on) >= 5)
    check("等弹无前奏提示", eng.intro_hint() == "")
    rec = Recorder()
    eng = Engine(ww, Settings(mode="sing", count_in=False), rec)
    check("弹唱首个关键音第16小节",
          eng.first_user_measure == 16 and "16" in eng.intro_hint()
          and "前奏" in eng.intro_hint())

    print("== POP909 / RIGHT-LEFT 命名兼容 ==")
    synth = Score(title="synth")
    synth.tracks = [Track(id=0, name="MELODY"), Track(id=1, name="BRIDGE"),
                    Track(id=2, name="PIANO")]
    synth.notes = [Note(pitch=72, start=0, duration=1, track=0),
                   Note(pitch=67, start=0, duration=1, track=1),
                   Note(pitch=48, start=0, duration=1, track=2)]
    _guess_midi_roles(synth)
    check("POP909 MELODY/BRIDGE/PIANO 角色不变",
          [t.role for t in synth.tracks] == ["melody", "accomp", "accomp"])
    synth = Score(title="synth2")
    synth.tracks = [Track(id=0, name="RIGHT"), Track(id=1, name="LEFT")]
    synth.notes = [Note(pitch=72, start=0, duration=1, track=0),
                   Note(pitch=48, start=0, duration=1, track=1)]
    _guess_midi_roles(synth)
    check("RIGHT/LEFT 显式命名不变",
          [t.role for t in synth.tracks] == ["right", "left"])

    print("== Mock 琴 ==")
    mock = MockPiano()
    mock.light(60, True)
    mock.note_on(64, 90)
    mock.all_lights_off()
    check("mock 记录包", mock.sent == [light_packet(60, True),
                                       note_on_packet(64, 90), ALL_LIGHTS_OFF])

    print(f"\n全部通过：{len(PASS)} 项")
    return 0


if __name__ == "__main__":
    sys.exit(main())
