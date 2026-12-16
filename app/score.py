"""PlayAnyONE 曲谱解析：MusicXML (.musicxml/.xml/.mxl)、MIDI (.mid)、LRC 歌词。

只用标准库。统一模型：
  Score -> tracks: [Track], notes: [Note], lyrics: [Lyric]
时间一律用「拍」(quarter note = 1.0)，与速度无关；播放时再换算成秒。
"""
from __future__ import annotations

import re
import struct
from bisect import bisect_right
from collections import Counter
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

LOW, HIGH = 36, 96  # Sing 61 键 MIDI 范围
NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def note_name(n: int) -> str:
    return f"{NOTE_NAMES[n % 12]}{n // 12 - 1}"


@dataclass
class Note:
    pitch: int
    start: float          # 拍
    duration: float       # 拍
    track: int            # track id
    velocity: int = 80
    measure: int = 1      # 原谱小节号
    hand: str = ""        # 'right' / 'left' / ''（谱面信息，轨道角色可覆盖）
    lyric: str = ""

    @property
    def end(self) -> float:
        return self.start + self.duration


@dataclass
class Track:
    id: int
    name: str
    role: str = "accomp"  # melody / right / left / accomp / off
    note_count: int = 0


@dataclass
class Lyric:
    beat: float
    text: str
    line: int = 0         # 行号（同行逐字高亮用）


@dataclass
class Score:
    title: str
    tracks: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    lyrics: list = field(default_factory=list)
    tempo_bpm: float = 100.0
    beats_per_measure: float = 4.0
    measure_starts: dict = field(default_factory=dict)  # 小节号 -> 起始拍（首次出现）
    _measure_cache: list = field(default_factory=list, repr=False)  # [(起始拍, 小节号)] 已排序

    @property
    def total_beats(self) -> float:
        return max((n.end for n in self.notes), default=0.0)

    @property
    def max_measure(self) -> int:
        return max(self.measure_starts, default=1)

    def measure_at(self, beat: float) -> int:
        # 每帧都会调用：小节表只排序缓存一次，之后二分查找
        if len(self._measure_cache) != len(self.measure_starts):
            self._measure_cache = sorted(
                (b, m) for m, b in self.measure_starts.items())
        idx = bisect_right(self._measure_cache, (beat + 1e-6, float("inf"))) - 1
        return self._measure_cache[idx][1] if idx >= 0 else 1

    def finish(self):
        self.notes.sort(key=lambda n: (n.start, -n.pitch))
        counts = Counter(n.track for n in self.notes)
        for t in self.tracks:
            t.note_count = counts.get(t.id, 0)
        self.lyrics.sort(key=lambda x: x.beat)
        self._measure_cache = sorted(
            (b, m) for m, b in self.measure_starts.items())
        return self


def fold_pitch(pitch: int, transpose: int = 0):
    """移调 + 超出 61 键移八度。返回 (新音高, 是否移过八度)。"""
    p = pitch + transpose
    folded = False
    while p < LOW:
        p += 12
        folded = True
    while p > HIGH:
        p -= 12
        folded = True
    return p, folded


# ---------------------------------------------------------------- MusicXML

_STEP = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def _xml_root(path: Path) -> ET.Element:
    if path.suffix.lower() == ".mxl":
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            root_name = None
            if "META-INF/container.xml" in names:
                c = ET.fromstring(z.read("META-INF/container.xml"))
                for el in c.iter():
                    if el.tag.endswith("rootfile") and el.get("full-path"):
                        root_name = el.get("full-path")
                        break
            if not root_name:
                root_name = next(n for n in names
                                 if n.lower().endswith((".xml", ".musicxml"))
                                 and not n.startswith("META-INF"))
            return ET.fromstring(z.read(root_name))
    return ET.parse(path).getroot()


def _text(el, tag, default=""):
    child = el.find(tag)
    return child.text.strip() if child is not None and child.text else default


def parse_musicxml(path) -> Score:
    path = Path(path)
    root = _xml_root(path)
    title = ""
    for tag in ("work-title", "movement-title"):
        title = _text(root.find("work"), tag) if root.find("work") is not None else ""
        if title:
            break
        title = _text(root, tag)
        if title:
            break
    score = Score(title=title or path.stem)

    part_names = {}
    for sp in root.iter("score-part"):
        part_names[sp.get("id")] = _text(sp, "part-name") or sp.get("id") or "Part"

    # 每 part: [(小节号, [Note(相对小节内偏移)], 小节拍长)]，先收集再展开反复
    parts_data = []
    repeat_marks = {}   # (part_idx, measure_idx) -> 'forward'/'backward'
    track_by_key = {}

    def track_for(part_id, staff, clef_hand):
        key = (part_id, staff)
        if key not in track_by_key:
            name = part_names.get(part_id, part_id)
            if staff and int(staff) > 1:
                name = f"{name} · 谱表{staff}"
            role = "melody" if not score.tracks else ("left" if clef_hand == "left" else "accomp")
            if clef_hand == "right" and score.tracks:
                role = "right"
            t = Track(id=len(score.tracks), name=name, role=role)
            score.tracks.append(t)
            track_by_key[key] = t
        return track_by_key[key]

    for p_idx, part in enumerate(root.findall("part")):
        part_id = part.get("id")
        divisions = 1
        beats_pm = score.beats_per_measure
        staff_hand = {}
        measures = []
        for m_idx, meas in enumerate(part.findall("measure")):
            try:
                m_no = int(meas.get("number"))
            except (TypeError, ValueError):
                m_no = m_idx + 1
            cursor = 0.0
            last_start = 0.0
            max_end = 0.0
            m_notes = []
            open_ties = {}  # (track, pitch) -> Note
            for el in meas:
                if el.tag == "attributes":
                    d = _text(el, "divisions")
                    if d:
                        divisions = int(float(d))
                    time_el = el.find("time")
                    if time_el is not None:
                        b = _text(time_el, "beats")
                        bt = _text(time_el, "beat-type")
                        if b and bt:
                            beats_pm = float(b) * 4.0 / float(bt)
                            if p_idx == 0:
                                score.beats_per_measure = beats_pm
                    for clef in el.findall("clef"):
                        sign = _text(clef, "sign")
                        staff_no = clef.get("number") or "1"
                        staff_hand[staff_no] = "right" if sign == "G" else (
                            "left" if sign == "F" else "")
                elif el.tag == "direction":
                    metro = el.find(".//metronome")
                    if metro is not None:
                        pm = _text(metro, "per-minute")
                        if pm and p_idx == 0:
                            try:
                                score.tempo_bpm = float(pm)
                            except ValueError:
                                pass
                    sound = el.find("sound")
                    if sound is not None and sound.get("tempo") and p_idx == 0:
                        try:
                            score.tempo_bpm = float(sound.get("tempo"))
                        except ValueError:
                            pass
                elif el.tag == "barline":
                    rep = el.find("repeat")
                    if rep is not None:
                        repeat_marks[(p_idx, m_idx)] = rep.get("direction")
                elif el.tag in ("backup", "forward"):
                    dur = float(_text(el, "duration", "0") or 0) / divisions
                    cursor = max(0.0, cursor - dur) if el.tag == "backup" else cursor + dur
                elif el.tag == "note":
                    if el.find("grace") is not None:
                        continue
                    dur = float(_text(el, "duration", "0") or 0) / divisions
                    is_chord = el.find("chord") is not None
                    start = last_start if is_chord else cursor
                    if not is_chord:
                        last_start = cursor
                        cursor += dur
                    max_end = max(max_end, start + dur)
                    if el.find("rest") is not None:
                        continue
                    pitch_el = el.find("pitch")
                    if pitch_el is None:
                        continue
                    step = _text(pitch_el, "step")
                    alter = float(_text(pitch_el, "alter", "0") or 0)
                    octave = int(float(_text(pitch_el, "octave", "4") or 4))
                    pitch = 12 * (octave + 1) + _STEP[step] + int(alter)
                    staff = _text(el, "staff", "1") or "1"
                    hand = staff_hand.get(staff, "")
                    track = track_for(part_id, staff, hand)
                    lyric = ""
                    lyric_el = el.find("lyric")
                    if lyric_el is not None:
                        lyric = _text(lyric_el, "text")
                    tie_types = [t.get("type") for t in el.findall("tie")]
                    key = (track.id, pitch)
                    if "stop" in tie_types and key in open_ties:
                        open_ties[key].duration += dur
                        if "start" not in tie_types:
                            del open_ties[key]
                        continue
                    note = Note(pitch=pitch, start=start, duration=max(dur, 0.05),
                                track=track.id, measure=m_no, hand=hand, lyric=lyric)
                    m_notes.append(note)
                    if "start" in tie_types:
                        open_ties[key] = note
            # 小节拍长：谱面拍号为准；首小节弱起则用实际长度
            m_len = beats_pm
            if m_idx == 0 and 0 < max_end < beats_pm - 1e-6:
                m_len = max_end
            measures.append((m_no, m_notes, m_len))
        parts_data.append(measures)

    # 反复展开（用第一个 part 的反复记号决定顺序，所有 part 同步）
    n_meas = max((len(m) for m in parts_data), default=0)
    order = []
    i, repeat_start, repeated = 0, 0, set()
    while i < n_meas:
        if repeat_marks.get((0, i)) == "forward":
            repeat_start = i
        order.append(i)
        if repeat_marks.get((0, i)) == "backward" and i not in repeated:
            repeated.add(i)
            i = repeat_start
            continue
        i += 1
        if len(order) > n_meas * 4:   # 防死循环
            break

    beat = 0.0
    lyric_line = 0
    prev_lyric_measure = None
    for m_idx in order:
        m_len = parts_data[0][m_idx][2] if parts_data and m_idx < len(parts_data[0]) else score.beats_per_measure
        m_no = parts_data[0][m_idx][0] if parts_data and m_idx < len(parts_data[0]) else m_idx + 1
        score.measure_starts.setdefault(m_no, beat)
        for measures in parts_data:
            if m_idx >= len(measures):
                continue
            _, m_notes, _ = measures[m_idx]
            for n in m_notes:
                nn = Note(pitch=n.pitch, start=beat + n.start, duration=n.duration,
                          track=n.track, velocity=n.velocity, measure=n.measure,
                          hand=n.hand, lyric=n.lyric)
                score.notes.append(nn)
                if n.lyric:
                    if prev_lyric_measure is not None and n.measure != prev_lyric_measure:
                        lyric_line += 1
                    prev_lyric_measure = n.measure
                    score.lyrics.append(Lyric(beat=nn.start, text=n.lyric, line=lyric_line))
        beat += m_len
    return score.finish()


# ---------------------------------------------------------------- MIDI

def _vlq(data, i):
    val = 0
    while True:
        b = data[i]
        i += 1
        val = (val << 7) | (b & 0x7F)
        if not b & 0x80:
            return val, i


def _decode(raw: bytes) -> str:
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def parse_midi(path) -> Score:
    path = Path(path)
    data = path.read_bytes()
    if data[:4] != b"MThd":
        raise ValueError("不是标准 MIDI 文件")
    fmt, n_tracks, division = struct.unpack(">HHH", data[8:14])
    if division & 0x8000:
        raise ValueError("暂不支持 SMPTE 时间格式的 MIDI")
    ppq = division or 480
    score = Score(title=path.stem)
    i = 8 + struct.unpack(">I", data[4:8])[0]
    lyric_line = 0
    for t_idx in range(n_tracks):
        if data[i:i + 4] != b"MTrk":
            break
        length = struct.unpack(">I", data[i + 4:i + 8])[0]
        chunk = data[i + 8:i + 8 + length]
        i += 8 + length
        track = Track(id=len(score.tracks), name=f"轨道{t_idx + 1}", role="accomp")
        score.tracks.append(track)
        tick, j, status = 0, 0, None
        open_notes = {}
        while j < len(chunk):
            delta, j = _vlq(chunk, j)
            tick += delta
            if j >= len(chunk):
                break
            b = chunk[j]
            if b & 0x80:
                status = b
                j += 1
            if status is None:
                break
            kind = status & 0xF0
            if status == 0xFF:
                meta = chunk[j]
                j += 1
                mlen, j = _vlq(chunk, j)
                raw = chunk[j:j + mlen]
                j += mlen
                if meta == 0x51 and mlen == 3:
                    us = int.from_bytes(raw, "big")
                    if us:
                        score.tempo_bpm = 60_000_000 / us
                elif meta == 0x58 and mlen >= 2:
                    score.beats_per_measure = raw[0] * 4.0 / (2 ** raw[1])
                elif meta == 0x03:
                    name = _decode(raw).strip()
                    if name:
                        track.name = name
                elif meta == 0x05:
                    text = _decode(raw).strip()
                    if text:
                        if text in ("/", "\\"):
                            lyric_line += 1
                        else:
                            score.lyrics.append(Lyric(beat=tick / ppq, text=text,
                                                      line=lyric_line))
                status = None
            elif status in (0xF0, 0xF7):
                slen, j = _vlq(chunk, j)
                j += slen
                status = None
            elif kind in (0xC0, 0xD0):
                j += 1
            else:
                d1, d2 = chunk[j], chunk[j + 1]
                j += 2
                if kind == 0x90 and d2 > 0:
                    open_notes.setdefault((status & 0x0F, d1), []).append((tick, d2))
                elif kind in (0x80, 0x90):
                    stack = open_notes.get((status & 0x0F, d1))
                    if stack:
                        start_tick, vel = stack.pop(0)
                        score.notes.append(Note(
                            pitch=d1, start=start_tick / ppq,
                            duration=max((tick - start_tick) / ppq, 0.05),
                            track=track.id, velocity=vel))
        for (chan, pitch), stack in open_notes.items():
            for start_tick, vel in stack:
                score.notes.append(Note(pitch=pitch, start=start_tick / ppq,
                                        duration=0.5, track=track.id, velocity=vel))
    # 小节号按拍号推算
    bpm_measure = score.beats_per_measure or 4.0
    for n in score.notes:
        n.measure = int(n.start // bpm_measure) + 1
    total = score.total_beats
    m = 1
    while (m - 1) * bpm_measure < total:
        score.measure_starts[m] = (m - 1) * bpm_measure
        m += 1
    _guess_midi_roles(score)
    return score.finish()


def _guess_midi_roles(score):
    """MIDI 轨道角色猜测。

    优先级：显式名字（MELODY/RIGHT/LEFT 等）> 人声轨（第一条当旋律）>
    > 钢琴轨按音高中位数分左右手 > 第一条有音轨道当旋律。
    注意 POP909 的伴奏轨就叫 "PIANO"（整名恰好 piano），保持伴奏；
    "[Piano] (a)" 这类带后缀的才是钢琴谱表轨，按音高分手。
    否则混声四重唱之类谱子钢琴轨会被全认成伴奏，等弹/弹唱不亮灯。
    """
    notes_by_track = {}
    for n in score.notes:
        notes_by_track.setdefault(n.track, []).append(n)

    def median_pitch(t):
        pitches = sorted(n.pitch for n in notes_by_track.get(t.id, []))
        if not pitches:
            return 0
        mid = len(pitches) // 2
        return pitches[mid] if len(pitches) % 2 else (pitches[mid - 1] + pitches[mid]) / 2

    voice_tracks, piano_tracks = [], []
    for t in score.tracks:
        cnt = len(notes_by_track.get(t.id, []))
        low = t.name.strip().lower()
        if cnt == 0:
            t.role = "off"
        elif any(k in low for k in ("left", "左手")) or low == "left":
            t.role = "left"
        elif any(k in low for k in ("right", "右手")):
            t.role = "right"
        elif any(k in low for k in ("melody", "旋律", "主旋")):
            t.role = "melody"
        elif any(k in low for k in ("voice", "vocal", "choir", "人声", "合唱",
                                    "soprano", "alto", "tenor")):
            voice_tracks.append(t)          # 稍后定：第一条旋律，其余伴奏
        elif "piano" in low or "钢琴" in low:
            if low in ("piano", "钢琴"):
                t.role = "accomp"           # POP909 伴奏轨
            else:
                piano_tracks.append(t)      # 稍后按音高分手
        elif any(k in low for k in ("bass", "低音")):
            t.role = "left"
        elif any(k in low for k in ("treble", "高音")):
            t.role = "right"
        # 其余保持 accomp

    # 人声轨：已有显式旋律时全作伴奏；否则第一条（按轨道序）当旋律
    has_melody = any(t.role == "melody" for t in score.tracks)
    for i, t in enumerate(voice_tracks):
        t.role = "melody" if (i == 0 and not has_melody) else "accomp"

    # 钢琴轨分手：两条时高者右手、低者左手；多条时最高右、最低左、中间伴奏；
    # 只有一条时按中位数（>=中央C 右手，否则左手），等弹双手仍能全弹。
    # 已有显式右/左手时不抢占对应角色。
    if piano_tracks:
        ordered = sorted(piano_tracks, key=median_pitch, reverse=True)
        has_right = any(t.role == "right" for t in score.tracks)
        has_left = any(t.role == "left" for t in score.tracks)
        if len(ordered) == 1:
            t = ordered[0]
            want = "right" if median_pitch(t) >= 60 else "left"
            t.role = want if not (has_right if want == "right" else has_left) else "accomp"
        else:
            for i, t in enumerate(ordered):
                if i == 0 and not has_right:
                    t.role = "right"
                elif i == len(ordered) - 1 and not has_left:
                    t.role = "left"
                else:
                    t.role = "accomp"

    # 兜底：仍无旋律时，第一条有音的伴奏轨当旋律（弹唱模式才有关键音）
    if not any(t.role == "melody" for t in score.tracks):
        for t in score.tracks:
            if t.role == "accomp" and notes_by_track.get(t.id):
                t.role = "melody"
                break


# ---------------------------------------------------------------- LRC / 入口

_LRC_RE = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\](.*)")


def parse_lrc(path, tempo_bpm: float):
    """LRC 时间是秒，按曲谱速度换算成拍（播放变速时歌词随时间轴一起走）。"""
    lyrics = []
    line = 0
    for raw in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        m = _LRC_RE.match(raw.strip())
        if not m:
            continue
        sec = int(m.group(1)) * 60 + float(m.group(2))
        text = m.group(3).strip()
        if text:
            lyrics.append(Lyric(beat=sec * tempo_bpm / 60.0, text=text, line=line))
            line += 1
    return lyrics


def load_score(path) -> Score:
    suffix = Path(path).suffix.lower()
    if suffix in (".musicxml", ".xml", ".mxl"):
        return parse_musicxml(path)
    if suffix in (".mid", ".midi"):
        return parse_midi(path)
    raise ValueError(f"不支持的文件格式：{suffix}")
