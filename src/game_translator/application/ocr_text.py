from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from game_translator.domain.ocr import OcrBounds, OcrLine


def _vertical_overlap(first: OcrBounds, second: OcrBounds) -> float:
    return max(0.0, min(first.bottom, second.bottom) - max(first.top, second.top))


def _belongs_to_row(candidate: OcrLine, row: list[OcrLine]) -> bool:
    row_top = min(line.bounds.top for line in row)
    row_bottom = max(line.bounds.bottom for line in row)
    row_bounds = OcrBounds(
        left=min(line.bounds.left for line in row),
        top=row_top,
        right=max(line.bounds.right for line in row),
        bottom=row_bottom,
    )
    overlap = _vertical_overlap(candidate.bounds, row_bounds)
    reference_height = min(candidate.bounds.height, row_bounds.height)
    if overlap >= reference_height * 0.5:
        return True
    row_center = sum(line.bounds.center_y for line in row) / len(row)
    tolerance = max(2.0, min(candidate.bounds.height, row_bounds.height) * 0.35)
    return abs(candidate.bounds.center_y - row_center) <= tolerance


def sort_ocr_lines(lines: Iterable[OcrLine]) -> tuple[OcrLine, ...]:
    """Sort OCR boxes top-to-bottom and left-to-right within visual rows."""

    candidates = sorted(lines, key=lambda line: (line.bounds.center_y, line.bounds.left))
    rows: list[list[OcrLine]] = []
    for candidate in candidates:
        matching_rows = [row for row in rows if _belongs_to_row(candidate, row)]
        if not matching_rows:
            rows.append([candidate])
            continue
        best_row = min(
            matching_rows,
            key=lambda row: abs(
                candidate.bounds.center_y
                - (sum(line.bounds.center_y for line in row) / len(row))
            ),
        )
        best_row.append(candidate)

    rows.sort(key=lambda row: min(line.bounds.top for line in row))
    ordered: list[OcrLine] = []
    for row in rows:
        ordered.extend(sorted(row, key=lambda line: (line.bounds.left, line.bounds.top)))
    return tuple(ordered)


def normalize_ocr_lines(lines: Iterable[str]) -> str:
    """Apply the frozen Phase 0 OCR text normalization contract."""

    joined = " ".join(line.strip() for line in lines if line.strip())
    collapsed = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", joined)).strip()
    return re.sub(r"\s+([,.;:!?])", r"\1", collapsed)
