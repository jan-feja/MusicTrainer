# Transcription in the app: notes and tabs from the stems

Follow-up to `docs/transcription-and-sections.md` on the branch `experiment/transcription-and-sections` ("the earlier report" below), which compared Basic Pitch and YourMT3+ but put nothing into the app. This page picks the methods for the app, with the focus on guitar, measures them, and describes what was built. Scripts: [../experiments/transcription_methods/](../experiments/transcription_methods/); numbers: [../experiments/results/transcription_methods.json](../experiments/results/transcription_methods.json).

> **Status (5 December 2026):** in the app (uncommitted on `main`): Guitab and Basic Pitch run on the stems, MuScriptor is built in as an option but not measured (its weights are gated: it needs your Hugging Face login).

## Summary

| Stem | Method in the app | Why |
|---|---|---|
| Guitar | **Guitab** (default), Basic Pitch, MuScriptor | Guitab: the only open model that hears **strings and frets**; on real electric guitar it finds more notes (0.82 vs 0.71 note F) and puts more of them on the right string (64 % vs 42 %) than Basic Pitch with the fingering search |
| Bass | **Basic Pitch** (default), MuScriptor | Guitab is guitar-only; strings and frets from the fingering search (4 strings) |
| Piano, vocals, other | **Basic Pitch** (default), MuScriptor | shown as a piano roll, exported as notation |
| Drums | none | needs a drum transcriber (ADTOF, see Open) |

- **Stems, not the whole song.** Every method does better on the separated stem than on the mix (below). MuScriptor is also offered on the whole song ("MuScriptor (whole song)"), since it was trained on mixes; try both.
- **The separator is now the bottleneck.** Guitab on the perfect guitar track of the synthetic songs: 0.78 note F; on the app's htdemucs_6s guitar stem: 0.50. The better separator on the branch `experiment/guitar-separation` (BS-RoFormer, 4–7 dB cleaner guitar) should raise all of this.
- The tab is a draft to correct by ear: on real band recordings even the best method agrees with a fan-made score on only about a fifth of the notes (rough answer key, below).

## What exists in 2026

| Model | What it does | Weights | In the app |
|---|---|---|---|
| [Guitab](https://github.com/DanieleMorotti/guitab) (D. Morotti, 2026) | guitar audio → notes **with string and fret**; CNN + transformer, 6M parameters (E25); trained on GuitarSet, GAPS, SynthTab and real fingerstyle recordings | public, [Hugging Face](https://huggingface.co/danmor/guitab), **CC BY-NC-SA 4.0**; code MIT | yes, default for guitar |
| [Basic Pitch](https://github.com/spotify/basic-pitch) (Spotify, 2022) | any pitched instrument → notes; 17k parameters | Apache-2.0 | yes |
| [MuScriptor](https://huggingface.co/MuScriptor/muscriptor-medium) (Mirelo / Kyutai, July 2026) | multi-instrument transcription, 36 instrument groups; 100M / 300M / 1.3B | **gated**, CC BY-NC 4.0; code MIT, `pip install muscriptor` | yes, optional |
| [YourMT3+](https://huggingface.co/spaces/mimbres/YourMT3) (2024) | multi-instrument | Apache-2.0; no package (runs from the Space's code) | no: MuScriptor covers the same ground with a package; the earlier report found YourMT3+ falls apart on real rock mixes |
| [Harmonica](https://arxiv.org/abs/2609.04640) (BandLab, Sept 2026) | instrument-agnostic, best published guitar scores | not released (runs as BandLab's service) | no |
| [Riley et al.](https://xavriley.github.io/HighResolutionGuitarTranscription) (ICASSP 2024) | high-resolution guitar transcription | no public inference package | no |
| [TART](https://arxiv.org/html/2510.02597v1), Noise2Fret, Fretting-Transformer (2025–26) | audio or MIDI → tab | no weights | no |

**Published comparison** (Harmonica paper, Table 1: note F with onset and pitch, on solo guitar recordings; GOAT is two-thirds distorted electric guitar):

| Model | GuitarSet | EGDB (electric) | GOAT (mostly distorted) |
|---|---|---|---|
| Basic Pitch | 0.78 | 0.72 | 0.55 |
| MuScriptor (300M) | 0.81 | 0.79 | 0.71 |
| YourMT3+ | 0.89 | 0.83 | 0.68 |
| Harmonica (not released) | 0.91 | 0.88 | 0.75 |

Guitab reports pitch F 0.85 on EGDB clean and 0.79 through amps (its own numbers, not in that table). No published test covers the app's case: one guitar stem separated from a band mix. Hence the measurements below.

## Measurements

The app's own code ran in every test (the backend modules, imported by the scripts). Two checks first: the vendored Guitab network gives the published ONNX export's probabilities to within 1.4e-6 ([check_guitab_onnx.py](../experiments/transcription_methods/check_guitab_onnx.py)); the Basic Pitch port gives the original package's notes (the same note counts on three songs, the same scores on the real recordings; [check_basic_pitch.py](../experiments/transcription_methods/check_basic_pitch.py)).

**Metrics:** note F = right pitch, onset within 50 ms (offsets ignored); tab F = the string right too; right string = share of the matched notes on the annotated string. Basic Pitch gets its strings from the app's fingering search (`+ search`).

### Real electric guitar, unseen by both models
[IDMT-SMT-Guitar](https://zenodo.org/records/7544110) datasets 2 and 3: 218 recordings, three electric guitars, direct input, every note's string annotated.

| Method | Note F | Tab F | Right string | Seconds per audio second (CPU) |
|---|---|---|---|---|
| **Guitab E25** (the app's) | **0.82** | **0.51** | **64 %** | 0.06 |
| Guitab E19 (24M parameters) | 0.80 | 0.49 | 62 % | 0.09 |
| Guitab notes, strings from the fingering search | 0.82 | 0.38 | 45 % | – |
| Basic Pitch + fingering search | 0.71 | 0.30 | 42 % | 0.02 |

Guitab wins on licks (0.84 vs 0.72 note F) and pieces (0.88 vs 0.82); on chromatic scales up one string (18 recordings, a worst case for any fingering rule) Basic Pitch finds slightly more notes (0.73 vs 0.67), Guitab still more strings (60 % vs 32 %). The larger E19 is no better: E25 stays the default.

### Band songs: the guitar stem the app separates
The 28 synthetic score songs (26 with guitar; clean and distorted guitars rendered with a SoundFont, exact notes). Inputs: the htdemucs_6s guitar stem (what the app makes on a CPU), the true guitar track (perfect separation), the whole mix.

| Method | htdemucs_6s guitar stem | true guitar track | whole mix |
|---|---|---|---|
| **Guitab** | **0.50** (P 0.56, R 0.47) | **0.78** | 0.49 |
| Basic Pitch | 0.49 (P 0.56, R 0.47) | 0.67 | 0.34 |
| for reference, YourMT3+ (earlier report) | – | 0.47 | 0.45 |

On the separated stem the two are even: Demucs's errors dominate. With a clean track Guitab is 11 points ahead. On the whole mix Guitab holds up surprisingly well (it hears more of the guitar, R 0.63, but also other instruments, P 0.44); Basic Pitch does not.

### Real band recordings (rough)
Three YouTube recordings whose fan-made Lakh MIDI file aligned well (as in the earlier report); one has no guitar part, so two songs (Blackened, Girls & Boys). Onset within 100 ms, exact pitch / pitch class (octaves forgiven). The answer key is rough (arrangements differ, ~45 ms alignment error): compare the rows, not the absolute values.

| Method | htdemucs_6s guitar stem | whole mix |
|---|---|---|
| **Guitab** | **0.18 / 0.24** | 0.16 / 0.23 |
| Basic Pitch | 0.14 / 0.20 | 0.14 / 0.19 |

### GuitarSet (not independent)
Guitarist 05, 60 excerpts: Guitab 0.92 note F and 97 % right strings, Basic Pitch 0.81 and 49 % (with the search). Guitab's own GuitarSet test split gives 0.84 string+fret F, so guitarist 05 was most likely in its training data; Basic Pitch was trained on GuitarSet too. Shown for completeness only.

### Speed
On the laptop CPU, a 4-minute song: Guitab ~15 s, Basic Pitch ~5 s, plus decoding and starting the worker (~10 s). In the app, Cliffs of Dover (4:10) took 43 s with Guitab including its first 25 MB weight download, 27 s with Basic Pitch, while another job used the CPU. MuScriptor is far heavier (300M parameters for the default "medium", autoregressive): expect minutes on a CPU; on a GPU set `MUSIC_TRAINER_TRANSCRIPTION_DEVICE=cuda` (needs a CUDA build of PyTorch in the backend's environment).

## In the app

**Use it:** open a song once its stems are separated, switch **Tab** on (the row under Stems), pick the stem and the method. The first time, the stem is transcribed on the server (seconds for Guitab and Basic Pitch); the result is kept with the song and shared by everyone who has it. The tab lane appears under the timeline (also with the stems off): one line per string with the fret numbers, a bar as long as each note rings, the notes playing now lit; it zooms and scrolls with the timeline, and loops and the playhead run through it. Zoomed out it shows only where the notes are ("Zoom in to read every fret"; numbers that would overlap are left out). Bass gets a 4-string tab, other stems a piano roll. Fainter notes are the ones the model was less sure of. **Guitar Pro** and **MIDI** download the transcription with its bars on your beat grid (your ½× / 2× and bar-start fixes included): the .gp5 opens in Guitar Pro, TuxGuitar and MuseScore; the MIDI keeps the recording's timing (a tempo change on every beat), so it lines up with the audio in a DAW. **Again** transcribes once more (needs an account). The last method chosen per instrument is remembered in the browser.

**Pipeline** (backend `services/transcription_worker.py`, in its own process like the stem separation):
1. The stem is decoded to mono (MuScriptor "whole song": the video's audio).
2. **Tuning:** measured with librosa; a recording more than 5 cents off A440 is resampled to A440 first and the notes' times scaled back. The earlier report found a quarter-tone-off recording loses up to 3/4 of its notes without this. The tab controls show "recording N cents sharp/flat".
3. The method finds the notes. Guitab: strings and frets from the network ([services/guitab.py](../backend/src/music_trainer/services/guitab.py), a trimmed copy of its MIT code; weights from Hugging Face, pinned revision and checksum). Basic Pitch: its ONNX network on onnxruntime with a port of its note decoding ([services/basic_pitch.py](../backend/src/music_trainer/services/basic_pitch.py); the `basic-pitch` package would install TensorFlow, which pins numpy < 2). MuScriptor: the `muscriptor` package, restricted to the stem's instrument groups (guitar stem: acoustic, clean electric, distorted electric guitar); on the whole song unrestricted, keeping the notes of the stem's groups.
4. Guitar and bass notes without strings get them from the fingering search ([services/tablature.py](../backend/src/music_trainer/services/tablature.py), from the earlier experiments): chords no hand can play first lose the fewest notes, then a Viterbi search picks positions by stretch, height and hand movement.
5. Stored as `data/library/<video>/transcriptions/<stem>.<method>.json`; separating the song again deletes them (they were made from the old stems).

Export ([services/notation.py](../backend/src/music_trainer/services/notation.py)): onsets snap to sixteenths or triplets per beat on the user's grid, bars follow the grid's bar starts, Guitar Pro 5 with pyguitarpro; from the earlier report's notation experiment (87–100 % of correctly found notes at the exact score position).

**API:** `GET /api/library/{id}/transcriptions` (methods and results), `GET|POST /api/library/{id}/transcriptions/{stem}/{method}` (state / start; `?force=true` again, account needed), `POST .../{stem}/{method}/export?format=gp5|midi` with the user's grid fixes as the body.

**Settings:** `MUSIC_TRAINER_TRANSCRIPTION_DEVICE` (`cpu` or `cuda`), `MUSIC_TRAINER_MUSCRIPTOR_MODEL` (`small`, `medium`, `large`).

### MuScriptor (optional)
1. Installed in the backend's environment (`pip install muscriptor`, or `pip install -e ".[muscriptor]"`).
2. Accept the licence at [huggingface.co/MuScriptor/muscriptor-medium](https://huggingface.co/MuScriptor/muscriptor-medium) with a free Hugging Face account (access is granted at once; for `small` / `large` accept those pages too).
3. Log in on the computer running the server: `hf auth login` (or set `HF_TOKEN` in the server's environment), then restart the server.

Until then the method list shows it as "not set up", with these steps in the tooltip. The weights (~1.2 GB for medium) are downloaded into `data/models/huggingface` on first use.

## Licences
Guitab's weights are **CC BY-NC-SA 4.0** and MuScriptor's **CC BY-NC 4.0**: non-commercial use only, which suits this personal/university project but not a commercial app; Basic Pitch (Apache-2.0) is the permissive fallback. The vendored code (Guitab's inference, MIT; Basic Pitch's decoding, Apache-2.0) keeps its attribution in the module docstrings.

## Open
- **Better guitar stems:** merge BS-RoFormer SW (branch `experiment/guitar-separation`; GPU) and the guitar split into parts. Guitab gets 0.78 from a clean guitar track against 0.50 from htdemucs_6s, and the split gives one tab per guitar (centre / sides, acoustic / electric), which the tab lane already offers (`guitar_*` stems are transcribed as guitar).
- **Test MuScriptor** once it is set up: on the same sets (`bench_transcription.py` takes new methods easily); the published numbers put it above Basic Pitch on electric and distorted guitar.
- **Other tunings:** Guitab knows standard tuning only. Songs tuned half a step down (common in rock and blues) could be pitch-shifted up a semitone before transcribing and the tab labelled E♭ (the tuning correction already resamples).
- **Drums:** ADTOF (CC BY-NC-SA) found 95 % of the drum hits on the synthetic songs in the earlier report.
- **Notation view:** an alphaTab view of the exported Guitar Pro file, synced to the player through the beat grid, would show rhythm properly; the lane shows notes in time.
- **Editing:** correcting wrong notes in the lane.

## Reproduce
```
bench_transcription.py <backend/src> <MT_DATA> <weights dir> <cache dir> run   # IDMT, GuitarSet, score songs
bench_transcription.py <backend/src> <MT_DATA> <weights dir> <cache dir> report
bench_real.py <backend/src> <MT_DATA> <weights dir> <out.json>                  # the real recordings
```
`<weights dir>` holds `guitab_e25.safetensors`, `guitab_e19.safetensors` (Hugging Face `danmor/guitab`) and Basic Pitch's `nmp.onnx`. The data (`score_stems`, `transcription/stems`, `guitarset`, `idmt`, `lakh`, `songs`) is the earlier experiments' `MT_DATA`.
