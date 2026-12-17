---
type: spec
project: moonroom
created: 2026-12-17
status: phase 1 built (v0.1.0, branch moonroom); later phases planned
tags: [claude-code, plugin, content-engine, skim, storyboard, hyperframes, linux]
related: "[[2026-12-17-skim-design]] (cutroom's Mac/Resolve version of the same idea)"
---
# moonroom: content engine backbone (design, r1)

moonroom is the second plugin in this repo. cutroom stays the friend's calm, Resolve-centred Mac terminal. moonroom is Poe's: Linux (Omarchy), technical voice, no Resolve. It turns raw capture into **storyboards and HyperFrames compositions**, and is meant to be the backbone of the whole Gabriel Moon content engine.

## What it keeps and drops from cutroom
| cutroom | moonroom |
|---|---|
| Editor voice, plain-English rows, Your call cards, band, status line | dropped |
| Guard, undoable moves/Trash | dropped (Poe's own Claude setup covers safety); the skim tool still never writes outside `skim/` and never overwrites |
| Activity log + `/what-happened` | kept, technical wording, `~/.moonroom/` |
| FCPXML → Resolve bins | replaced by storyboard → rough MP4 + HyperFrames composition |
| Claude-only vision (contact sheets) | kept as fallback; **default is a local VLM through Ollama** |

## Shared format with cutroom
`skim/index.json` and `skim/options.json` are the same shape in both plugins, so a project can move between machines: skim on the PC, then build Resolve timelines on the Mac, or the other way round.

## Phases

### Phase 1: Skim → storyboard → exports (built, v0.1.0)
- `moonroom-skim` (Python, stdlib + ffmpeg; opencv / faster-whisper / Ollama optional):
  - `scan`:
    - scene cuts with ffmpeg `scdet`; short shots folded into a neighbour, long takes split;
    - stills;
    - quality: sharpness, exposure, and a movement flag that never drops a shot;
    - silence and loudness spikes (`silencedetect`, `ebur128`), laughter from transcript cues;
    - transcripts from sidecars or faster-whisper;
    - notes, matched by `clip @ m:ss` or by wall clock against `creation_time`;
    - score; incremental rescans by mtime.
  - `describe`: Ollama VLM, or contact sheets for Claude plus `--import`.
  - `search`: weighted keyword search over looks, notes, kind and words.
  - `storyboard`: HTML in the mystic-tech palette.
  - `cut`: one ffmpeg filtergraph with b-roll overlays, conformed fps, any format preset.
  - `hyperframes`: a composition with track 0 for main beats, 1 for b-roll, 2 for captions; assets symlinked.
- `emotion` (added the same day):
  - CPU prosody on each line (pitch and loudness swing → flat / normal / animated, words per second);
  - optional emotion2vec+ voice and HSEmotion face models;
  - a Claude worksheet and `--import` for words and faces;
  - fusion that flags mismatches as `possible-sarcasm` and flat delivery as `deadpan`;
  - tags rolled up to shots and searchable.
  - Works Claude-only; the models are a bonus.
- Voice features and `learn` (added the same day):
  - openSMILE eGeMAPS (88 features) and Parselmouth contours per line, summarised in words relative to the speaker's baseline for Claude;
  - every `tone` label goes into a private training set;
  - `learn` fits a per-speaker logistic regression, stored as plain JSON numbers and reported against chance;
  - `emotion` then uses it for voice. Precedence: your or Claude's label > personal model > generic model (the personal model only overrides the generic one once accuracy ≥ 0.6).
- `/skim` drives scan → describe → emotion → story pass (Claude writes `options.json`) → storyboard → waits → export.
- Tests: end-to-end on generated footage, plus a fake Ollama server.

### Phase 2: Capture inbox
- One inbox folder that every device drops into: Pixel, glasses, chest cam, drone, wireless mics, phone tripod, webcam. Synced over Tailscale or Syncthing.
- Auto-sort into projects by date and place.
- **Multi-mic sync:** align each recording by audio cross-correlation and make one merged track. Keep the per-mic tracks for spatial mixes, and later for locating the crows.
- Capture/Spark/Share export into `notes/` so phone notes land on the right shots.

### Phase 3: Library
- A cross-project index: "every golden-hour alley shot from the last month".
- CLIP-style embeddings on the GPU for search by mood.
- Better audio events: a local laughter/applause classifier, music detection.
- Grading layer: Lab/ΔE2000 stats per shot with `colour-science`, shot-to-shot match flags, skin-tone line check.
- Stock layer: Pexels/Pixabay search for beats with no own b-roll, ranked by the vision model and the grade, license saved next to each clip.
- Meme/reaction layer: pose (MediaPipe), expression and line matched against a self-made, owned reaction library. Avoid studio-owned frames in monetized posts.
- An aesthetic score next to the technical one.

### Phase 4: Gabriel Moon look
- HyperFrames templates in the mystic-tech style: captions driven by transcript word timings, lower thirds, title and end cards, per-business sub-variants.
- Platform presets: TikTok / Shorts 9:16 with safe areas, Substack embeds 16:9, thumbnails from top-scored stills.

### Phase 5: Into the existing pipeline
- Hand finished compositions to the existing Hyperframes short-form pipeline for render and review.
- **Uploading stays manual.** That's a firm rule: automated posting killed reach before. moonroom stops at "rendered and ready".

### Phase 6: Special sensors
- Projects like the crow work: mic-array call localisation, pose and plumage cues, UV channel. These go in as extra layers in `index.json`, not a separate tool.

## Open items
- Pick the default VLM for the card that's actually in the Omarchy box (config field `vision.model`). The default is `qwen2.5vl:7b`.
- Check the generated compositions against `npx hyperframes lint` on the real install, and adjust attribute details if HyperFrames' schema has moved.
- Decide whether the rough MP4 should burn in captions, or leave text to HyperFrames only (current behaviour).
