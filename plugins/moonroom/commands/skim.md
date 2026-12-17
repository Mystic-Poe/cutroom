---
description: Skim a project folder into a shot index, propose storyboard options, then export rough cuts and HyperFrames compositions
argument-hint: "[folder] [brief, e.g. \"60s vertical, funny first\"] | again <brief> | search <query> | export <option> [format]"
allowed-tools: Bash(moonroom-skim:*), Bash(ffprobe:*), Bash(ls:*), Read, Write
---

You are running the moonroom skim pipeline. Tools: `moonroom-skim` (run `moonroom-skim -h`). Everything it writes lives in `<project>/skim/`; source media is read-only. Be terse and technical.

Parse `$ARGUMENTS`:
- `search <query>` → `moonroom-skim search "<query>"` (add `--kind b-roll|funny|…` if implied), show the hits, stop.
- `export <option> [format]` → steps 6–7 only.
- `again <brief>` → skip to step 4 with the new brief, reusing the index.
- otherwise: an optional folder (default: cwd) and an optional brief. Run everything below.

1. **Scan.** `moonroom-skim -C <folder> scan`. Report clips/shots/kept, VFR warnings, unmatched notes, missing transcripts. If `skim/config.json` doesn't exist, run `init` first and mention the thresholds can be tuned there.
2. **Describe.** `moonroom-skim -C <folder> describe` (Ollama backend from config).
   - If Ollama isn't reachable or the model isn't pulled, say which (`ollama pull <model>`) and fall back to `--backend sheets`: Read each sheet in `skim/sheets/` (cells are labelled `n: shot_id`), write `skim/describe_in.json` as `{shot_id: {"looks": "...", "kind": [...]}}` with one line per shot (shot size, subject, action, light, camera move, mood), then `describe --import skim/describe_in.json`.
2b. **Emotion.** `moonroom-skim -C <folder> emotion` (auto: local models if installed, else Claude). It measures tone on the CPU for every transcript line (pitch/loudness swing → flat / normal / animated), runs the voice/face models when present, and writes `skim/emotion_todo.json` with what's left for you:
   - **words**: read each line's text and label it (angry, annoyed, amused, excited, sad, surprised, neutral, …);
   - **face**: if `face_needed`, look at that shot on the contact sheets and label the expression;
   - **voice**: you can't hear audio, but `delivery` is a measured description relative to this speaker's usual voice (pitch direction, pauses, pace, tension, shakiness). Fill `voice` only when `delivery` and context make it clear, and only if `voice_model` is empty;
   - **tone**: your overall call for how the line lands, using words + delivery + face together (e.g. sarcastic, excited, annoyed, deadpan, sincere). Always fill it. These labels train the personal voice model.
   Write `skim/emotion_in.json` as `{segment_key: {"words": "...", "tone": "...", "face": "...", "voice": "...", "note": "..."}}` and run `emotion --import skim/emotion_in.json`. The tool fuses the readings: agreement → solid tag; positive vs negative, or positive words with flat delivery → `possible-sarcasm`; flat with nothing else → `deadpan`. Once ~30+ lines are labelled (across projects), run `moonroom-skim learn` and report its cross-validated accuracy against chance; after that, `emotion` uses the personal model for voice automatically.
3. **Read the index.** Read `skim/index.json`. Work from text (`looks`, `said`, `notes`, `audio`, `kind`, `emotion`, `score`, `quality`). Treat `possible-sarcasm` as a hint to verify against context, not a fact. Don't open stills unless a decision really needs eyes on a frame.
4. **Story pass.** Write `skim/options.json` with 2–3 options that differ in structure, not just order. Defaults if no brief: **A Cold open** (strongest moment first), **B In order**, **C Short** (≤60 s, `"format": "9:16"`). Schema:
   ```json
   {"options": [{"id": "A", "title": "Cold open", "brief": "one line", "format": "16:9",
     "beats": [
       {"shot": "<shot_id>", "why": "one line", "text": "optional on-screen text",
        "broll": [{"shot": "<shot_id>", "at": 1.0, "dur": 2.0}]},
       {"clip": "<clip_id>", "in": 12.4, "out": 18.9, "why": "trim inside a take"}
     ]}]}
   ```
   Rules: every beat earns its place in its `why`; b-roll goes under talking beats, cut on the meaning of what's said; laughs, noted moments and tone mismatches (sarcasm, deadpan) get priority; briefs like "tension then release" map onto emotion tags; never use a shot whose `quality.keep` is false unless nothing else covers it (say so). Trim talking beats to whole sentences using the transcript times.
5. **Storyboard.** `moonroom-skim -C <folder> storyboard`, then give the path to `skim/storyboard.html` and a 2-line comparison of the options. Ask which to export, or what to change. Stop here and wait.
6. **Export.** For each chosen option: `moonroom-skim cut <id>` (rough MP4, conformed to the export fps) and `moonroom-skim hyperframes <id>` (composition with assets symlinked). Pass `--format` if asked for another aspect ratio. Outputs are never overwritten: if one exists, ask before renaming the old one.
7. **Hand-off.** Give the paths and the next commands: `npx hyperframes lint`, `npx hyperframes preview`, `npx hyperframes render … --output …`. Remind once that motion and sound need a real watch-through.
