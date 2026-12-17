---
type: spec
project: cutroom
created: 2026-12-17
status: draft, to be walked through and built live on his Mac
tags: [claude-code, plugin, video-editing, davinci-resolve, skim, storyboard]
depends-on: "[[2026-11-19-calm-shell-design]] (Project 1, shipped); Project 2 Resolve bridge; Project 3 cutting kit (local transcription)"
---
# cutroom: Project 5, Skim (design, r1)

**Skim** finds the good parts in hours of footage, audio and notes, and turns them into a few edit options he can actually look at. Today cutroom only understands what was *said* (transcript → cut list). Skim adds what was *seen* and *felt*: shots, framing, b-roll, laughs, and notes. It ends with ready-made timelines in Resolve, sorted into bins.

It also becomes the documentation pipeline for Poe's own projects. The format is shared, and Poe runs a heavier local version on his PC.

## Goals
- **One command, `/skim`**, turns a video folder into:
  1. a searchable shot index;
  2. a **storyboard** with 2–3 edit options side by side;
  3. after he picks, **timelines imported into Resolve and sorted into bins**, with no manual import.
- Finds what transcripts miss: **b-roll, composition, funny moments, and how they could go together.**
- **Everything stays on his Mac.** No cloud vision API, no new bills. On his Mac, Claude (his existing plan) does the looking.
- Same calm-shell rules: progress in the band, "Your call" at creative decisions, nothing in `raw/` is touched, everything written is new files, all of it logged for `/what-happened`.

## Non-goals (r1)
- Auto-finishing an edit. Skim proposes; he edits.
- Rendering. Nothing renders unless he asks.
- Cloud vision APIs, or any upload of footage beyond what Claude already sees when it reads a file.
- Crow-specific analysis (call detection, UV, pose). That stays in Poe's own build.

## Two tiers, one format
| | His Mac (Claude-only) | Poe's PC (local) |
|---|---|---|
| Seeing shots | Claude reads **contact sheets** (9–16 labelled thumbnails per image) | Local vision-language model describes every kept shot |
| Search by mood | Text search over descriptions | CLIP-style embeddings |
| Story pass | Claude | Claude |
| Cost | His Claude usage (budgeted, see Safety) | Free after setup |

Both write the same `skim/index.json`, so the storyboard, the timeline builder and the Resolve import don't care which tier made it.

## Pipeline
All output goes to `AI-edits/<video>/skim/`. `raw/` is read only. Each step reports through `cutroom-job` so the band shows progress and time left.

| # | Layer | What it does | Tool (r1) |
|---|---|---|---|
| 0 | Frame-rate check | Existing house rule; variable-frame-rate footage gets constant-frame-rate copies first | ffprobe / ffmpeg (have) |
| 1 | Shots | Split each clip into shots | PySceneDetect (content detector) |
| 2 | Quality filter | Drop blurry, dark, blown-out and shaky shots before anything expensive | ffmpeg + OpenCV: Laplacian blur, histogram exposure, frame-diff shake |
| 3 | Transcript | Reuse Project 3's local transcription, with word timestamps | MakeMyClip / local Whisper |
| 4 | Audio events | Laughter, music, loud spikes, long silences | Energy and silence via ffmpeg; laughter detector TBD in session (see Open questions) |
| 5 | Seeing | 2–3 stills per kept shot. Mac: tiled into contact sheets, Claude writes one line per shot (framing, subject, light, movement, mood). PC: local VLM | ffmpeg stills, contact sheets |
| 6 | Notes | Bring in his notes (and Poe's Capture/Spark/Share exports), matched to footage by timestamp | plain text / markdown with times |
| 7 | Index | One record per shot, everything above | `skim/index.json` |
| 8 | Story pass | Claude reads the index (text, not images) and proposes options | Claude |

### Index record (sketch)
```json
{
  "id": "A012_s07",
  "file": "raw/A012.mov",
  "in": "00:03:12:04", "out": "00:03:19:20", "fps": 23.976,
  "quality": { "sharp": 0.91, "exposure": "ok", "shake": "low", "keep": true },
  "looks": "wide, golden hour, subject walks into frame left, slow pan, steady",
  "kind": ["b-roll", "establishing"],
  "said": "…so that's when it clicked.",
  "audio": ["laughter@00:03:15"],
  "notes": ["good moment, use for the open"],
  "score": 0.82
}
```

## Storyboard ("Your call")
- `skim/storyboard.html`, opened locally in his browser. No server, no upload.
- One column per option. Defaults:
  - **A: Cold open.** Start on the strongest moment.
  - **B: In order.**
  - **C: 60-second teaser.**
- Each beat shows a still, the line spoken, the b-roll paired with it, and a one-line *why*.
- In chat, Claude gives the same choice as a **Your call** card: pick one, several, or mix ("A's open, B's middle").
- Nothing is built until he picks.

## Build and import into Resolve
1. **Timelines.** Each chosen option becomes an FCPXML at the footage's frame rate (the existing hand-off), named `Skim – A cold open`, etc. Each clip carries a **marker with its why**.
2. **Import and bins.** Done for him, Resolve open. A new dated folder each run. His existing bins are never touched:
```
Skim – 2026-12-17/
  Options/   A cold open · B in order · C teaser   (timelines)
  Selects/   best shots by score
  B-roll/    grouped by what's in them
  Funny/     laughter hits
  Notes/     clips matched to his notes
```
3. **How it talks to Resolve, in order of preference:**
   - **ResolveMCP** (Resolve 21.1 built-in, *File → Setup AI Assistants*), if it can create folders, import a timeline file and move clips. Check in session.
   - Otherwise one **vetted script shipped in the plugin**, `bin/cutroom-resolve-import`, using Resolve Studio's scripting API: `MediaPool.AddSubFolder`, `MediaPool.ImportTimelineFromFile`, `MediaPool.MoveClips`. Needs *Preferences → System → General → External scripting using: Local*.
4. Resolve edits still follow Project 2: work on new timelines only, and back up the project first.

## Safety and guard changes
- **Trusted import tool.** The guard asks about any custom Resolve script today, and that stays. New rule: `cutroom-resolve-import` is trusted **by exact plugin path** and nothing else. Anything improvised still asks. The guard still never returns `allow`. Trust here means "no extra ask beyond Claude Code's own permissions", and a matching test is added to `tests/guard.test.js`.
- **Usage budget.** On the Mac tier, before seeing shots, Skim estimates how many contact sheets it will read and says so in one line. Above a threshold (default 60 sheets, set in `config.json`), it asks first.
- **No network.** No step makes network calls. The guard's existing "sending files off your Mac" rule keeps covering anything that tries.
- **New files only.** Stills, sheets, index, storyboard and FCPXML all go into `skim/`. ffmpeg always runs with `-n`.

## Setup and doctor
`cutroom-doctor` gains a **Skim** section:
- Python 3 present
- PySceneDetect and OpenCV installed (installs ask first)
- Resolve external scripting set to Local, or ResolveMCP connected
- free space for stills (about 1 GB per hour of footage, worst case)

## Commands and band
- `/skim [folder]` runs the pipeline, then the storyboard, then waits for his pick, then builds and imports.
- `/skim again` re-runs only the story pass with a new brief ("make it funnier", "under 30 seconds").
- **Quick action 2 (Find clips)** searches `skim/index.json` once it exists ("golden light", "laughing", "wide shots of the street"), and falls back to today's behaviour when there's no index.
- New tools in `bin/`: `cutroom-skim` (layers 1–7), `cutroom-sheets` (contact sheets), `cutroom-fcpxml` (options to timelines), `cutroom-resolve-import`.

## Open questions, to answer on his Mac
1. Which Mac: Apple Silicon or Intel, and how much RAM? This decides whether a small local model can ever run on his side.
2. What can ResolveMCP do today: create folders, import timeline files, move clips, add markers?
3. Where MakeMyClip's transcripts land and in what format (word timestamps?).
4. Laughter detection: a small local model, transcript cues, or energy only for r1?
5. Which default options he wants (cold open / in order / teaser), and a default length.
6. How his notes come in: text file per shoot, phone notes, voice memos?
7. Contact-sheet budget per run that feels fine on his plan.

## Build order (live session)
1. `cutroom-skim` layers 1–2 on one short clip; check the shots and filter by eye.
2. Contact sheets plus Claude descriptions; check that they read well.
3. Index and transcript merge.
4. Storyboard HTML from a hand-written brief.
5. FCPXML per option, imported by hand once, to confirm timing and frame rate.
6. Auto-import and bins (ResolveMCP or the vetted script) plus the guard rule and test.
7. `/skim` command, band progress, and quick action 2.
8. Doctor checks and README section.
