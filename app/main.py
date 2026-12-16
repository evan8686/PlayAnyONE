#!/usr/bin/env python3
"""PlayAnyONE — TheONE Sing 导入曲谱亮灯跟弹（Windows）。

Made with LOVE by Evan8686

运行：py main.py        自检：py main.py --self-test
依赖：bleak（连真琴时需要）；无琴可用「模拟模式」点屏幕键盘试流程。
"""
from __future__ import annotations

import json
import queue
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

sys.path.insert(0, str(Path(__file__).parent))

from ble_piano import MockPiano, PianoConnection
from engine import Engine, Settings
from score import HIGH, LOW, load_score, note_name, parse_lrc

ROLE_LABELS = {"旋律": "melody", "右手": "right", "左手": "left",
               "伴奏": "accomp", "不用": "off"}
ROLE_NAMES = {v: k for k, v in ROLE_LABELS.items()}
APP_NAME = "PlayAnyONE"
DEVELOPER_CREDIT = "Made with LOVE by Evan8686"
# 状态文件随软件改名；旧名文件仍可读，保存时写新名（无缝迁移最近打开/位置）
STATE_FILE = Path.home() / ".playanyone.json"
LEGACY_STATE_FILE = Path.home() / ".theone_sing_app.json"
APP_DIR = Path(__file__).parent


class Sink:
    """引擎事件 -> 琴 + 界面状态。"""
    def __init__(self, app):
        self.app = app

    def on_auto_on(self, pitch, velocity):
        self.app.auto_sounding.add(pitch)
        self.app.keyboard_dirty = True
        if self.app.piano:
            self.app.piano.note_on(pitch, velocity)

    def on_auto_off(self, pitch):
        self.app.auto_sounding.discard(pitch)
        self.app.keyboard_dirty = True
        if self.app.piano:
            self.app.piano.note_off(pitch)

    def on_light(self, pitch, on):
        if on:
            self.app.lit.add(pitch)
        else:
            self.app.lit.discard(pitch)
        if self.app.piano:
            self.app.piano.light(pitch, on)
        self.app.keyboard_dirty = True

    def on_lyric(self, idx):
        self.app.lyric_idx = idx
        self.app.lyric_dirty = True

    def on_position(self, beat, measure):
        self.app.position_beat = beat
        self.app.position_measure = measure

    def on_waiting(self, group):
        names = " ".join(note_name(n.pitch) for n in group)
        self.app.set_status(f"等你弹：{names}")

    def on_finish(self):
        self.app.set_status("弹完了 🎉")
        self.app.play_btn.config(text="▶ 播放")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} · TheONE Sing 亮灯跟弹")
        self.geometry("980x720")
        self.minsize(860, 620)
        self.score = None
        self.score_path = None
        self.engine = None
        self.piano = None
        self.connection = None
        self.events = queue.Queue()
        self.lit, self.pressed, self.auto_sounding = set(), set(), set()
        self.lyric_idx = -1
        self.lyric_dirty = True
        self.keyboard_dirty = True
        self.position_beat, self.position_measure = 0.0, 1
        self._last_tick = time.monotonic()
        self.state = self._load_state()
        self._build_ui()
        self.after(30, self._loop)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------------------------------------------------------- 状态文件
    def _load_state(self):
        for path in (STATE_FILE, LEGACY_STATE_FILE):
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
        return {"recent": [], "positions": {}}

    def _save_state(self):
        try:
            STATE_FILE.write_text(json.dumps(self.state, ensure_ascii=False),
                                  encoding="utf-8")
        except Exception:
            pass

    # ---------------------------------------------------------- 界面
    def _build_ui(self):
        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")
        ttk.Button(top, text="打开曲谱", command=self.open_file).pack(side="left")
        ttk.Button(top, text="加载示例", command=self.open_example).pack(side="left", padx=4)
        ttk.Button(top, text="导入 LRC 歌词", command=self.open_lrc).pack(side="left")
        self.recent_btn = ttk.Menubutton(top, text="最近打开")
        self.recent_btn.pack(side="left", padx=4)
        self._refresh_recent_menu()
        self.connect_btn = ttk.Button(top, text="连接琴", command=self.toggle_connect)
        self.connect_btn.pack(side="left", padx=(12, 4))
        self.mock_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="模拟模式（无琴）", variable=self.mock_var,
                        command=self._toggle_mock).pack(side="left")
        self.conn_label = ttk.Label(top, text="未连接", foreground="#b00")
        self.conn_label.pack(side="left", padx=8)

        self.title_label = ttk.Label(self, text="还没打开曲谱", font=("", 14, "bold"))
        self.title_label.pack(pady=(2, 0))
        self.status_label = ttk.Label(self, text="")
        self.status_label.pack()

        # 歌词区
        lyric_frame = ttk.Frame(self, padding=(8, 4))
        lyric_frame.pack(fill="x")
        self.lyric_text = tk.Text(lyric_frame, height=1, font=("", 22, "bold"),
                                  bd=0, bg=self.cget("bg"), wrap="none")
        self.lyric_text.tag_config("cur", foreground="#d00")
        self.lyric_text.tag_config("done", foreground="#888")
        self.lyric_text.config(state="disabled")
        self.lyric_text.pack()
        self.next_lyric_label = ttk.Label(lyric_frame, text="", font=("", 13),
                                          foreground="#666")
        self.next_lyric_label.pack()

        self.info_label = ttk.Label(self, text="", font=("", 12))
        self.info_label.pack(pady=2)

        # 可视键盘
        self.canvas = tk.Canvas(self, height=130, bg="#222", highlightthickness=0)
        self.canvas.pack(fill="x", padx=8)
        self.canvas.bind("<Configure>", lambda e: setattr(self, "keyboard_dirty", True))
        self.canvas.bind("<Button-1>", self._canvas_click)
        self._key_rects = []

        # 模式与选项
        opts = ttk.LabelFrame(self, text="模式与练习选项", padding=8)
        opts.pack(fill="x", padx=8, pady=6)
        self.mode_var = tk.StringVar(value="sing")
        for text, val in (("弹唱（关键音+自动伴奏+歌词）", "sing"),
                          ("等弹练习", "wait"), ("演示", "demo")):
            ttk.Radiobutton(opts, text=text, value=val, variable=self.mode_var,
                            command=self.rebuild_engine).pack(side="left")
        ttk.Separator(opts, orient="vertical").pack(side="left", fill="y", padx=8)
        self.hand_var = tk.StringVar(value="both")
        for text, val in (("双手", "both"), ("右手", "right"), ("左手", "left")):
            ttk.Radiobutton(opts, text=text, value=val, variable=self.hand_var,
                            command=self.rebuild_engine).pack(side="left")
        ttk.Separator(opts, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Label(opts, text="关键音密度").pack(side="left")
        self.density_var = tk.StringVar(value="mid")
        for text, val in (("少", "few"), ("中", "mid"), ("多", "many")):
            ttk.Radiobutton(opts, text=text, value=val, variable=self.density_var,
                            command=self.rebuild_engine).pack(side="left")
        self.accomp_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="自动伴奏", variable=self.accomp_var,
                        command=self.rebuild_engine).pack(side="left", padx=(8, 0))
        self.countin_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="预备拍", variable=self.countin_var,
                        command=self.rebuild_engine).pack(side="left")

        # 播放控制
        ctrl = ttk.Frame(self, padding=(8, 2))
        ctrl.pack(fill="x")
        self.play_btn = ttk.Button(ctrl, text="▶ 播放", command=self.toggle_play)
        self.play_btn.pack(side="left")
        ttk.Button(ctrl, text="⏮ 重来", command=self.restart).pack(side="left", padx=4)
        ttk.Button(ctrl, text="上一小节", command=self.prev_measure).pack(side="left")
        ttk.Label(ctrl, text="  速度").pack(side="left")
        self.speed_var = tk.DoubleVar(value=100)
        ttk.Scale(ctrl, from_=25, to=100, variable=self.speed_var, length=140,
                  command=self._speed_changed).pack(side="left")
        self.speed_label = ttk.Label(ctrl, text="100%")
        self.speed_label.pack(side="left")
        ttk.Label(ctrl, text="  起始小节").pack(side="left")
        self.start_measure_var = tk.IntVar(value=1)
        ttk.Spinbox(ctrl, from_=1, to=999, width=5, textvariable=self.start_measure_var,
                    command=self.rebuild_engine).pack(side="left")
        ttk.Label(ctrl, text="  移调").pack(side="left")
        self.transpose_var = tk.IntVar(value=0)
        ttk.Spinbox(ctrl, from_=-12, to=12, width=4, textvariable=self.transpose_var,
                    command=self.rebuild_engine).pack(side="left")
        self.loop_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(ctrl, text="AB 循环", variable=self.loop_var,
                        command=self.rebuild_engine).pack(side="left", padx=(8, 0))
        self.loop_a_var = tk.IntVar(value=1)
        self.loop_b_var = tk.IntVar(value=4)
        ttk.Spinbox(ctrl, from_=1, to=999, width=4, textvariable=self.loop_a_var,
                    command=self.rebuild_engine).pack(side="left")
        ttk.Label(ctrl, text="-").pack(side="left")
        ttk.Spinbox(ctrl, from_=1, to=999, width=4, textvariable=self.loop_b_var,
                    command=self.rebuild_engine).pack(side="left")

        # 轨道角色
        self.tracks_frame = ttk.LabelFrame(self, text="轨道角色（旋律/左右手/伴奏）",
                                           padding=8)
        self.tracks_frame.pack(fill="x", padx=8, pady=4)
        ttk.Label(self.tracks_frame, text="打开曲谱后在这里指定每条轨道的用途").pack()

        # 底部开发者署名
        ttk.Label(self, text=f"{APP_NAME} · {DEVELOPER_CREDIT}",
                  foreground="#888", font=("", 9)).pack(side="bottom", pady=(2, 6))

    def set_status(self, text):
        self.status_label.config(text=text)

    # ---------------------------------------------------------- 文件
    def open_file(self):
        path = filedialog.askopenfilename(
            title="打开曲谱",
            filetypes=[("曲谱", "*.musicxml *.xml *.mxl *.mid *.midi"),
                       ("所有文件", "*.*")])
        if path:
            self.load_path(path)

    def open_example(self):
        self.load_path(str(APP_DIR / "examples" / "example.musicxml"))

    def load_path(self, path):
        try:
            self.score = load_score(path)
        except Exception as exc:
            messagebox.showerror("打开失败", f"{path}\n{exc}")
            return
        self.score_path = path
        recent = [p for p in self.state.get("recent", []) if p != path]
        self.state["recent"] = [path] + recent[:9]
        saved_measure = self.state.get("positions", {}).get(path, 1)
        self.start_measure_var.set(min(saved_measure, self.score.max_measure))
        self._save_state()
        self._refresh_recent_menu()
        self.title_label.config(
            text=f"{self.score.title} · {self.score.tempo_bpm:.0f} BPM · "
                 f"{self.score.max_measure} 小节")
        self._build_track_rows()
        hint = self.rebuild_engine()
        lyric_note = f"，歌词 {len(self.score.lyrics)} 字/行" if self.score.lyrics else "，无内嵌歌词（可导入 LRC）"
        status = f"已加载 {len(self.score.notes)} 个音{lyric_note}，点 ▶ 播放开始"
        if hint:
            status += f"；{hint}"
        self.set_status(status)

    def open_lrc(self):
        if not self.score:
            messagebox.showinfo("先打开曲谱", "先打开一份曲谱，再导入 LRC 歌词对齐。")
            return
        path = filedialog.askopenfilename(title="导入 LRC 歌词",
                                          filetypes=[("LRC 歌词", "*.lrc")])
        if path:
            self.score.lyrics = parse_lrc(path, self.score.tempo_bpm)
            self.lyric_idx = -1
            self.lyric_dirty = True
            self.set_status(f"已导入 LRC 歌词 {len(self.score.lyrics)} 行")

    def _refresh_recent_menu(self):
        menu = tk.Menu(self.recent_btn, tearoff=0)
        for p in self.state.get("recent", []):
            menu.add_command(label=Path(p).name,
                             command=lambda path=p: self.load_path(path))
        if not self.state.get("recent"):
            menu.add_command(label="（无）", state="disabled")
        self.recent_btn.config(menu=menu)

    def _build_track_rows(self):
        for w in self.tracks_frame.winfo_children():
            w.destroy()
        for track in self.score.tracks:
            row = ttk.Frame(self.tracks_frame)
            row.pack(fill="x")
            ttk.Label(row, text=f"{track.name}（{track.note_count} 音）",
                      width=42).pack(side="left")
            var = tk.StringVar(value=ROLE_NAMES.get(track.role, "伴奏"))
            menu = ttk.OptionMenu(row, var, var.get(), *ROLE_LABELS.keys(),
                                  command=lambda v, t=track: self._role_changed(t, v))
            menu.pack(side="left")

    def _role_changed(self, track, label):
        track.role = ROLE_LABELS[label]
        self.rebuild_engine()

    # ---------------------------------------------------------- 引擎
    def rebuild_engine(self):
        """重建引擎（改模式/角色/选项后调用）。引擎重建后是暂停状态，
        必须重新点播放——状态栏明确提示，免得以为改了没反应/不亮灯。
        返回前奏提示文字（无则空串），供加载时拼进状态。"""
        if not self.score:
            return ""
        if self.piano:
            self.piano.all_lights_off()
        self.lit.clear()
        self.auto_sounding.clear()
        settings = Settings(
            mode=self.mode_var.get(), hand=self.hand_var.get(),
            density=self.density_var.get(), accomp=self.accomp_var.get(),
            speed=self.speed_var.get() / 100.0,
            transpose=self.transpose_var.get(),
            start_measure=max(1, self.start_measure_var.get()),
            loop_enabled=self.loop_var.get(),
            loop_a=max(1, self.loop_a_var.get()),
            loop_b=max(self.loop_a_var.get(), self.loop_b_var.get()),
            count_in=self.countin_var.get())
        self.engine = Engine(self.score, settings, Sink(self))
        self.lyric_idx = -1
        self.lyric_dirty = True
        self.keyboard_dirty = True
        self.play_btn.config(text="▶ 播放")
        hint = self.engine.intro_hint()
        parts = ["设置已更新（已暂停），点 ▶ 播放重新开始"]
        if self.engine.folded_count:
            parts.append(f"{self.engine.folded_count} 个音超出 61 键已移八度")
        if hint:
            parts.append(hint)
        self.set_status("；".join(parts))
        self._update_info()
        return hint

    def toggle_play(self):
        if not self.engine:
            messagebox.showinfo("先打开曲谱", "先打开一份曲谱（或点「加载示例」）。")
            return
        if self.engine.playing:
            self.engine.pause()
            self.play_btn.config(text="▶ 播放")
            self.set_status("已暂停，点 ▶ 播放继续")
        else:
            self.engine.play()
            self.play_btn.config(text="⏸ 暂停")
            hint = self.engine.intro_hint()
            self.set_status(f"播放中；{hint}" if hint else "播放中")

    def restart(self):
        if self.engine:
            self.engine.restart()
            self.play_btn.config(text="▶ 播放")
            self.set_status("已回到开头，点 ▶ 播放开始")

    def prev_measure(self):
        if self.engine:
            self.engine.seek_measure(max(1, self.position_measure - 1))

    def _speed_changed(self, _val):
        self.speed_label.config(text=f"{self.speed_var.get():.0f}%")
        if self.engine:
            self.engine.s.speed = self.speed_var.get() / 100.0

    # ---------------------------------------------------------- 连接
    def toggle_connect(self):
        if self.connection and self.connection.connected:
            self.connection.disconnect()
            self.connection = None
            self.piano = None
            self.conn_label.config(text="未连接", foreground="#b00")
            self.connect_btn.config(text="连接琴")
            return
        self.mock_var.set(False)
        self.connection = PianoConnection(
            on_note=lambda k, p, v: self.events.put(("note", k, p, v)),
            on_status=lambda t, c: self.events.put(("status", t, c)))
        self.piano = self.connection
        self.connection.connect()
        self.connect_btn.config(text="断开")

    def _toggle_mock(self):
        if self.mock_var.get():
            if self.connection:
                self.connection.disconnect()
                self.connection = None
            self.piano = MockPiano()
            self.conn_label.config(text="模拟模式（点屏幕键盘弹）", foreground="#06c")
            self.connect_btn.config(text="连接琴")
        else:
            self.piano = None
            self.conn_label.config(text="未连接", foreground="#b00")

    # ---------------------------------------------------------- 主循环
    def _loop(self):
        now = time.monotonic()
        dt = min(now - self._last_tick, 0.2)
        self._last_tick = now
        while True:
            try:
                ev = self.events.get_nowait()
            except queue.Empty:
                break
            if ev[0] == "note":
                _, kind, pitch, _vel = ev
                if kind == "on":
                    self.pressed.add(pitch)
                    if self.engine:
                        self.engine.press(pitch)
                else:
                    self.pressed.discard(pitch)
                self.keyboard_dirty = True
            elif ev[0] == "status":
                _, text, connected = ev
                self.conn_label.config(text=text,
                                       foreground="#080" if connected else "#b00")
                if not connected and self.connection and not self.connection.connected:
                    self.connect_btn.config(text="连接琴")
        if self.engine and self.engine.playing:
            self.engine.tick(dt)
            self._update_info()
            # 键盘只在亮灯/发声/按键状态变化时重绘（Sink 与按键事件置脏标记），
            # 不再每帧全量重画 61 键
        if self.lyric_dirty:
            self._draw_lyrics()
            self.lyric_dirty = False
        if self.keyboard_dirty:
            self._draw_keyboard()
            self.keyboard_dirty = False
        self.after(30, self._loop)

    def _update_info(self):
        if not self.engine:
            return
        eng = self.engine
        if eng.position < eng.start_beat:
            remain = int(eng.start_beat - eng.position) + 1
            text = f"预备拍… {remain}"
        else:
            text = f"第 {self.position_measure} 小节"
            if (eng.first_user_beat is not None
                    and eng.position < eng.first_user_beat - eng.s.light_lead_beats):
                remain = (eng.first_user_beat - eng.position) / \
                    max(self.score.beats_per_measure, 1e-6)
                text += (f" · 前奏自动伴奏中，约 {remain:.0f} 小节后"
                         f"（第 {eng.first_user_measure} 小节）开始亮灯")
            group = eng.current_group
            if group:
                names = []
                for n in group:
                    hand = {"right": "右", "left": "左", "melody": "旋"}.get(n.hand, "")
                    names.append(f"{note_name(n.pitch)}{'(' + hand + ')' if hand else ''}"
                                 f"{'*' if n.folded else ''}")
                label = "关键音" if self.mode_var.get() == "sing" else "要弹"
                text += f" · {label}：{' '.join(names)}"
            if eng.waiting_group:
                text += " · 等你弹…"
        self.info_label.config(text=text)

    def _draw_lyrics(self):
        self.lyric_text.config(state="normal")
        self.lyric_text.delete("1.0", "end")
        if not self.score or not self.score.lyrics:
            self.lyric_text.insert("end", "（无歌词）")
            self.next_lyric_label.config(text="")
            self.lyric_text.config(state="disabled")
            return
        lyrics = self.score.lyrics
        idx = max(self.lyric_idx, 0)
        cur_line = lyrics[idx].line if lyrics else 0
        for i, ly in enumerate(lyrics):
            if ly.line != cur_line:
                continue
            tag = "cur" if i == self.lyric_idx else ("done" if i < self.lyric_idx else "")
            self.lyric_text.insert("end", ly.text, tag)
        next_text = "".join(ly.text for ly in lyrics if ly.line == cur_line + 1)
        self.next_lyric_label.config(text=next_text)
        self.lyric_text.config(state="disabled")

    # ---------------------------------------------------------- 可视键盘
    def _draw_keyboard(self):
        c = self.canvas
        c.delete("all")
        w = max(c.winfo_width(), 600)
        h = 130
        whites = [p for p in range(LOW, HIGH + 1) if p % 12 not in (1, 3, 6, 8, 10)]
        ww = w / len(whites)
        self._key_rects = []
        for i, p in enumerate(whites):
            x0, x1 = i * ww, (i + 1) * ww
            color = "#fff"
            if p in self.lit:
                color = "#f66"
            if p in self.auto_sounding:
                color = "#9d9"
            if p in self.pressed:
                color = "#69f"
            c.create_rectangle(x0, 0, x1, h, fill=color, outline="#999")
            self._key_rects.append((x0, 0, x1, h, p, False))
        white_index = {p: i for i, p in enumerate(whites)}
        for p in range(LOW, HIGH + 1):
            if p % 12 in (1, 3, 6, 8, 10):
                left_white = white_index[p - 1]
                x0 = (left_white + 1) * ww - ww * 0.32
                x1 = (left_white + 1) * ww + ww * 0.32
                color = "#111"
                if p in self.lit:
                    color = "#c00"
                if p in self.auto_sounding:
                    color = "#060"
                if p in self.pressed:
                    color = "#00c"
                c.create_rectangle(x0, 0, x1, h * 0.62, fill=color, outline="#000")
                self._key_rects.append((x0, 0, x1, h * 0.62, p, True))

    def _canvas_click(self, event):
        # 黑键优先
        for x0, y0, x1, y1, pitch, is_black in sorted(
                self._key_rects, key=lambda r: not r[5]):
            if x0 <= event.x <= x1 and y0 <= event.y <= y1:
                self.pressed.add(pitch)
                self.keyboard_dirty = True
                if self.engine:
                    self.engine.press(pitch)
                self.after(250, lambda p=pitch: (
                    self.pressed.discard(p), setattr(self, "keyboard_dirty", True)))
                return

    def _on_close(self):
        if self.score_path:
            self.state.setdefault("positions", {})[self.score_path] = \
                self.position_measure
            self._save_state()
        if self.piano:
            try:
                self.piano.all_lights_off()
            except Exception:
                pass
        if self.connection:
            self.connection.disconnect()
        self.destroy()


def main():
    if "--self-test" in sys.argv:
        import self_test
        return self_test.main()
    App().mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
