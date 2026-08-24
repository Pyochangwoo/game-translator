from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, NoReturn

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError
from PIL import Image, UnidentifiedImageError
from referencing.exceptions import Unresolvable

REQUIREMENT_ID_PATTERN = re.compile(r"\b[A-Z][A-Z0-9]*-\d{3}\b")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
ALLOWED_RELATIONS = frozenset({"NEAR_SYNONYM", "ALTERNATIVE_EXPRESSION"})
TARGET_GAMES = frozenset({"pokemon-insurgence", "pokemon-xenoverse"})
REQUIRED_REGION_TYPES = frozenset({"DIALOGUE", "CHOICE", "BATTLE", "DESCRIPTION"})
REQUIRED_NEGATIVE_TAG_GROUPS = (
    frozenset({"LOW_CONTRAST"}),
    frozenset({"OUTLINED_TEXT"}),
    frozenset({"SMALL_TEXT"}),
    frozenset({"NO_TEXT"}),
    frozenset({"BLACK_FRAME"}),
)
TEXT_DIFFICULTY_TAGS = frozenset({"LOW_CONTRAST", "OUTLINED_TEXT", "SMALL_TEXT"})
EXPECTED_SYNTHETIC_TRANSLATION_COUNT = 104
EXPECTED_SYNTHETIC_CONTEXT_COUNT = 30
EXPECTED_SYNTHETIC_CONTEXT_PAIR_COUNT = 15
EXPECTED_TRANSLATIONS_PER_COMBINATION = 13
EXPECTED_CONTEXT_ROLE_COUNTS = {
    "CONTEXT_ON": 5,
    "CONTEXT_FREE_NEGATIVE": 5,
    "DIALOGUE_ON_CONTROL": 2,
    "DIALOGUE_TO_CHOICE": 1,
    "HISTORY_ZERO_NEGATIVE": 1,
    "DEFAULT_AND_ADDITIONAL_ENABLED": 1,
    "DISABLED_REGION_NEGATIVE": 1,
    "SAME_SESSION_CONTROL": 1,
    "SESSION_RESET_NEGATIVE": 1,
    "NO_MANUAL_RESET_CONTROL": 1,
    "MANUAL_RESET_NEGATIVE": 1,
    "WITHIN_INACTIVITY_THRESHOLD": 1,
    "INACTIVITY_RESET_NEGATIVE": 1,
    "BATTLE_DEFAULT_OFF_NEGATIVE": 1,
    "DESCRIPTION_DEFAULT_OFF_NEGATIVE": 1,
    "CHOICE_USES_DIALOGUE_CONTROL": 1,
    "MENU_DEFAULT_OFF_NEGATIVE": 1,
    "NORMALIZED_DUPLICATE_ONCE": 1,
    "DISTINCT_TEXT_NEGATIVE_CONTROL": 1,
    "TOKEN_BUDGET_SUFFICIENT": 1,
    "TOKEN_BUDGET_TRIM_NEGATIVE": 1,
}
EXPECTED_CONTEXT_PAIR_CONTRACTS = {
    "ctx-battle-default-off-pair-001": {
        "BATTLE_DEFAULT_OFF_NEGATIVE": (True, ()),
        "DIALOGUE_ON_CONTROL": (False, ()),
    },
    "ctx-description-default-off-pair-001": {
        "DESCRIPTION_DEFAULT_OFF_NEGATIVE": (True, ()),
        "DIALOGUE_ON_CONTROL": (False, ()),
    },
    "ctx-dialogue-choice-pair-001": {
        "DIALOGUE_TO_CHOICE": (False, ()),
        "HISTORY_ZERO_NEGATIVE": (True, ()),
    },
    "ctx-duplicate-ocr-pair-001": {
        "DISTINCT_TEXT_NEGATIVE_CONTROL": (True, ()),
        "NORMALIZED_DUPLICATE_ONCE": (False, ()),
    },
    "ctx-inactivity-reset-pair-001": {
        "INACTIVITY_RESET_NEGATIVE": (True, ("INACTIVITY_TIMEOUT",)),
        "WITHIN_INACTIVITY_THRESHOLD": (False, ()),
    },
    "ctx-manual-reset-pair-001": {
        "MANUAL_RESET_NEGATIVE": (True, ("MANUAL_CONTEXT_RESET",)),
        "NO_MANUAL_RESET_CONTROL": (False, ()),
    },
    "ctx-menu-default-off-pair-001": {
        "CHOICE_USES_DIALOGUE_CONTROL": (False, ()),
        "MENU_DEFAULT_OFF_NEGATIVE": (True, ()),
    },
    "ctx-multi-region-pair-001": {
        "DEFAULT_AND_ADDITIONAL_ENABLED": (False, ()),
        "DISABLED_REGION_NEGATIVE": (True, ()),
    },
    "ctx-omitted-subject-pair-001": {
        "CONTEXT_FREE_NEGATIVE": (True, ()),
        "CONTEXT_ON": (False, ()),
    },
    "ctx-pronoun-pair-001": {
        "CONTEXT_FREE_NEGATIVE": (True, ()),
        "CONTEXT_ON": (False, ()),
    },
    "ctx-register-formal-pair-001": {
        "CONTEXT_FREE_NEGATIVE": (True, ()),
        "CONTEXT_ON": (False, ()),
    },
    "ctx-session-reset-pair-001": {
        "SAME_SESSION_CONTROL": (False, ()),
        "SESSION_RESET_NEGATIVE": (True, ("SESSION_CHANGED",)),
    },
    "ctx-short-response-pair-001": {
        "CONTEXT_FREE_NEGATIVE": (True, ()),
        "CONTEXT_ON": (False, ()),
    },
    "ctx-token-budget-pair-001": {
        "TOKEN_BUDGET_SUFFICIENT": (False, ()),
        "TOKEN_BUDGET_TRIM_NEGATIVE": (True, ()),
    },
    "ctx-tone-sarcasm-pair-001": {
        "CONTEXT_FREE_NEGATIVE": (True, ()),
        "CONTEXT_ON": (False, ()),
    },
}
EXPECTED_CONTEXT_ROLE_SHAPES = {
    "CONTEXT_ON": ("DIALOGUE", (("DIALOGUE", True),), 1, True, True),
    "CONTEXT_FREE_NEGATIVE": ("DIALOGUE", (), 0, False, False),
    "DIALOGUE_TO_CHOICE": ("CHOICE", (("DIALOGUE", True),), 1, True, True),
    "HISTORY_ZERO_NEGATIVE": ("CHOICE", (("DIALOGUE", True),), 0, False, False),
    "DEFAULT_AND_ADDITIONAL_ENABLED": (
        "CHOICE",
        (("DIALOGUE", True), ("DIALOGUE", True)),
        2,
        False,
        True,
    ),
    "DISABLED_REGION_NEGATIVE": (
        "CHOICE",
        (("DIALOGUE", True), ("DIALOGUE", False)),
        1,
        False,
        True,
    ),
    "SAME_SESSION_CONTROL": ("DIALOGUE", (("DIALOGUE", True),), 1, True, True),
    "SESSION_RESET_NEGATIVE": ("DIALOGUE", (("DIALOGUE", True),), 0, False, False),
    "NO_MANUAL_RESET_CONTROL": ("DIALOGUE", (("DIALOGUE", True),), 1, True, True),
    "MANUAL_RESET_NEGATIVE": ("DIALOGUE", (("DIALOGUE", True),), 0, False, False),
    "WITHIN_INACTIVITY_THRESHOLD": (
        "DIALOGUE",
        (("DIALOGUE", True),),
        1,
        True,
        True,
    ),
    "INACTIVITY_RESET_NEGATIVE": (
        "DIALOGUE",
        (("DIALOGUE", True),),
        0,
        False,
        False,
    ),
    "DIALOGUE_ON_CONTROL": ("DIALOGUE", (("DIALOGUE", True),), 1, True, True),
    "BATTLE_DEFAULT_OFF_NEGATIVE": (
        "BATTLE",
        (("DIALOGUE", True),),
        0,
        False,
        False,
    ),
    "DESCRIPTION_DEFAULT_OFF_NEGATIVE": (
        "DESCRIPTION",
        (("DIALOGUE", True),),
        0,
        False,
        False,
    ),
    "CHOICE_USES_DIALOGUE_CONTROL": (
        "CHOICE",
        (("DIALOGUE", True),),
        1,
        True,
        True,
    ),
    "MENU_DEFAULT_OFF_NEGATIVE": ("MENU", (("DIALOGUE", True),), 0, False, False),
    "NORMALIZED_DUPLICATE_ONCE": (
        "DIALOGUE",
        (("DIALOGUE", True), ("DIALOGUE", True)),
        1,
        False,
        True,
    ),
    "DISTINCT_TEXT_NEGATIVE_CONTROL": (
        "DIALOGUE",
        (("DIALOGUE", True), ("DIALOGUE", True)),
        2,
        False,
        True,
    ),
    "TOKEN_BUDGET_SUFFICIENT": (
        "DIALOGUE",
        (("DIALOGUE", True), ("DIALOGUE", True)),
        2,
        False,
        True,
    ),
    "TOKEN_BUDGET_TRIM_NEGATIVE": (
        "DIALOGUE",
        (("DIALOGUE", True), ("DIALOGUE", True)),
        1,
        False,
        True,
    ),
}
EXPECTED_CONTEXT_ROLE_POLICIES = {
    "DIALOGUE_TO_CHOICE": ({"history_limit": 1}, None),
    "HISTORY_ZERO_NEGATIVE": ({"history_limit": 0}, None),
    "WITHIN_INACTIVITY_THRESHOLD": (
        {"history_limit": 1, "inactivity_reset_seconds": 300},
        299,
    ),
    "INACTIVITY_RESET_NEGATIVE": (
        {"history_limit": 1, "inactivity_reset_seconds": 300},
        301,
    ),
    "TOKEN_BUDGET_SUFFICIENT": ({"history_limit": 3, "token_budget": 20}, None),
    "TOKEN_BUDGET_TRIM_NEGATIVE": ({"history_limit": 3, "token_budget": 7}, None),
}

SCHEMA_BY_DOCUMENT = {
    "screenshots/manifest.json": "screenshots.schema.json",
    "dialogues.json": "dialogues.schema.json",
    "context_cases.json": "context-cases.schema.json",
}


@dataclass(frozen=True, slots=True)
class FixtureBundle:
    root: Path
    screenshot_manifest: dict[str, Any]
    dialogues: dict[str, Any]
    context_cases: dict[str, Any]
    fixture_set_sha256: str


@dataclass(frozen=True, slots=True)
class FixtureGateReport:
    ready: bool
    screenshot_count: int
    translation_case_count: int
    actual_translation_case_count: int
    context_case_count: int
    issues: tuple[str, ...]


class FixtureValidationError(ValueError):
    def __init__(self, issues: list[str] | tuple[str, ...]) -> None:
        self.issues = tuple(issues)
        super().__init__("\n".join(self.issues))


def _reject_json_constant(value: str) -> NoReturn:
    raise ValueError(f"비표준 숫자 {value!r}")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    for key, value in pairs:
        if key in payload:
            raise ValueError(f"중복 object key {key!r}")
        payload[key] = value
    return payload


def _walk_values(value: Any):
    yield value
    if isinstance(value, dict):
        for child in value.values():
            yield from _walk_values(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_values(child)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(
            path.read_text(encoding="utf-8"),
            parse_constant=_reject_json_constant,
            object_pairs_hook=_reject_duplicate_keys,
        )
    except FileNotFoundError as error:
        raise FixtureValidationError([f"{path}: 파일이 없습니다."]) from error
    except (OSError, UnicodeError, ValueError) as error:
        raise FixtureValidationError([f"{path}: JSON을 읽을 수 없습니다: {error}"]) from error
    if not isinstance(payload, dict):
        raise FixtureValidationError([f"{path}: 최상위 값은 object여야 합니다."])
    if any(
        isinstance(value, float) and not math.isfinite(value)
        for value in _walk_values(payload)
    ):
        raise FixtureValidationError([f"{path}: 유한하지 않은 숫자는 허용되지 않습니다."])
    return payload


def _json_path(parts: list[Any]) -> str:
    return "$" + "".join(
        f"[{part}]" if isinstance(part, int) else f".{part}" for part in parts
    )


def _sentence_count(text: str) -> int:
    stripped = text.strip()
    if not stripped.endswith((".", "!", "?")):
        return 0
    return len(re.split(r"(?<=[.!?])\s+", stripped))


def _normalized_text_key(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip().casefold()


def _normalize_ocr_lines(lines: list[str]) -> str:
    joined = " ".join(line.strip() for line in lines if line.strip())
    collapsed = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", joined)).strip()
    return re.sub(r"\s+([,.;:!?])", r"\1", collapsed)


def _contains_lexical_span(source: str, surface: str) -> bool:
    normalized_source = unicodedata.normalize("NFKC", source)
    normalized_surface = unicodedata.normalize("NFKC", surface)
    pattern = rf"(?<!\w){re.escape(normalized_surface)}(?!\w)"
    return re.search(pattern, normalized_source, flags=re.IGNORECASE) is not None


def _check_local_schema_references(schema: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    for node in _walk_values(schema):
        if not isinstance(node, dict) or "$ref" not in node:
            continue
        reference = node["$ref"]
        if reference == "#":
            continue
        if not isinstance(reference, str) or not reference.startswith("#/"):
            issues.append(f"지원하지 않는 외부 $ref {reference!r}")
            continue
        target: Any = schema
        try:
            for raw_part in reference[2:].split("/"):
                part = raw_part.replace("~1", "/").replace("~0", "~")
                if isinstance(target, dict):
                    target = target[part]
                elif isinstance(target, list):
                    target = target[int(part)]
                else:
                    raise KeyError(part)
        except (KeyError, IndexError, TypeError, ValueError):
            issues.append(f"존재하지 않는 local $ref {reference!r}")
    return issues


def _validate_against_schema(
    *, document_path: Path, payload: dict[str, Any], schema_path: Path
) -> list[str]:
    try:
        schema = _read_json(schema_path)
        Draft202012Validator.check_schema(schema)
    except (FixtureValidationError, SchemaError) as error:
        return [f"{schema_path}: schema 자체가 유효하지 않습니다: {error}"]

    reference_issues = _check_local_schema_references(schema)
    if reference_issues:
        return [f"{schema_path}: {issue}" for issue in reference_issues]

    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    try:
        errors = sorted(
            validator.iter_errors(payload),
            key=lambda item: tuple(str(part) for part in item.absolute_path),
        )
    except Unresolvable as error:
        return [f"{schema_path}: $ref를 해석할 수 없습니다: {error}"]
    return [
        f"{document_path}:{_json_path(list(error.absolute_path))}: {error.message}"
        for error in errors
    ]


def _known_requirement_ids(requirements_path: Path) -> frozenset[str]:
    try:
        contents = requirements_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise FixtureValidationError(
            [f"{requirements_path}: 요구사항 문서를 읽을 수 없습니다: {error}"]
        ) from error
    return frozenset(REQUIREMENT_ID_PATTERN.findall(contents))


def _fixture_set_sha256(root: Path) -> str:
    paths = [Path(*PurePosixPath(path).parts) for path in SCHEMA_BY_DOCUMENT]
    paths.extend(Path("schemas") / schema for schema in SCHEMA_BY_DOCUMENT.values())
    digest = hashlib.sha256()
    for relative_path in sorted(paths, key=lambda path: path.as_posix()):
        digest.update(relative_path.as_posix().encode("utf-8"))
        digest.update(b"\0")
        payload = _read_json(root / relative_path)
        canonical_json = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        digest.update(canonical_json)
        digest.update(b"\0")
    return digest.hexdigest()


def _check_unique_ids(items: list[dict[str, Any]], key: str, label: str) -> list[str]:
    seen: set[str] = set()
    issues: list[str] = []
    for index, item in enumerate(items):
        value = item.get(key)
        if not isinstance(value, str):
            continue
        if value in seen:
            issues.append(f"{label}[{index}].{key}: 중복 ID {value!r}")
        seen.add(value)
    return issues


def _check_requirement_references(
    cases: list[dict[str, Any]], *, known_ids: frozenset[str], label: str
) -> list[str]:
    issues: list[str] = []
    for index, case in enumerate(cases):
        for requirement_id in case.get("requirement_ids", []):
            if requirement_id not in known_ids:
                issues.append(
                    f"{label}[{index}].requirement_ids: 알 수 없는 요구사항 {requirement_id!r}"
                )
    return issues


def _safe_fixture_path(root: Path, relative_path: str) -> Path | None:
    pure_path = PurePosixPath(relative_path.replace("\\", "/"))
    if pure_path.is_absolute() or ".." in pure_path.parts:
        return None
    try:
        resolved_root = root.resolve()
        candidate = (resolved_root / Path(*pure_path.parts)).resolve()
        candidate.relative_to(resolved_root)
    except (OSError, RuntimeError, ValueError):
        return None
    return candidate


def _check_screenshot_files(root: Path, fixtures: list[dict[str, Any]]) -> list[str]:
    issues: list[str] = []
    resolved_paths_seen: set[str] = set()
    for index, fixture in enumerate(fixtures):
        relative_path = fixture.get("image_path")
        expected_hash = fixture.get("sha256")
        if not isinstance(relative_path, str) or not isinstance(expected_hash, str):
            continue
        screenshot_path = _safe_fixture_path(root, relative_path)
        label = f"screenshots.fixtures[{index}]"
        if screenshot_path is None:
            issues.append(f"{label}.image_path: fixture root 밖의 경로는 허용되지 않습니다.")
            continue
        resolved_path_key = str(screenshot_path).casefold()
        if resolved_path_key in resolved_paths_seen:
            issues.append(f"{label}.image_path: 중복 이미지 경로입니다.")
        resolved_paths_seen.add(resolved_path_key)
        if not screenshot_path.is_file():
            issues.append(f"{label}.image_path: {relative_path!r} 파일이 없습니다.")
            continue
        try:
            image_bytes = screenshot_path.read_bytes()
            actual_hash = hashlib.sha256(image_bytes).hexdigest()
            with Image.open(screenshot_path) as image:
                actual_size = image.size
                image.verify()
        except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as error:
            issues.append(f"{label}.image_path: 파일을 읽을 수 없습니다: {error}")
            continue
        if not SHA256_PATTERN.fullmatch(expected_hash) or actual_hash != expected_hash:
            issues.append(
                f"{label}.sha256: 기록값 {expected_hash!r}이 "
                f"실제 SHA-256 {actual_hash!r}과 다릅니다."
            )
        client_size = fixture.get("capture", {}).get("client_size", {})
        expected_size = (client_size.get("width"), client_size.get("height"))
        if actual_size != expected_size:
            issues.append(
                f"{label}.capture.client_size: 실제 이미지 크기 {actual_size!r}와 "
                f"기록값 {expected_size!r}이 다릅니다."
            )
    return issues


def _check_region_bounds(fixtures: list[dict[str, Any]]) -> list[str]:
    issues: list[str] = []
    for fixture_index, fixture in enumerate(fixtures):
        client = fixture.get("capture", {}).get("client_size", {})
        client_width = client.get("width")
        client_height = client.get("height")
        region_ids: set[str] = set()
        normalized_rois: set[tuple[Any, ...]] = set()
        pixel_rois: set[tuple[Any, ...]] = set()
        for region_index, region in enumerate(fixture.get("regions", [])):
            label = f"screenshots.fixtures[{fixture_index}].regions[{region_index}]"
            region_id = region.get("region_id")
            if region_id in region_ids:
                issues.append(f"{label}.region_id: fixture 안에서 중복됐습니다.")
            region_ids.add(region_id)
            normalized = region.get("normalized_roi", {})
            x = normalized.get("x")
            y = normalized.get("y")
            width = normalized.get("width")
            height = normalized.get("height")
            normalized_roi = (x, y, width, height)
            if normalized_roi in normalized_rois:
                issues.append(f"{label}.normalized_roi: fixture 안에서 중복됐습니다.")
            normalized_rois.add(normalized_roi)
            if all(
                isinstance(value, (int, float)) for value in (x, y, width, height)
            ) and (width <= 0 or height <= 0 or x + width > 1 or y + height > 1):
                issues.append(f"{label}.normalized_roi: Client Area 범위를 벗어납니다.")

            pixel = region.get("pixel_roi", {})
            px = pixel.get("x")
            py = pixel.get("y")
            pixel_width = pixel.get("width")
            pixel_height = pixel.get("height")
            pixel_roi = (px, py, pixel_width, pixel_height)
            if pixel and pixel_roi in pixel_rois:
                issues.append(f"{label}.pixel_roi: fixture 안에서 중복됐습니다.")
            if pixel:
                pixel_rois.add(pixel_roi)
            pixel_values = (px, py, pixel_width, pixel_height, client_width, client_height)
            if all(isinstance(value, int) for value in pixel_values) and (
                pixel_width <= 0
                or pixel_height <= 0
                or px + pixel_width > client_width
                or py + pixel_height > client_height
            ):
                issues.append(f"{label}.pixel_roi: Client Area 범위를 벗어납니다.")
            elif all(isinstance(value, int) for value in pixel_values) and all(
                isinstance(value, (int, float)) for value in (x, y, width, height)
            ):
                expected_pixel = (
                    round(x * client_width),
                    round(y * client_height),
                    round(width * client_width),
                    round(height * client_height),
                )
                actual_pixel = (px, py, pixel_width, pixel_height)
                if any(
                    abs(actual - expected) > 1
                    for actual, expected in zip(actual_pixel, expected_pixel, strict=True)
                ):
                    issues.append(
                        f"{label}.pixel_roi: normalized_roi 환산값과 1px 넘게 다릅니다."
                    )

            expectation = region.get("expectation")
            tags = set(region.get("tags", []))
            if expectation == "TEXT" and tags.intersection({"NO_TEXT", "BLACK_FRAME"}):
                issues.append(f"{label}.tags: TEXT expectation과 모순됩니다.")
            if "NO_TEXT" in tags and expectation != "NO_TEXT":
                issues.append(f"{label}.tags: NO_TEXT tag와 expectation이 모순됩니다.")
            if "BLACK_FRAME" in tags and expectation != "BLACK_FRAME":
                issues.append(f"{label}.tags: BLACK_FRAME tag와 expectation이 모순됩니다.")
            if tags.intersection(TEXT_DIFFICULTY_TAGS) and expectation != "TEXT":
                issues.append(f"{label}.tags: 글자 난이도 tag에는 TEXT expectation이 필요합니다.")

            expected_ocr = region.get("expected_ocr", {})
            lines = expected_ocr.get("lines")
            normalized_text = expected_ocr.get("normalized_text")
            if (
                isinstance(lines, list)
                and all(isinstance(line, str) for line in lines)
                and isinstance(normalized_text, str)
                and _normalize_ocr_lines(lines) != normalized_text
            ):
                issues.append(
                    f"{label}.expected_ocr: lines 정규화 결과와 normalized_text가 다릅니다."
                )
    return issues


def _canonical_game_id(value: Any) -> str:
    return str(value).replace("_", "-")


def _screenshot_regions(
    fixtures: list[dict[str, Any]],
) -> dict[tuple[str, str], tuple[dict[str, Any], dict[str, Any]]]:
    references: dict[tuple[str, str], tuple[dict[str, Any], dict[str, Any]]] = {}
    for fixture in fixtures:
        fixture_id = fixture.get("fixture_id")
        for region in fixture.get("regions", []):
            region_id = region.get("region_id")
            if isinstance(fixture_id, str) and isinstance(region_id, str):
                references[(fixture_id, region_id)] = (fixture, region)
    return references


def _is_actual_game_fixture(fixture: dict[str, Any]) -> bool:
    source = fixture.get("source", {})
    return (
        _canonical_game_id(fixture.get("game_id")) in TARGET_GAMES
        and source.get("material_type") == "GAME_CAPTURE"
        and source.get("capture_origin") == "GAME_CLIENT"
        and source.get("usage_scope") in {"INTERNAL_TEST_ONLY", "REDISTRIBUTABLE"}
        and source.get("license_checked") is True
        and fixture.get("capture", {}).get("window_mode")
        in {"WINDOWED", "BORDERLESS_WINDOWED"}
        and isinstance(fixture.get("captured_at"), str)
    )


def _is_actual_translation_case(
    case: dict[str, Any],
    screenshot_regions: dict[
        tuple[str, str], tuple[dict[str, Any], dict[str, Any]]
    ],
) -> bool:
    provenance = case.get("provenance", {})
    reference = (case.get("screenshot_fixture_id"), case.get("screenshot_region_id"))
    screenshot = screenshot_regions.get(reference)
    if screenshot is None:
        return False
    fixture, region = screenshot
    return (
        provenance.get("type") in {"game_capture", "mixed"}
        and provenance.get("game_extracted") is True
        and _canonical_game_id(case.get("game_id")) in TARGET_GAMES
        and _canonical_game_id(case.get("game_id"))
        == _canonical_game_id(fixture.get("game_id"))
        and _is_actual_game_fixture(fixture)
        and region.get("expectation") == "TEXT"
        and case.get("region_type") == region.get("region_type")
        and case.get("source_text")
        == region.get("expected_ocr", {}).get("normalized_text")
    )


def _check_dialogue_semantics(
    cases: list[dict[str, Any]],
    *,
    screenshot_regions: dict[
        tuple[str, str], tuple[dict[str, Any], dict[str, Any]]
    ],
) -> list[str]:
    issues: list[str] = []
    for index, case in enumerate(cases):
        label = f"dialogues.cases[{index}]"
        reference = (case.get("screenshot_fixture_id"), case.get("screenshot_region_id"))
        provenance = case.get("provenance", {})
        if provenance.get("game_extracted") is True and provenance.get("type") not in {
            "game_capture",
            "mixed",
        }:
            issues.append(f"{label}.provenance: 실제 게임 출처 표시가 모순됩니다.")
        if provenance.get("game_extracted") is True and not all(
            isinstance(value, str) for value in reference
        ):
            issues.append(f"{label}: 실제 게임 case에는 Screenshot 참조가 필요합니다.")

        accepted_keys = {
            _normalized_text_key(text)
            for text in case.get("accepted_translations", [])
            if isinstance(text, str)
        }
        forbidden_keys = {
            _normalized_text_key(text)
            for text in case.get("forbidden_mistranslations", [])
            if isinstance(text, str)
        }
        if len(accepted_keys) != len(case.get("accepted_translations", [])):
            issues.append(f"{label}.accepted_translations: 정규화 후 중복됐습니다.")
        if len(forbidden_keys) != len(case.get("forbidden_mistranslations", [])):
            issues.append(f"{label}.forbidden_mistranslations: 정규화 후 중복됐습니다.")
        if accepted_keys.intersection(forbidden_keys):
            issues.append(
                f"{label}: accepted translation과 forbidden mistranslation이 겹칩니다."
            )
        if (
            all(isinstance(value, str) for value in reference)
            and reference not in screenshot_regions
        ):
            issues.append(
                f"{label}.screenshot_fixture_id/screenshot_region_id: "
                f"알 수 없는 Region 참조 {reference!r}"
            )
        elif all(isinstance(value, str) for value in reference):
            fixture, region = screenshot_regions[reference]
            if _canonical_game_id(case.get("game_id")) != _canonical_game_id(
                fixture.get("game_id")
            ):
                issues.append(f"{label}: 참조 Screenshot의 game_id와 일치하지 않습니다.")
            if case.get("region_type") != region.get("region_type"):
                issues.append(f"{label}: 참조 Screenshot의 region_type과 일치하지 않습니다.")
            normalized_text = region.get("expected_ocr", {}).get("normalized_text")
            if case.get("source_text") != normalized_text:
                issues.append(f"{label}: 참조 Screenshot의 OCR 정답과 일치하지 않습니다.")
            if (
                provenance.get("game_extracted") is True
                and fixture.get("source", {}).get("material_type") != "GAME_CAPTURE"
            ):
                issues.append(f"{label}: 실제 게임 capture를 참조해야 합니다.")

        stage1_items = case.get("stage1_items", [])
        proper_glossary_keys = {
            _normalized_text_key(entry["source"])
            for entry in case.get("glossary", [])
            if entry.get("entry_type") in {"PROPER_NOUN", "CHARACTER", "LOCATION"}
            and isinstance(entry.get("source"), str)
        }
        if len(stage1_items) > 4:
            issues.append(f"{label}.stage1_items: 4개를 초과할 수 없습니다.")
        for item_index, item in enumerate(stage1_items):
            forbidden_keys = {"related_items", "similar_expressions", "synonyms", "example"}
            found = forbidden_keys.intersection(item)
            if found:
                issues.append(
                    f"{label}.stage1_items[{item_index}]: Stage 1 금지 필드 {sorted(found)!r}"
                )
            surface = item.get("surface_text")
            if (
                isinstance(surface, str)
                and isinstance(case.get("source_text"), str)
                and not _contains_lexical_span(case["source_text"], surface)
            ):
                issues.append(
                    f"{label}.stage1_items[{item_index}].surface_text: "
                    "원문의 독립된 어휘 span이어야 합니다."
                )
            if isinstance(surface, str) and _normalized_text_key(surface) in proper_glossary_keys:
                issues.append(
                    f"{label}.stage1_items[{item_index}].surface_text: "
                    "고유명사 Glossary 항목은 학습 항목에서 제외해야 합니다."
                )

        stage1_ids = {item.get("item_id") for item in stage1_items}
        stage1_surfaces = {item.get("surface_text") for item in stage1_items}
        normalized_stage1_surfaces = {
            _normalized_text_key(surface)
            for surface in stage1_surfaces
            if isinstance(surface, str)
        }
        if any(not isinstance(item.get("item_id"), str) for item in stage1_items):
            issues.append(f"{label}.stage1_items: 모든 항목에 item_id가 필요합니다.")
        elif len(stage1_ids) != len(stage1_items):
            issues.append(f"{label}.stage1_items: item_id는 사례 안에서 고유해야 합니다.")
        if len(normalized_stage1_surfaces) != len(stage1_items):
            issues.append(f"{label}.stage1_items: surface_text가 중복됐습니다.")
        stage2 = case.get("stage2", {})
        related_items_max = stage2.get("related_items_max", 2)
        details = stage2.get("details", [])
        if stage1_items and not details:
            issues.append(f"{label}.stage2.details: Stage 2 평가가 최소 1개 필요합니다.")
        detail_ids = [detail.get("item_id") for detail in details]
        if len(detail_ids) != len(set(detail_ids)):
            issues.append(f"{label}.stage2.details: item_id가 중복됐습니다.")
        if set(detail_ids) != stage1_ids:
            issues.append(
                f"{label}.stage2.details: 모든 Stage 1 item_id와 정확히 대응해야 합니다."
            )
        for detail_index, detail in enumerate(details):
            detail_label = f"{label}.stage2.details[{detail_index}]"
            detail_surface = detail.get("surface_text")
            if detail.get("item_id") not in stage1_ids:
                issues.append(f"{detail_label}.item_id: Stage 1 항목을 참조해야 합니다.")
            if detail_surface not in stage1_surfaces:
                issues.append(
                    f"{detail_label}.surface_text: Stage 1 항목을 참조해야 합니다."
                )
            explanation = detail.get("explanation")
            if not isinstance(explanation, str) or _sentence_count(explanation) not in {1, 2}:
                issues.append(f"{detail_label}.explanation: 1~2문장이어야 합니다.")
            related_items = detail.get("related_items", [])
            if len(related_items) > related_items_max:
                issues.append(
                    f"{detail_label}.related_items: related_items_max를 초과할 수 없습니다."
                )
            related_surface_keys = [
                _normalized_text_key(related["surface_text"])
                for related in related_items
                if isinstance(related.get("surface_text"), str)
            ]
            if len(related_surface_keys) != len(set(related_surface_keys)):
                issues.append(f"{detail_label}.related_items: surface_text가 중복됐습니다.")
            for related_index, related in enumerate(related_items):
                relation = related.get("relation")
                if relation not in ALLOWED_RELATIONS:
                    issues.append(
                        f"{detail_label}.related_items[{related_index}].relation: "
                        f"허용되지 않은 관계 {relation!r}"
                    )
                related_surface = related.get("surface_text")
                if (
                    isinstance(related_surface, str)
                    and isinstance(detail_surface, str)
                    and _normalized_text_key(related_surface)
                    == _normalized_text_key(detail_surface)
                ):
                    issues.append(
                        f"{detail_label}.related_items[{related_index}].surface_text: "
                        "원 항목과 달라야 합니다."
                    )
                if (
                    isinstance(related_surface, str)
                    and _normalized_text_key(related_surface) in proper_glossary_keys
                ):
                    issues.append(
                        f"{detail_label}.related_items[{related_index}].surface_text: "
                        "고유명사 Glossary 항목은 제외해야 합니다."
                    )
                difference = related.get("difference")
                if isinstance(difference, str) and _sentence_count(difference) != 1:
                    issues.append(
                        f"{detail_label}.related_items[{related_index}].difference: "
                        "정확히 한 문장이어야 합니다."
                    )
    return issues


def _check_context_references(cases: list[dict[str, Any]]) -> list[str]:
    issues: list[str] = []
    case_by_id = {case.get("case_id"): case for case in cases}
    pair_counts: dict[str, int] = {}
    sentence_ids_seen: set[str] = set()
    event_ids_seen: set[str] = set()
    for index, case in enumerate(cases):
        label = f"context_cases.cases[{index}]"
        case_id = case.get("case_id")
        pair_id = case.get("pair_id")
        pair_counts[pair_id] = pair_counts.get(pair_id, 0) + 1

        paired_case_id = case.get("paired_case_id")
        paired_case = case_by_id.get(paired_case_id)
        if paired_case is None:
            issues.append(f"{label}.paired_case_id: 알 수 없는 case {paired_case_id!r}")
        elif (
            paired_case.get("paired_case_id") != case_id
            or paired_case.get("pair_id") != pair_id
        ):
            issues.append(f"{label}.paired_case_id: pair 상호 참조가 일치하지 않습니다.")

        reference = case.get("context_free_comparison_case_id")
        if reference is not None and reference not in case_by_id:
            issues.append(
                f"{label}.context_free_comparison_case_id: 알 수 없는 case {reference!r}"
            )
        elif reference is not None:
            comparison_case = case_by_id[reference]
            if (
                reference != paired_case_id
                or case.get("negative_case") is not False
                or comparison_case.get("negative_case") is not True
            ):
                issues.append(
                    f"{label}.context_free_comparison_case_id: "
                    "같은 pair의 negative case를 참조해야 합니다."
                )
            if comparison_case.get("expected_context_sentence_ids"):
                issues.append(
                    f"{label}.context_free_comparison_case_id: "
                    "비교 case의 Context는 비어야 합니다."
                )
            if comparison_case.get("current", {}).get("source") != case.get(
                "current", {}
            ).get("source"):
                issues.append(
                    f"{label}.context_free_comparison_case_id: "
                    "비교 case의 현재 원문이 다릅니다."
                )

        previous_entries = case.get("previous", [])
        role = case.get("pair_role")
        if role in {"DEFAULT_AND_ADDITIONAL_ENABLED", "DISABLED_REGION_NEGATIVE"}:
            processing_orders = [entry.get("processing_order") for entry in previous_entries]
            capture_groups = {entry.get("capture_group_id") for entry in previous_entries}
            current_capture_group = case.get("current", {}).get("capture_group_id")
            if processing_orders != [1, 2] or None in capture_groups or len(capture_groups) != 1:
                issues.append(f"{label}: Multi Region 처리 순서 oracle이 필요합니다.")
            if current_capture_group is None or current_capture_group in capture_groups:
                issues.append(f"{label}: 현재 capture group은 이전 group과 달라야 합니다.")
        if role in {"NORMALIZED_DUPLICATE_ONCE", "DISTINCT_TEXT_NEGATIVE_CONTROL"}:
            observation_orders = [
                entry.get("ocr_observation_order") for entry in previous_entries
            ]
            if observation_orders != [1, 2]:
                issues.append(f"{label}: OCR 관측 순서 1, 2 oracle이 필요합니다.")
        previous_ids = [entry.get("sentence_id") for entry in previous_entries]
        for entry_index, entry in enumerate(previous_entries):
            normalized_source = entry.get("normalized_source")
            source = entry.get("source")
            if (
                isinstance(normalized_source, str)
                and isinstance(source, str)
                and normalized_source != _normalized_text_key(source)
            ):
                issues.append(
                    f"{label}.previous[{entry_index}].normalized_source: "
                    "source 정규화 결과와 다릅니다."
                )
        current_id = case.get("current", {}).get("sentence_id")
        all_sentence_ids = [*previous_ids, current_id]
        reused_sentence_ids = sentence_ids_seen.intersection(all_sentence_ids)
        if reused_sentence_ids:
            issues.append(
                f"{label}: fixture 전체에서 중복 sentence ID "
                f"{sorted(reused_sentence_ids)!r}"
            )
        sentence_ids_seen.update(all_sentence_ids)
        expected_ids = case.get("expected_context_sentence_ids", [])
        excluded_ids = case.get("excluded_context_sentence_ids", [])
        if len(previous_ids) != len(set(previous_ids)):
            issues.append(f"{label}.previous: sentence_id가 중복됐습니다.")
        unknown_ids = (set(expected_ids) | set(excluded_ids)).difference(previous_ids)
        if unknown_ids:
            issues.append(f"{label}: 이전 문장에 없는 sentence 참조 {sorted(unknown_ids)!r}")
        overlap = set(expected_ids).intersection(excluded_ids)
        if overlap:
            issues.append(f"{label}: expected/excluded context가 겹칩니다: {sorted(overlap)!r}")
        missing_ids = set(previous_ids).difference(expected_ids, excluded_ids)
        if missing_ids:
            issues.append(
                f"{label}: expected/excluded context에 없는 이전 문장 {sorted(missing_ids)!r}"
            )
        history_limit = case.get("context_policy", {}).get("history_limit")
        if isinstance(history_limit, int) and len(expected_ids) > history_limit:
            issues.append(f"{label}: 기대 Context가 history_limit을 초과합니다.")

        previous_by_id = {entry.get("sentence_id"): entry for entry in previous_entries}
        selected_entries = [previous_by_id.get(sentence_id) for sentence_id in expected_ids]
        known_selected_entries = [entry for entry in selected_entries if entry is not None]
        current_session_id = case.get("current", {}).get("session_id")
        if any(entry.get("enabled") is not True for entry in known_selected_entries):
            issues.append(f"{label}: Disabled Region 문장을 Context에 포함할 수 없습니다.")
        if any(
            entry.get("session_id") != current_session_id for entry in known_selected_entries
        ):
            issues.append(f"{label}: 다른 Session 문장을 Context에 포함할 수 없습니다.")

        elapsed = case.get("elapsed_seconds_since_previous")
        inactivity_threshold = case.get("context_policy", {}).get(
            "inactivity_reset_seconds"
        )
        has_timeout_event = any(
            event.get("event_type") == "INACTIVITY_TIMEOUT"
            for event in case.get("events", [])
        )
        if (
            isinstance(elapsed, int)
            and isinstance(inactivity_threshold, int)
            and has_timeout_event != (elapsed >= inactivity_threshold)
        ):
            issues.append(f"{label}: 비활성 시간과 Timeout event가 일치하지 않습니다.")

        estimated_entries = [
            entry for entry in previous_entries if "estimated_context_tokens" in entry
        ]
        token_budget = case.get("context_policy", {}).get("token_budget")
        is_token_budget_role = role in {
            "TOKEN_BUDGET_SUFFICIENT",
            "TOKEN_BUDGET_TRIM_NEGATIVE",
        }
        if is_token_budget_role and len(estimated_entries) != len(previous_entries):
            issues.append(f"{label}: Token budget case에는 문장별 token 추정치가 필요합니다.")
        if is_token_budget_role and len(estimated_entries) == len(previous_entries):
            eligible_entries = [
                entry
                for entry in previous_entries
                if entry.get("enabled") is True
                and entry.get("session_id") == current_session_id
            ]
            remaining = token_budget
            selected_by_budget: set[Any] = set()
            for entry in reversed(eligible_entries):
                if len(selected_by_budget) >= history_limit:
                    break
                cost = entry.get("estimated_context_tokens")
                if cost <= remaining:
                    selected_by_budget.add(entry.get("sentence_id"))
                    remaining -= cost
            expected_by_budget = [
                entry.get("sentence_id")
                for entry in eligible_entries
                if entry.get("sentence_id") in selected_by_budget
            ]
            if expected_ids != expected_by_budget:
                issues.append(f"{label}: Token budget 기반 Context 선택과 다릅니다.")

        expected_normalized_counts = case.get("expected_normalized_context_counts")
        if role in {
            "NORMALIZED_DUPLICATE_ONCE",
            "DISTINCT_TEXT_NEGATIVE_CONTROL",
        } and (
            expected_normalized_counts is None
            or any("normalized_source" not in entry for entry in previous_entries)
        ):
            issues.append(f"{label}: OCR 정규화 case의 oracle metadata가 필요합니다.")
        if expected_normalized_counts is not None:
            if any(
                entry is None or not isinstance(entry.get("normalized_source"), str)
                for entry in selected_entries
            ):
                issues.append(
                    f"{label}.expected_normalized_context_counts: "
                    "참조 문장마다 normalized_source가 필요합니다."
                )
            else:
                actual_counts = Counter(
                    entry["normalized_source"] for entry in selected_entries if entry is not None
                )
                if any(count > 1 for count in actual_counts.values()):
                    issues.append(
                        f"{label}.expected_normalized_context_counts: "
                        "정규화 중복 문장은 한 번만 포함해야 합니다."
                    )
                if dict(actual_counts) != expected_normalized_counts:
                    issues.append(
                        f"{label}.expected_normalized_context_counts: "
                        "기대 Context의 normalized_source 집계와 다릅니다."
                    )
            if role == "NORMALIZED_DUPLICATE_ONCE":
                entries_by_normalized: dict[str, list[dict[str, Any]]] = {}
                for entry in previous_entries:
                    normalized_source = entry.get("normalized_source")
                    if isinstance(normalized_source, str):
                        entries_by_normalized.setdefault(normalized_source, []).append(entry)
                duplicate_groups = [
                    entries
                    for entries in entries_by_normalized.values()
                    if len(entries) >= 2
                ]
                if not duplicate_groups or not any(
                    len({entry.get("source") for entry in entries}) >= 2
                    for entries in duplicate_groups
                ):
                    issues.append(f"{label}: 정규화 중복 원문 변형이 필요합니다.")
                for duplicate_entries in duplicate_groups:
                    ordered_entries = sorted(
                        duplicate_entries,
                        key=lambda entry: entry.get("ocr_observation_order", 0),
                    )
                    first_id = ordered_entries[0].get("sentence_id")
                    repeated_ids = {
                        entry.get("sentence_id") for entry in ordered_entries[1:]
                    }
                    if first_id not in expected_ids or repeated_ids.intersection(expected_ids):
                        issues.append(
                            f"{label}: 정규화 중복은 최초 관측만 Context에 포함해야 합니다."
                        )
            elif role == "DISTINCT_TEXT_NEGATIVE_CONTROL":
                normalized_sources = [
                    entry.get("normalized_source") for entry in previous_entries
                ]
                if (
                    len(normalized_sources) < 2
                    or any(not isinstance(source, str) for source in normalized_sources)
                    or len(set(normalized_sources)) != len(normalized_sources)
                ):
                    issues.append(f"{label}: 서로 다른 정규화 문장 control이 필요합니다.")

        event_ids = [event.get("event_id") for event in case.get("events", [])]
        if len(event_ids) != len(set(event_ids)):
            issues.append(f"{label}.events: event_id가 중복됐습니다.")
        reused_event_ids = event_ids_seen.intersection(event_ids)
        if reused_event_ids:
            issues.append(f"{label}.events: fixture 전체에서 중복 ID {sorted(reused_event_ids)!r}")
        event_ids_seen.update(event_ids)

        previous_session_ids = {entry.get("session_id") for entry in previous_entries}
        for event_index, event in enumerate(case.get("events", [])):
            event_label = f"{label}.events[{event_index}]"
            event_type = event.get("event_type")
            if event_type == "MANUAL_CONTEXT_RESET":
                if event.get("after_sentence_id") not in previous_ids:
                    issues.append(
                        f"{event_label}.after_sentence_id: 이전 문장을 참조해야 합니다."
                    )
                if event.get("action_id") != "ACTION-005" or expected_ids:
                    issues.append(f"{event_label}: 수동 Reset 계약과 일치하지 않습니다.")
            elif event_type == "SESSION_CHANGED":
                if (
                    event.get("from_session_id") not in previous_session_ids
                    or event.get("to_session_id") != current_session_id
                    or event.get("from_session_id") == event.get("to_session_id")
                    or expected_ids
                ):
                    issues.append(f"{event_label}: Session 변경 계약과 일치하지 않습니다.")
            elif event_type == "INACTIVITY_TIMEOUT":
                elapsed = event.get("elapsed_seconds")
                threshold = event.get("threshold_seconds")
                policy_threshold = case.get("context_policy", {}).get(
                    "inactivity_reset_seconds"
                )
                if (
                    not isinstance(elapsed, int)
                    or not isinstance(threshold, int)
                    or elapsed < threshold
                    or case.get("elapsed_seconds_since_previous") != elapsed
                    or policy_threshold != threshold
                    or expected_ids
                ):
                    issues.append(f"{event_label}: 비활성 Timeout 계약과 일치하지 않습니다.")

    for pair_id, count in pair_counts.items():
        if count != 2:
            issues.append(
                f"context_cases pair {pair_id!r}: 정확히 2개 case여야 합니다(현재 {count})."
            )
    return issues


def _check_context_fixture_contract(context_cases: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    metadata = context_cases.get("fixture_metadata", {})
    all_cases = context_cases["cases"]
    actual_cases = [case for case in all_cases if case.get("actual_game_material") is True]
    synthetic_material_cases = [
        case for case in all_cases if case.get("actual_game_material") is False
    ]
    if actual_cases and synthetic_material_cases:
        expected_source_type = "MIXED"
    elif actual_cases:
        expected_source_type = "GAME_CAPTURE"
    else:
        expected_source_type = "SYNTHETIC"
    expected_status = "FROZEN_GAME_GATE" if actual_cases else "SYNTHETIC_PRE_GATE_ONLY"
    if (
        metadata.get("source_type") != expected_source_type
        or metadata.get("status") != expected_status
        or metadata.get("actual_game_material") is not bool(actual_cases)
        or (metadata.get("phase_gate_eligible") is True and not actual_cases)
    ):
        issues.append("context_cases.fixture_metadata: case 자료 구성과 일치하지 않습니다.")

    for index, case in enumerate(all_cases):
        is_actual = case.get("actual_game_material") is True
        expected_case_status = (
            "FROZEN_GAME_GATE" if is_actual else "SYNTHETIC_PRE_GATE_ONLY"
        )
        game_id = _canonical_game_id(case.get("game_id"))
        if case.get("fixture_status") != expected_case_status:
            issues.append(
                f"context_cases.cases[{index}].fixture_status: 자료 성격과 다릅니다."
            )
        if is_actual and game_id not in TARGET_GAMES:
            issues.append(
                f"context_cases.cases[{index}].game_id: 실제 자료는 대상 게임이어야 합니다."
            )
        if not is_actual and game_id != "synthetic":
            issues.append(
                f"context_cases.cases[{index}].game_id: 합성 자료는 synthetic이어야 합니다."
            )

    synthetic_cases = [
        case
        for case in all_cases
        if case.get("fixture_status") == "SYNTHETIC_PRE_GATE_ONLY"
    ]
    pair_groups: dict[str, list[dict[str, Any]]] = {}
    for case in synthetic_cases:
        pair_groups.setdefault(case["pair_id"], []).append(case)
        role = case.get("pair_role")
        actual_shape = (
            case.get("current", {}).get("region_type"),
            tuple(
                (entry.get("region_type"), entry.get("enabled"))
                for entry in case.get("previous", [])
            ),
            len(case.get("expected_context_sentence_ids", [])),
            case.get("context_free_comparison_case_id") is not None,
            case.get("context_required"),
        )
        if actual_shape != EXPECTED_CONTEXT_ROLE_SHAPES.get(role):
            issues.append(
                f"context_cases case {case.get('case_id')!r}: 고정 role 조건이 깨졌습니다."
            )
        expected_policy_contract = EXPECTED_CONTEXT_ROLE_POLICIES.get(role)
        if expected_policy_contract is not None:
            expected_policy, expected_elapsed = expected_policy_contract
            actual_policy = case.get("context_policy", {})
            if any(actual_policy.get(key) != value for key, value in expected_policy.items()):
                issues.append(
                    f"context_cases case {case.get('case_id')!r}: 고정 policy 경계가 깨졌습니다."
                )
            if (
                expected_elapsed is not None
                and case.get("elapsed_seconds_since_previous") != expected_elapsed
            ):
                issues.append(
                    f"context_cases case {case.get('case_id')!r}: 고정 시간 경계가 깨졌습니다."
                )

    if len(synthetic_cases) != EXPECTED_SYNTHETIC_CONTEXT_COUNT:
        issues.append(
            "context_cases: 합성 회귀 case는 "
            f"{EXPECTED_SYNTHETIC_CONTEXT_COUNT}개여야 합니다."
        )
    if len(pair_groups) != EXPECTED_SYNTHETIC_CONTEXT_PAIR_COUNT:
        issues.append(
            "context_cases: 합성 회귀 pair는 "
            f"{EXPECTED_SYNTHETIC_CONTEXT_PAIR_COUNT}쌍이어야 합니다."
        )
    if sum(case.get("negative_case") is True for case in synthetic_cases) != 15:
        issues.append("context_cases: negative control은 15개여야 합니다.")

    role_counts = Counter(case.get("pair_role") for case in synthetic_cases)
    if dict(role_counts) != EXPECTED_CONTEXT_ROLE_COUNTS:
        issues.append("context_cases: 고정 pair role 분포가 깨졌습니다.")

    current_region_types = {
        case.get("current", {}).get("region_type") for case in synthetic_cases
    }
    missing_region_types = {"DIALOGUE", "CHOICE", "BATTLE", "DESCRIPTION", "MENU"}.difference(
        current_region_types
    )
    if missing_region_types:
        issues.append(
            f"context_cases: 필수 current Region 누락 {sorted(missing_region_types)!r}"
        )

    event_types = {
        event.get("event_type")
        for case in synthetic_cases
        for event in case.get("events", [])
    }
    missing_events = {
        "SESSION_CHANGED",
        "MANUAL_CONTEXT_RESET",
        "INACTIVITY_TIMEOUT",
    }.difference(event_types)
    if missing_events:
        issues.append(f"context_cases: 필수 reset event 누락 {sorted(missing_events)!r}")

    different_source_roles = {
        "NORMALIZED_DUPLICATE_ONCE",
        "DISTINCT_TEXT_NEGATIVE_CONTROL",
    }
    for pair_id, pair_cases in pair_groups.items():
        pair_roles = {case.get("pair_role") for case in pair_cases}
        current_sources = {case.get("current", {}).get("source") for case in pair_cases}
        actual_contract = {
            case.get("pair_role"): (
                case.get("negative_case"),
                tuple(sorted(event.get("event_type") for event in case.get("events", []))),
            )
            for case in pair_cases
        }
        if actual_contract != EXPECTED_CONTEXT_PAIR_CONTRACTS.get(pair_id):
            issues.append(f"context_cases pair {pair_id!r}: 고정 역할 계약이 깨졌습니다.")
        if sum(case.get("negative_case") is True for case in pair_cases) != 1:
            issues.append(
                f"context_cases pair {pair_id!r}: negative/control이 하나씩 필요합니다."
            )
        if pair_roles != different_source_roles and len(current_sources) != 1:
            issues.append(f"context_cases pair {pair_id!r}: 현재 원문이 서로 다릅니다.")
    return issues


def _check_dialogue_corpus_contract(dialogues: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    cases = dialogues["cases"]
    case_provenance_types = {
        case.get("provenance", {}).get("type") for case in cases
    }
    if case_provenance_types == {"synthetic"}:
        expected_corpus_provenance = ("synthetic", False)
    elif case_provenance_types == {"game_capture"}:
        expected_corpus_provenance = ("game_capture", True)
    else:
        expected_corpus_provenance = ("mixed", True)
    corpus_provenance = dialogues.get("provenance", {})
    if (
        corpus_provenance.get("type"),
        corpus_provenance.get("game_extracted"),
    ) != expected_corpus_provenance:
        issues.append("dialogues.provenance: case 출처 구성과 일치하지 않습니다.")
    profile_by_id = {
        profile.get("profile_id"): profile for profile in dialogues.get("profiles", [])
    }
    if len(profile_by_id) != len(dialogues.get("profiles", [])):
        issues.append("dialogues.profiles: profile_id가 중복됐습니다.")
    profile_games = {
        _canonical_game_id(profile.get("game_id"))
        for profile in dialogues.get("profiles", [])
    }
    if len(profile_by_id) != 2 or profile_games != TARGET_GAMES:
        issues.append("dialogues.profiles: 두 대상 게임 Profile만 정확히 정의해야 합니다.")
    used_profile_ids = {case.get("profile_id") for case in cases}
    unused_profile_ids = set(profile_by_id).difference(used_profile_ids)
    if unused_profile_ids:
        issues.append(
            f"dialogues.profiles: 사용되지 않은 Profile {sorted(unused_profile_ids)!r}"
        )
    for profile_id, profile in profile_by_id.items():
        provenance_types = {
            case.get("provenance", {}).get("type")
            for case in cases
            if case.get("profile_id") == profile_id
        }
        if provenance_types == {"synthetic"}:
            expected_usage = "synthetic_style_reference_only"
        elif provenance_types == {"game_capture"}:
            expected_usage = "game_fixture"
        else:
            expected_usage = "mixed"
        if profile.get("usage") != expected_usage:
            issues.append(
                f"dialogues.profiles[{profile_id!r}].usage: case 출처 구성과 다릅니다."
            )
    source_text_keys: set[str] = set()
    item_ids: set[str] = set()
    synthetic_counts: dict[tuple[str, str], int] = {}
    synthetic_case_count = 0
    tested_stage1_positions: set[int] = set()
    has_four_stage1_items = False
    has_full_stage2_mapping = False
    has_two_related_items = False
    for index, case in enumerate(cases):
        label = f"dialogues.cases[{index}]"
        source_text = case.get("source_text")
        source_text_key = (
            _normalized_text_key(source_text) if isinstance(source_text, str) else source_text
        )
        if source_text_key in source_text_keys:
            issues.append(f"{label}.source_text: 평가 원문은 서로 달라야 합니다.")
        source_text_keys.add(source_text_key)

        profile = profile_by_id.get(case.get("profile_id"))
        if profile is None:
            issues.append(f"{label}.profile_id: 정의되지 않은 Profile입니다.")
        elif profile.get("profile_name") != case.get("profile_name"):
            issues.append(f"{label}.profile_name: Profile 정의와 일치하지 않습니다.")
        elif _canonical_game_id(profile.get("game_id")) != _canonical_game_id(
            case.get("game_id")
        ):
            issues.append(f"{label}.game_id: Profile 정의와 일치하지 않습니다.")

        provenance = case.get("provenance", {})
        is_synthetic = (
            provenance.get("type") == "synthetic"
            and provenance.get("game_extracted") is False
        )
        if is_synthetic:
            synthetic_case_count += 1
            combination = (
                _canonical_game_id(case.get("game_id")),
                case.get("region_type"),
            )
            synthetic_counts[combination] = synthetic_counts.get(combination, 0) + 1

        if "PIPE-005" not in case.get("requirement_ids", []):
            issues.append(f"{label}.requirement_ids: PIPE-005가 필요합니다.")

        stage1_items = case.get("stage1_items", [])
        if len(stage1_items) == 4:
            has_four_stage1_items = True
        stage1_by_id = {item.get("item_id"): item for item in stage1_items}
        reused_item_ids = item_ids.intersection(stage1_by_id)
        if reused_item_ids:
            issues.append(
                f"{label}.stage1_items: fixture 전체에서 중복 ID "
                f"{sorted(reused_item_ids)!r}"
            )
        item_ids.update(stage1_by_id)
        for item_index, item in enumerate(stage1_items):
            surface = item.get("surface_text")
            if (
                isinstance(source_text, str)
                and isinstance(surface, str)
                and not _contains_lexical_span(source_text, surface)
            ):
                issues.append(
                    f"{label}.stage1_items[{item_index}].surface_text: 원문 span이어야 합니다."
                )

        details = case.get("stage2", {}).get("details", [])
        detail_ids = {detail.get("item_id") for detail in details}
        if stage1_items and detail_ids == set(stage1_by_id):
            has_full_stage2_mapping = True
        for detail_index, detail in enumerate(details):
            item = stage1_by_id.get(detail.get("item_id"))
            detail_surface = detail.get("surface_text")
            if detail.get("item_id") in stage1_by_id:
                tested_stage1_positions.add(
                    list(stage1_by_id).index(detail.get("item_id"))
                )
            if len(detail.get("related_items", [])) == 2:
                has_two_related_items = True
            if item is not None and detail_surface != item.get("surface_text"):
                issues.append(
                    f"{label}.stage2.details[{detail_index}]: item_id와 surface_text가 "
                    "같은 Stage 1 항목을 가리켜야 합니다."
                )

    expected_counts = {
        (game_id, region_type): EXPECTED_TRANSLATIONS_PER_COMBINATION
        for game_id in TARGET_GAMES
        for region_type in REQUIRED_REGION_TYPES
    }
    if synthetic_case_count != EXPECTED_SYNTHETIC_TRANSLATION_COUNT:
        issues.append(
            "dialogues: 합성 번역 case는 "
            f"{EXPECTED_SYNTHETIC_TRANSLATION_COUNT}개여야 합니다."
        )
    if synthetic_counts != expected_counts:
        issues.append("dialogues: 두 Profile x 네 Region의 13개 균형이 깨졌습니다.")
    if not has_four_stage1_items:
        issues.append("dialogues: Stage 1 최대 4개 경계 case가 필요합니다.")
    if not has_full_stage2_mapping or not {0, 1, 2, 3}.issubset(tested_stage1_positions):
        issues.append("dialogues: Stage 2 item mapping 경계 coverage가 부족합니다.")
    if not has_two_related_items:
        issues.append("dialogues: Stage 2 관련 항목 최대 2개 경계 case가 필요합니다.")
    return issues


def load_and_validate_fixture_bundle(
    root: Path, *, requirements_path: Path
) -> FixtureBundle:
    try:
        root = root.resolve()
    except (OSError, RuntimeError) as error:
        raise FixtureValidationError(
            [f"{root}: fixture root 경로를 해석할 수 없습니다: {error}"]
        ) from error
    schemas_root = root / "schemas"
    documents: dict[str, dict[str, Any]] = {}
    issues: list[str] = []

    for relative_path, schema_name in SCHEMA_BY_DOCUMENT.items():
        document_path = root / Path(*PurePosixPath(relative_path).parts)
        try:
            payload = _read_json(document_path)
        except FixtureValidationError as error:
            issues.extend(error.issues)
            continue
        documents[relative_path] = payload
        issues.extend(
            _validate_against_schema(
                document_path=document_path,
                payload=payload,
                schema_path=schemas_root / schema_name,
            )
        )

    if issues:
        raise FixtureValidationError(issues)

    manifest = documents["screenshots/manifest.json"]
    dialogues = documents["dialogues.json"]
    context_cases = documents["context_cases.json"]
    fixtures = manifest["fixtures"]
    dialogue_cases = dialogues["cases"]
    context_entries = context_cases["cases"]
    known_requirement_ids = _known_requirement_ids(requirements_path)

    issues.extend(_check_unique_ids(fixtures, "fixture_id", "screenshots.fixtures"))
    issues.extend(_check_unique_ids(dialogue_cases, "case_id", "dialogues.cases"))
    issues.extend(_check_unique_ids(context_entries, "case_id", "context_cases.cases"))
    case_id_overlap = {
        case["case_id"] for case in dialogue_cases
    }.intersection(case["case_id"] for case in context_entries)
    if case_id_overlap:
        issues.append(f"fixture 문서 간 중복 case ID {sorted(case_id_overlap)!r}")
    issues.extend(
        _check_requirement_references(
            fixtures, known_ids=known_requirement_ids, label="screenshots.fixtures"
        )
    )
    issues.extend(
        _check_requirement_references(
            dialogue_cases, known_ids=known_requirement_ids, label="dialogues.cases"
        )
    )
    issues.extend(
        _check_requirement_references(
            context_entries, known_ids=known_requirement_ids, label="context_cases.cases"
        )
    )
    issues.extend(_check_screenshot_files(root, fixtures))
    issues.extend(_check_region_bounds(fixtures))
    issues.extend(
        _check_dialogue_semantics(
            dialogue_cases,
            screenshot_regions=_screenshot_regions(fixtures),
        )
    )
    issues.extend(_check_dialogue_corpus_contract(dialogues))
    issues.extend(_check_context_references(context_entries))
    issues.extend(_check_context_fixture_contract(context_cases))

    if issues:
        raise FixtureValidationError(issues)
    return FixtureBundle(
        root,
        manifest,
        dialogues,
        context_cases,
        _fixture_set_sha256(root),
    )


def assess_phase0_gate(bundle: FixtureBundle) -> FixtureGateReport:
    fixtures = bundle.screenshot_manifest["fixtures"]
    dialogue_cases = bundle.dialogues["cases"]
    context_cases = bundle.context_cases["cases"]
    issues: list[str] = []

    if len(dialogue_cases) < 100:
        issues.append(f"번역 평가 문장은 100개 이상이어야 합니다(현재 {len(dialogue_cases)}개).")

    screenshot_regions = _screenshot_regions(fixtures)
    actual_dialogue_cases = [
        case
        for case in dialogue_cases
        if _is_actual_translation_case(case, screenshot_regions)
    ]
    if len(actual_dialogue_cases) < 100:
        issues.append(
            "실제 Screenshot에 연결된 번역 평가 문장은 100개 이상이어야 합니다"
            f"(현재 {len(actual_dialogue_cases)}개)."
        )

    target_fixtures = [
        fixture
        for fixture in fixtures
        if _canonical_game_id(fixture.get("game_id", "")) in TARGET_GAMES
    ]
    actual_target_fixtures = [
        fixture for fixture in target_fixtures if _is_actual_game_fixture(fixture)
    ]
    coverage = {
        (_canonical_game_id(fixture.get("game_id", "")), region.get("region_type"))
        for fixture in actual_target_fixtures
        for region in fixture.get("regions", [])
        if region.get("expectation") == "TEXT"
    }
    for game_id in sorted(TARGET_GAMES):
        missing = sorted(
            region_type
            for region_type in REQUIRED_REGION_TYPES
            if (game_id, region_type) not in coverage
        )
        if missing:
            issues.append(f"{game_id}: 실제 screenshot Region coverage 누락 {missing!r}")

    actual_translation_coverage = {
        (_canonical_game_id(case.get("game_id", "")), case.get("region_type"))
        for case in actual_dialogue_cases
    }
    for game_id in sorted(TARGET_GAMES):
        missing = sorted(
            region_type
            for region_type in REQUIRED_REGION_TYPES
            if (game_id, region_type) not in actual_translation_coverage
        )
        if missing:
            issues.append(f"{game_id}: 실제 번역 평가 coverage 누락 {missing!r}")

    negative_coverage = {
        tag
        for fixture in actual_target_fixtures
        for region in fixture.get("regions", [])
        for tag in region.get("tags", [])
        if (
            (tag in TEXT_DIFFICULTY_TAGS and region.get("expectation") == "TEXT")
            or (tag == "NO_TEXT" and region.get("expectation") == "NO_TEXT")
            or (tag == "BLACK_FRAME" and region.get("expectation") == "BLACK_FRAME")
        )
    }
    for accepted_tags in REQUIRED_NEGATIVE_TAG_GROUPS:
        if negative_coverage.isdisjoint(accepted_tags):
            issues.append(f"Negative fixture tag 누락: {sorted(accepted_tags)!r}")

    for fixture in target_fixtures:
        source = fixture.get("source", {})
        if source.get("license_checked") is not True:
            issues.append(f"{fixture.get('fixture_id')}: source license 확인이 필요합니다.")
        if source.get("material_type") != "GAME_CAPTURE":
            issues.append(f"{fixture.get('fixture_id')}: 실제 게임 capture 증명이 필요합니다.")
        if source.get("capture_origin") != "GAME_CLIENT":
            issues.append(f"{fixture.get('fixture_id')}: Game Client capture 출처가 필요합니다.")
        if source.get("usage_scope") == "SYNTHETIC":
            issues.append(f"{fixture.get('fixture_id')}: 실제 게임 자료의 사용 범위가 필요합니다.")
        if fixture.get("capture", {}).get("window_mode") == "SYNTHETIC":
            issues.append(f"{fixture.get('fixture_id')}: 실제 Window capture가 필요합니다.")
        if not fixture.get("captured_at"):
            issues.append(f"{fixture.get('fixture_id')}: captured_at 기록이 필요합니다.")

    return FixtureGateReport(
        ready=not issues,
        screenshot_count=len(fixtures),
        translation_case_count=len(dialogue_cases),
        actual_translation_case_count=len(actual_dialogue_cases),
        context_case_count=len(context_cases),
        issues=tuple(issues),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Phase 0 fixture 구조와 Gate를 검증합니다.")
    parser.add_argument("fixture_root", type=Path)
    parser.add_argument("--requirements", type=Path, required=True)
    parser.add_argument(
        "--require-gate",
        action="store_true",
        help="구조뿐 아니라 실제 Phase 0 coverage Gate도 강제합니다.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        bundle = load_and_validate_fixture_bundle(
            args.fixture_root,
            requirements_path=args.requirements,
        )
    except FixtureValidationError as error:
        for issue in error.issues:
            print(f"ERROR: {issue}")
        return 1

    report = assess_phase0_gate(bundle)
    print(
        "fixture schema/semantic validation passed: "
        f"screenshots={report.screenshot_count}, translations={report.translation_case_count}, "
        f"actual_translations={report.actual_translation_case_count}, "
        f"context_cases={report.context_case_count}, sha256={bundle.fixture_set_sha256}"
    )
    if not report.ready:
        for issue in report.issues:
            print(f"GATE: {issue}")
        return 2 if args.require_gate else 0
    print("Phase 0 fixture Gate passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
