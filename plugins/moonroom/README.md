# moonroom

The skim and storyboard engine behind Gabriel Moon content. It's cutroom's sibling for the PC (Linux / Omarchy), with no Resolve and no beginner layer.

Point it at a project folder of footage, audio and notes. It gives back:

1. **`skim/index.json`**: every shot with in/out, stills, quality, what's said, audio events (silence, loudness spikes, laughter), your notes, and a one-line description of what it looks like.
2. **`skim/storyboard.html`**: 2–3 edit options side by side, each beat with a still, the line, its b-roll and a reason.
3. **Exports for the option you pick:**
   - a rough MP4 (`skim/out/`), conformed to one frame rate;
   - a HyperFrames composition (`skim/hyperframes/<id>/index.html`) to finish, preview and render.

## Install

```
/plugin marketplace add Mystic-Poe/cutroom
/plugin install moonroom@cutroom --scope user
```

Requirements:
- `ffmpeg`, `python3` (3.11+), `node` 22+.
- Optional, in a venv (point `MOONROOM_PYTHON` at its python):
  - `pip install opencv-python-headless numpy`: quality scores and contact sheets;
  - `pip install faster-whisper`: transcripts when there's no `.srt`/`.json` sidecar;
  - `pip install funasr hsemotion`: voice and face emotion models (optional; Claude covers both otherwise);
  - `pip install opensmile praat-parselmouth scikit-learn`: voice measurements for Claude, and the personal voice model.
- Optional: Ollama with a vision model for shot descriptions on your GPU. Set it in `skim/config.json`; on an 8GB card use `qwen2.5vl:3b` (fast) or `moondream`. The default `qwen2.5vl:7b` is a tight fit.

## Use

| | |
|---|---|
| `/skim` | whole flow in the current folder: scan → describe → story pass → storyboard, then waits for your pick |
| `/skim ~/Videos/crows "60s vertical, funny first"` | another folder, with a brief |
| `/skim again "slower, more b-roll"` | new options from the same index |
| `/skim search golden light` | find shots |
| `/skim export A 9:16` | rough cut + HyperFrames for option A |
| `moonroom-skim learn` | train your personal voice-tone model from labelled lines |
| `/what-happened [symptom]` | replay of tool calls from the activity log |

Or drive it directly: `moonroom-skim -C <folder> scan|describe|search|storyboard|cut|hyperframes|status`.

## Project folder

```
<project>/
  raw/  clips/  (or media at the top level)   read-only
  notes/*.md                                  "talk.mp4 @ 1:23 good bit" or "14:32 crow landed" (matched by recording time)
  skim/                                       everything moonroom writes
    config.json  index.json  options.json  storyboard.html
    stills/  sheets/  out/  hyperframes/
```

Transcript sidecars (`talk.srt`, `talk.json` with `segments`) next to a clip or in `skim/transcripts/` are used before Whisper.

## Emotion layer
`moonroom-skim emotion` tags every transcript line, then rolls the tags up to shots so you can search them (`/skim search sarcasm`, `--kind angry`).

Three readings per line:
- **Words:** Claude, always.
- **Face:** the HSEmotion model if installed, else Claude from the contact sheets.
- **Voice:** emotion2vec+ if installed (`pip install funasr`). Without it, CPU prosody stands in: pitch and loudness swing give flat, normal or animated delivery.

Agreeing readings make a solid tag. A positive reading against a negative one, or positive words in a flat delivery, gets flagged `possible-sarcasm`. Flat delivery with nothing else gets `deadpan`. Treat these as hints. Emotion models do much better on acted lab audio than on real footage, so the cross-check matters more than any single label.

**Voice features (Claude can't hear, but it can read).**
- [openSMILE](https://audeering.github.io/opensmile-python/) eGeMAPS gives 88 standard voice measurements per line, and Parselmouth (Praat) gives the pitch contour and pauses.
- Each line gets a `delivery` summary relative to the speaker's usual voice, e.g. "pitch falls 4.1 st across the line; 1.2 s pause before; slow/drawn out; tense/strained". Claude labels from that.
- Install: `pip install opensmile praat-parselmouth`. Without them, a built-in pitch and pause tracker stands in.

**Your personal voice model.**
- Every line labelled with a `tone` is appended to `~/.moonroom/voice_labels.jsonl` (private, mode 0600) with its measurements.
- `moonroom-skim learn` fits a small classifier per speaker and reports its cross-validated accuracy against chance. It needs about 30 lines and 2+ tones with 5 each; `pip install scikit-learn`.
- The model is saved as plain numbers (`~/.moonroom/voice-models/me.json`), not a pickle, so loading it can't run code.
- From then on, `emotion` uses it for the voice reading. It never overwrites a label you or Claude gave, and it only replaces the generic emotion2vec reading once its accuracy reaches 0.6.
- It learns *your* sarcasm, not an actor's. Same loop as the crow project: measure the sound, attach what was happening, let it build up.

So it all works with Claude alone, and the models are a bonus on machines that can run them. emotion2vec+ base and HSEmotion both fit easily on an 8GB card.

## Vision backends
- **ollama** (default): local VLM on your GPU. Each kept shot's middle still goes to `POST /api/generate`; nothing leaves the machine.
- **sheets**: tiles 12 labelled stills per image for Claude to read, for when Ollama is down or you're on a weaker machine. `describe --import` takes the results.

## Guarantees
- Source media is only read. Every output is a new file under `skim/`, and `cut`/`hyperframes` refuse to overwrite.
- No network, except the local Ollama URL you configure.
- Activity log in `~/.moonroom/activity.jsonl`, kept 30 days, secrets stripped, mode 0600.

## Tests
`npm test` runs the node log tests plus the end-to-end Python tests. The Python tests generate footage with ffmpeg, so they need it installed. They include a fake Ollama server.

Roadmap: [`claude-vault/specs/2026-12-17-moonroom-design.md`](../../claude-vault/specs/2026-12-17-moonroom-design.md).
