"""PlayAnyONE 跟弹引擎：一条可冻结的时间轴，三种模式共用。

- 弹唱模式：只在关键音处冻结等用户按下，之间自动伴奏按节拍播放
- 等弹练习：每个用户音组都冻结等按对，另一只手可自动伴奏
- 演示模式：不冻结，全部自动演奏 + 灯光跟随

引擎不碰蓝牙和界面，通过回调把事件发出去，方便无头自检：
  on_auto_on(pitch, velocity) / on_auto_off(pitch)
  on_light(pitch, on_bool)
  on_lyric(index) / on_position(beat, measure) / on_waiting(notes) / on_finish()
用户按键从 press(pitch) 喂进来。
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field

from score import Score, fold_pitch

EPS = 1e-6


@dataclass
class Settings:
    mode: str = "sing"          # sing / wait / demo
    hand: str = "both"          # right / left / both（等弹模式）
    density: str = "mid"        # few / mid / many（弹唱关键音密度）
    accomp: bool = True         # 另一只手/其余音自动演奏
    speed: float = 1.0          # 0.25 - 1.0
    transpose: int = 0
    start_measure: int = 1
    loop_enabled: bool = False
    loop_a: int = 1             # 小节号（含）
    loop_b: int = 4             # 小节号（含）
    count_in: bool = True
    light_lead_beats: float = 1.0   # 关键音提前多少拍亮灯


@dataclass
class PlayNote:
    pitch: int                  # 已移调/移八度后的音高
    orig_pitch: int
    start: float
    duration: float
    velocity: int
    measure: int
    hand: str                   # right / left / melody / accomp
    folded: bool = False
    user: bool = False          # 是否要用户弹

    @property
    def end(self):
        return self.start + self.duration


def select_key_notes(melody_notes, density: str, beats_per_measure: float):
    """从旋律音里挑关键音，返回被选中的音对象 id 集合。

    few ：每小节只留第一个音（重音）
    mid ：强拍音（整拍）+ 长音 + 乐句首音（休止后第一个）+ 每小节首音
    many：旋律全部
    """
    notes = sorted(melody_notes, key=lambda n: (n.start, -n.pitch))
    if not notes:
        return set()
    if density == "many":
        return {id(n) for n in notes}
    selected = set()
    seen_measure = set()
    prev_end = None
    for n in notes:
        first_in_measure = n.measure not in seen_measure
        seen_measure.add(n.measure)
        if density == "few":
            if first_in_measure:
                selected.add(id(n))
            prev_end = max(prev_end or 0, n.end)
            continue
        # mid：强拍（小节首拍与半小节拍）+ 长音 + 乐句首音
        pos_in_measure = n.start % beats_per_measure if beats_per_measure else 0
        strong_beat = abs(pos_in_measure) < 1e-6 or \
            abs(pos_in_measure - beats_per_measure / 2) < 1e-6
        long_note = n.duration >= 1.5
        phrase_start = prev_end is not None and n.start - prev_end >= 1.0
        if first_in_measure or strong_beat or long_note or phrase_start:
            selected.add(id(n))
        prev_end = max(prev_end or 0, n.end)
    return selected


class Engine:
    def __init__(self, score: Score, settings: Settings, sink):
        self.score = score
        self.s = settings
        self.sink = sink
        self.playing = False
        self.finished = False
        self.position = 0.0
        self.waiting_group = None      # 当前等用户弹的音组 [PlayNote]
        self.remaining = set()         # 该组还没按对的音高
        self.notes: list[PlayNote] = []
        self.groups: list[list[PlayNote]] = []   # 用户音组（按时间）
        # 自动音事件指针：_auto_notes 按 start 预排序，tick 只推进指针，
        # 不再每帧全量遍历全部音符（大谱数千音时差距明显）
        self._auto_notes: list[PlayNote] = []
        self._auto_starts: list[float] = []
        self._auto_on_idx = 0
        self._sounding: dict[int, PlayNote] = {}  # 已发声未关的自动音
        self._folded_count = 0
        self._lyric_beats: list[float] = []
        self._lyrics_source = None  # 缓存对应的 lyrics 列表对象
        self._lit = set()
        self._lyric_idx = -1
        self._build()

    # ---------------------------------------------------------- 构建
    def _role_of(self, note):
        track = self.score.tracks[note.track]
        return track.role

    def _build(self):
        s = self.s
        start_beat = self.score.measure_starts.get(s.start_measure, 0.0)
        if s.loop_enabled:
            start_beat = self.score.measure_starts.get(s.loop_a, start_beat)
            loop_end_measure = s.loop_b + 1
            self.loop_start = start_beat
            self.loop_end = self.score.measure_starts.get(
                loop_end_measure,
                self.score.measure_starts.get(s.loop_b, 0.0) + self.score.beats_per_measure)
        else:
            self.loop_start = None
            self.loop_end = None
        self.start_beat = start_beat
        self.end_beat = self.loop_end if s.loop_enabled else self.score.total_beats

        melody = [n for n in self.score.notes if self._role_of(n) == "melody"]
        if not melody:  # 没有标旋律的轨道时，右手轨道当旋律
            melody = [n for n in self.score.notes if self._role_of(n) == "right"]
        key_ids = select_key_notes(melody, s.density, self.score.beats_per_measure) \
            if s.mode == "sing" else set()

        for n in self.score.notes:
            if n.start < start_beat - EPS or n.start >= self.end_beat - EPS:
                continue
            role = self._role_of(n)
            if role == "off":
                continue
            hand = n.hand or ("right" if role in ("melody", "right") else
                              "left" if role == "left" else "accomp")
            pitch, folded = fold_pitch(n.pitch, s.transpose)
            pn = PlayNote(pitch=pitch, orig_pitch=n.pitch, start=n.start,
                          duration=n.duration, velocity=n.velocity,
                          measure=n.measure, hand=hand, folded=folded)
            if s.mode == "demo":
                pn.user = False
            elif s.mode == "sing":
                pn.user = id(n) in key_ids
            else:  # wait
                if s.hand == "both":
                    pn.user = role in ("melody", "right", "left")
                elif s.hand == "right":
                    pn.user = role in ("melody", "right")
                else:
                    pn.user = role == "left"
            self.notes.append(pn)
        self.notes.sort(key=lambda n: (n.start, -n.pitch))
        # 自动演奏的音（用户音不自动出声；关伴奏且非演示时一个都不发）
        if s.accomp or s.mode == "demo":
            self._auto_notes = [n for n in self.notes if not n.user]
        self._auto_starts = [n.start for n in self._auto_notes]
        self._folded_count = sum(1 for n in self.notes if n.folded)
        self._lyric_beats = [ly.beat for ly in self.score.lyrics]
        self._lyrics_source = self.score.lyrics

        groups = {}
        for pn in self.notes:
            if pn.user:
                groups.setdefault(round(pn.start, 6), []).append(pn)
        self.groups = [groups[k] for k in sorted(groups)]
        self.position = start_beat - (self.score.beats_per_measure if s.count_in else 0.0)
        self._next_group_idx = 0
        # 前奏提示：第一个用户音组距起始多远（弹唱旋律晚进时前奏不亮灯，
        # 不提示会被误以为坏了，如混声四重唱谱旋律第 16 小节才进）
        self.first_user_beat = self.groups[0][0].start if self.groups else None
        self.first_user_measure = self.groups[0][0].measure if self.groups else None

    def intro_hint(self) -> str:
        """第一个用户音组距起始超过 2 小节时的提示文字，否则空串。"""
        if self.s.mode == "demo":
            return ""
        if self.first_user_beat is None:
            return "当前模式/角色下没有要你弹的音（不会亮灯），请检查轨道角色与模式"
        gap_measures = (self.first_user_beat - self.start_beat) / \
            max(self.score.beats_per_measure, 1e-6)
        if gap_measures > 2:
            who = "旋律" if self.s.mode == "sing" else "要弹的音"
            return (f"前奏约 {gap_measures:.0f} 小节无灯（自动伴奏中），"
                    f"{who}第 {self.first_user_measure} 小节进入")
        return ""

    # ---------------------------------------------------------- 控制
    def play(self):
        if self.finished:
            self.restart()
        self.playing = True

    def pause(self):
        self.playing = False
        self._all_auto_off()

    def restart(self):
        self._all_auto_off()
        self._all_lights_off()
        self._auto_on_idx = 0
        self._lyric_idx = -1
        self.finished = False
        self.waiting_group = None
        self.remaining = set()
        self._next_group_idx = 0
        self.position = self.start_beat - (
            self.score.beats_per_measure if self.s.count_in else 0.0)

    def seek_measure(self, measure: int):
        beat = self.score.measure_starts.get(measure)
        if beat is None:
            return
        self._all_auto_off()
        self._all_lights_off()
        self.position = beat
        self.finished = False
        self.waiting_group = None
        self.remaining = set()
        # 指针跳到第一个未到点的自动音；已开始未结束的记为发声中，
        # 到点时照常发 Note Off（与旧全量遍历行为一致）
        self._auto_on_idx = bisect_left(self._auto_starts, beat - EPS)
        self._sounding = {id(n): n for n in self._auto_notes[:self._auto_on_idx]
                          if n.end >= beat - EPS}
        self._next_group_idx = next(
            (i for i, g in enumerate(self.groups) if g[0].start >= beat - EPS),
            len(self.groups))
        self._lyric_idx = -1
        self._update_lyric()

    # ---------------------------------------------------------- 推进
    def tick(self, dt_seconds: float):
        if not self.playing or self.finished:
            return
        beats = dt_seconds * self.score.tempo_bpm / 60.0 * self.s.speed
        target = self.position + beats

        # 下一个用户音组：到点冻结（演示模式不冻结）
        if self.s.mode != "demo" and self._next_group_idx < len(self.groups):
            group = self.groups[self._next_group_idx]
            g_start = group[0].start
            if target >= g_start - EPS:
                target = max(g_start, self.position)
                self._advance_to(target)
                if self.waiting_group is None:
                    self.waiting_group = group
                    self.remaining = {n.pitch for n in group}
                    for n in group:
                        self._light(n.pitch, True)
                    self.sink.on_waiting(group)
                self.sink.on_position(self.position,
                                      self.score.measure_at(max(self.position, self.start_beat)))
                return
        self._advance_to(target)
        self._light_ahead()
        if self.position >= self.end_beat - EPS:
            if self.s.loop_enabled:
                self.seek_measure(self.s.loop_a)
            else:
                self._finish()
        self.sink.on_position(self.position,
                              self.score.measure_at(max(self.position, self.start_beat)))

    def _advance_to(self, target: float):
        # 自动音的开/关：开音走预排序指针，关音只扫发声中的音，
        # 每帧开销与曲谱总音数无关
        notes = self._auto_notes
        while self._auto_on_idx < len(notes):
            n = notes[self._auto_on_idx]
            if n.start > target + EPS:
                break
            self._auto_on_idx += 1
            if n.start < self.start_beat - EPS:
                continue
            self._sounding[id(n)] = n
            self.sink.on_auto_on(n.pitch, n.velocity)
            if self.s.mode == "demo":
                self._light(n.pitch, True)
        if self._sounding:
            for nid, n in list(self._sounding.items()):
                if n.end <= target + EPS:
                    del self._sounding[nid]
                    self.sink.on_auto_off(n.pitch)
                    if self.s.mode == "demo":
                        self._light(n.pitch, False)
        self.position = target
        self._update_lyric()

    def _light_ahead(self):
        """关键音提前亮灯（弹唱/等弹都适用，给反应时间）。"""
        if self.s.mode == "demo" or self._next_group_idx >= len(self.groups):
            return
        group = self.groups[self._next_group_idx]
        if self.position >= group[0].start - self.s.light_lead_beats:
            for n in group:
                self._light(n.pitch, True)

    def _update_lyric(self):
        if self._lyrics_source is not self.score.lyrics:
            # 歌词被替换（如导入 LRC）：刷新拍点缓存
            self._lyrics_source = self.score.lyrics
            self._lyric_beats = [ly.beat for ly in self.score.lyrics]
        idx = bisect_right(self._lyric_beats, self.position + EPS) - 1
        if idx != self._lyric_idx:
            self._lyric_idx = idx
            self.sink.on_lyric(idx)

    def _finish(self):
        self.finished = True
        self.playing = False
        self._all_auto_off()
        self._all_lights_off()
        self.sink.on_finish()

    # ---------------------------------------------------------- 用户按键
    def press(self, pitch: int) -> bool:
        """用户按下某键。返回是否命中当前等待的音。"""
        # 提前亮灯窗口内也可接受（还没冻结就按对了）
        if self.waiting_group is None and self.s.mode != "demo" \
                and self._next_group_idx < len(self.groups):
            group = self.groups[self._next_group_idx]
            if self.position >= group[0].start - self.s.light_lead_beats \
                    and pitch in {n.pitch for n in group}:
                self.waiting_group = group
                self.remaining = {n.pitch for n in group}
        if self.waiting_group is None:
            return False
        if pitch not in self.remaining:
            return False
        self.remaining.discard(pitch)
        self._light(pitch, False)
        if not self.remaining:
            self.waiting_group = None
            self._next_group_idx += 1
            # 若位置还没到该组时间点（提前按对），快进到该点继续
            group_start = self.groups[self._next_group_idx - 1][0].start
            if self.position < group_start:
                self._advance_to(group_start)
        return True

    # ---------------------------------------------------------- 灯/音工具
    def _light(self, pitch, on):
        if on and pitch not in self._lit:
            self._lit.add(pitch)
            self.sink.on_light(pitch, True)
        elif not on and pitch in self._lit:
            self._lit.discard(pitch)
            self.sink.on_light(pitch, False)

    def _all_lights_off(self):
        for p in list(self._lit):
            self.sink.on_light(p, False)
        self._lit.clear()

    def _all_auto_off(self):
        for n in self._sounding.values():
            self.sink.on_auto_off(n.pitch)
        self._sounding.clear()

    # ---------------------------------------------------------- 查询
    @property
    def current_group(self):
        if self._next_group_idx < len(self.groups):
            return self.groups[self._next_group_idx]
        return None

    @property
    def folded_count(self):
        return self._folded_count
