# Synthetic test assets

This directory contains original, generated assets used only for deterministic
desktop capture smoke tests.

- The assets are `SYNTHETIC_NON_GATE` material.
- They are not screenshots from Pokémon Insurgence, Pokémon Xenoverse, or any
  other commercial game.
- They must not be added to `tests/fixtures/screenshots/manifest.json` or counted
  as Phase 0, Phase 3 target-game, OCR-accuracy, or translation-quality evidence.
- `synthetic_dialogue_background.png` is original background art; exact test text
  and UI panels are rendered by Qt at runtime.
- `synthetic_dialogue_ocr_input.png` is the resulting synthetic Qt/GDI capture
  pinned only to reproduce the Phase 4 CPU OCR report. It remains non-Gate.
