---
description: Replay this session's tool calls from the moonroom activity log and debug what went wrong
argument-hint: "[symptom | today | everything | failed]"
allowed-tools: Bash(moonroom-activity:*), Bash(ffprobe:*), Bash(ls:*)
---

Run `moonroom-activity` with flags that fit `$ARGUMENTS`: `--all` for "everything" or another folder, `--hours 72` for days, `--failed` for "failed".

Then:
1. Summarise the timeline in a few grouped steps: commands, files written, skim stages, exports. Be technical and terse; no beginner explanations.
2. If `$ARGUMENTS` names a symptom, match it to the log and check the usual suspects:
   - wrong timing or drift in an export: frame-rate mismatch or VFR source (`ffprobe -show_streams`), or an option edited after `skim cut` ran;
   - missing shots in the index: quality filter thresholds in `skim/config.json`, or scene threshold too high;
   - HyperFrames render errors: run `npx hyperframes lint` on the composition, check asset symlinks under `assets/`;
   - empty `looks` fields: the describe stage never ran or the Ollama model is not pulled.
3. If the log doesn't explain it, say so and name the single check that would.
