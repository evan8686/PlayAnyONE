# PlayAnyONE — Don't let your The ONE smart piano gather dust. Play any score you like.

[简体中文](README.md) | English

**PlayAnyONE (light-guided follow-along for third-party scores on the TheONE Sing)** — import your own MusicXML / MIDI scores, connect to your The ONE smart piano over Bluetooth, and let the key lights guide your playing. No sheet-music reading required.

> Unofficial project. Not affiliated with or endorsed by The ONE (theonemusic.com).

> Note: the app interface is currently in Chinese. An English UI is on the roadmap — issues and pull requests are welcome.

## Why this exists

The ONE smart piano's headline feature is light-guided playing, but the official app's song library is limited, and the song you want to play often isn't in it. Meanwhile you may already have third-party scores (MusicXML exported from MuseScore, MIDI files found online) — yet if you don't read sheet music, you can't use them, because the piano won't light up for those scores.

I asked the manufacturer repeatedly to support importing third-party MIDI / MusicXML scores. It never happened. A piano is a musical instrument: playing your own scores with light guidance is no different from playing from a printed sheet you own, and normally raises no copyright issue (you supply the score, you are responsible for its rights). Without import support, the piano easily ends up gathering dust once you get bored of the official library — an awkward spot for owners, given the manufacturer won't build the feature.

So here is **PlayAnyONE**: **you bring the score, it lights the keys.**

## Features

Three modes share one "freezable" timeline:

- **Sing-along mode**: only key/accent notes light up. You play just part of the song while everything else is auto-played aloud, with synchronized lyrics (current line highlighted syllable by syllable, next line previewed). Just like the official app's sing-along: playback pauses at each key note and waits for you — accompaniment and lyrics only move on once you press it. Wrong notes don't advance. Key-note density is adjustable in three levels (default Medium: strong-beat notes + long notes + phrase starts; Low = one accent per bar; High = the full melody).
- **Wait-for-you practice**: every note group lights up and waits until you play it correctly. Chord order doesn't matter; wrong notes don't advance. Switch between right hand / left hand / both, with the other hand auto-accompanying (can be turned off). The Sing's key lights are single-colour, so hands are distinguished by colour on screen.
- **Demo mode**: the whole piece auto-plays with lights following, so you can hear what it sounds like first.

More:

- **Import formats**: MusicXML (.musicxml / .xml / .mxl) and MIDI — anything MuseScore exports works. Lyrics are read automatically from embedded MusicXML lyrics or MIDI lyric events; if a score has no lyrics, you can import an LRC file to align them.
- **Track roles**: assign each track a role (Melody / Right hand / Left hand / Accompaniment / Off). The app guesses from staff and track names (vocal tracks → melody, piano tracks split left/right by pitch); fix it manually if it guesses wrong. Sing-along key notes are picked from the Melody track; if the melody enters late, the intro is accompaniment-only with no lights, and the status bar tells you which bar it enters at.
- **Practice tools**: tempo 25%–100%, start from any bar, A–B bar looping, whole-piece transposition (±12 semitones), notes outside the 61-key range (MIDI 36–96) folded by octave and marked, optional count-in, recent-files list that remembers where you left off in each score.
- **Simulation mode**: no piano handy? Click the on-screen keyboard to try the flow.
- Difficulty comes from the score you choose: import an easy arrangement if you want it simple. The app plays your score faithfully and does not simplify arrangements by itself.

## How to use

1. Turn the piano on and **close the official app on your phone** (or turn off phone Bluetooth) — the piano accepts only one Bluetooth connection, and your computer can't connect while the phone holds it. Keep computer Bluetooth on and the piano nearby.
2. Double-click `app/run.bat` to launch (it installs the single dependency, bleak, automatically). Or manually:

   ```powershell
   cd app
   py -m pip install -r requirements.txt
   py main.py
   ```

3. Click "连接琴" (Connect piano) and wait for the status bar to show connected.
4. Click "加载示例" (Load example) to try the bundled "Twinkle Twinkle Little Star" (with lyrics), or "打开曲谱" (Open score) to pick your own MusicXML / MIDI file. Check the track roles.
5. Pick a mode (Sing-along / Wait / Demo), click "▶ 播放" (Play), and follow the lights. Note: changing mode or track roles pauses the engine — press Play again to restart.

Self-test (no piano needed; verifies parsing / engine / protocol bytes):

```powershell
py main.py --self-test
```

## Requirements

- **OS**: Windows (UI and launcher are written for Windows; the code itself is cross-platform and should run on macOS / Linux, but that is untested).
- **Python**: 3.10 or newer (tick "Add python.exe to PATH" when installing from python.org). The UI uses tkinter from the standard library.
- **Dependencies**: exactly one — [bleak](https://github.com/hbldh/bleak) (needed to connect to a real piano; simulation mode and self-test don't need it). MusicXML / MIDI / LRC parsing is implemented with the Python standard library only.
- **Hardware**: a Bluetooth-capable computer + a The ONE light-up smart piano. Verified on real hardware with the **TheONE Sing 61-key** (connection, key lights, key-press reporting, and auto-accompaniment all work). Other The ONE light-up models (e.g. COLOR) share the same official app and presumably the same protocol, but are **untested** — feedback welcome.
- The piano accepts only one Bluetooth connection at a time: always close the official phone app first.

## How it works

The piano speaks standard **Bluetooth LE MIDI**, so no dedicated driver is needed on the computer — a generic BLE library can connect and exchange MIDI messages in both directions:

- BLE MIDI service `03b80e5a-ede8-4b33-a751-6ce34ec4c700`, I/O characteristic `7772e5db-3868-4112-a1a9-f2669d106bf3` (write without response + notify); each packet is `80 80` header bytes + MIDI data.
- **Key lights** are plain MIDI: Polyphonic Key Pressure on channel 3, `A2 <note-21> <color>` (color 1 = red, 2 = blue; single-colour pianos show both as red). Set color to 0 to turn a light off. Light index = MIDI pitch − 21.
- **Session start** and **all-lights-off** use vendor SysEx: `F0 00 20 2B 69 00 00 55 F7` (session start), `F0 00 20 2B 69 16 02 00 F7` (all lights off).
- **Key presses** come back as standard Note On/Off (with velocity) plus sustain pedal CC64; parsing handles the BLE MIDI timestamp byte before each message and running status.
- **Auto-accompaniment** simply sends accompaniment notes to the piano as ordinary Note On/Off, sounded by the piano's own tone.

Protocol reference: [open-one-piano](https://github.com/vhorvath2010/open-one-piano)'s PROTOCOL.md (verified by its author on the COLOR 61-key), confirmed identical on the Sing 61-key.

Code layout (`app/`):

```
app/
  main.py            UI (tkinter)
  score.py           MusicXML / MIDI / LRC parsing (stdlib only)
  engine.py          Follow-along engine (freezable timeline, key-note selection, all three modes)
  ble_piano.py       Bluetooth protocol layer + mock piano (simulation mode)
  self_test.py       Headless self-test
  requirements.txt   The single dependency: bleak
  run.bat            Double-click launcher (Windows)
  examples/          Example score "Twinkle Twinkle Little Star" (MusicXML + MIDI, with lyrics, public domain)
```

Engine idea: one freezable timeline — auto-accompaniment advances with the beat; when it reaches a note you must play (a key note in sing-along mode, every group in wait mode), the clock freezes and the keys light up; it only resumes once you play correctly, with lyric highlighting freezing and resuming along with it.

## Known limitations

- MusicXML: grand staff, chord notes, ties, pickup measures, and simple repeats are supported; volta brackets, D.S. / D.C. jumps, mid-piece tempo/time-signature changes (only the first is used), and ornaments (skipped) are not. MIDI: SMPTE timing is not supported; mid-piece tempo changes keep only the last value read.
- While frozen waiting for you, already-sounding accompaniment notes keep ringing until playback resumes (the piano tone decays naturally, usually fine); pausing stops auto notes immediately.
- Key-note selection is rule-based (strong beats / long notes / phrase starts); with complex arrangements it may not pick the most comfortable notes — adjust with the density setting or use a simpler arrangement.
- The Sing's lights are single-colour, so hands are distinguished on screen only; no falling-notes animation.
- LRC lyrics highlight per line only (in-score lyrics can highlight per syllable).

## Disclaimer

- This is a personal, unofficial tool, not affiliated with or endorsed by The ONE.
- This project provides no scores. Imported scores are supplied by the user; their copyright belongs to the respective rights holders, and users are responsible for ensuring their use is lawful (e.g. personal practice).
- The Bluetooth protocol is the public BLE MIDI standard plus reverse-engineered vendor messages, used solely for interoperability with your own device. The author is not responsible for any issues arising from use of this software.

## License

[MIT](LICENSE)

---

Made with LOVE by Evan8686
