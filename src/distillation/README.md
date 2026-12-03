# Gemini teacher pilot

This pilot is prepared but has **not** sent any Gemini requests.

## Artifacts

- `data/processed/gemini_pilot_manifest.jsonl`: 100 paired artists, current baseline profile, and available local evidence.
- `data/processed/gemini_pilot_predictions.jsonl`: created only by the explicit API runner.
- `data/processed/gemini_pilot_comparison.jsonl`: per-artist diffs and source checks, created after predictions exist.

The current manifest was prepared while MusicBrainz and Discogs were still writing. It therefore includes the local library and audio evidence only. Re-run the prepare command after those imports finish to add matching MusicBrainz/Discogs evidence; the source join is by MBID. This is necessary to evaluate labels and external scene evidence fairly.

## Safe workflow

1. Prepare or refresh the manifest:
   `.venv/bin/python src/distillation/prepare_gemini_pilot.py --limit 100`
2. Preview request count and prompt samples without network access:
   `.venv/bin/python src/distillation/run_gemini_pilot.py --limit 3`
3. Only when explicitly approved, set `GEMINI_API_KEY` and pass `--execute`.
4. Compare outputs:
   `.venv/bin/python src/distillation/compare_gemini_pilot.py`
5. Review the comparison file manually, especially genres, scenes, labels, language, and moods. Automated checks only cover schema, country, era, tempo, and exact Bliss peers.

The runner is restart-safe at the sample level: it skips `sample_id`s already present in the prediction file and flushes each response to disk immediately. API failures before a response is saved can require retrying that one sample.
