from __future__ import annotations

import copy
import hashlib
import json
import shutil
from pathlib import Path

import pytest
from PIL import Image

from game_translator.fixtures.validation import (
    FixtureValidationError,
    _safe_fixture_path,
    assess_phase0_gate,
    load_and_validate_fixture_bundle,
    main,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ROOT = ROOT / "tests" / "fixtures"
REQUIREMENTS_PATH = ROOT / "docs" / "requirements-v2.0.md"


def _copy_fixture_root(tmp_path: Path) -> Path:
    destination = tmp_path / "fixtures"
    shutil.copytree(FIXTURE_ROOT, destination)
    return destination


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _validate(fixture_root: Path):
    return load_and_validate_fixture_bundle(
        fixture_root,
        requirements_path=REQUIREMENTS_PATH,
    )


def _walk_json(value):
    yield value
    if isinstance(value, dict):
        for child in value.values():
            yield from _walk_json(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_json(child)


def _screenshot_fixture(image_path: str, sha256: str) -> dict:
    return {
        "fixture_id": "synthetic-screen-001",
        "requirement_ids": ["CAP-001", "OCR-003"],
        "game_id": "synthetic",
        "game_build": "fixture-v1",
        "image_path": image_path,
        "sha256": sha256,
        "capture": {
            "client_size": {"width": 800, "height": 600},
            "dpi": 96,
            "window_mode": "SYNTHETIC",
        },
        "source": {
            "material_type": "SYNTHETIC",
            "capture_origin": "SYNTHETIC_GENERATOR",
            "provenance": "validator unit test",
            "usage_scope": "SYNTHETIC",
            "license_checked": True,
        },
        "regions": [
            {
                "region_id": "dialogue-main",
                "region_type": "DIALOGUE",
                "normalized_roi": {"x": 0.1, "y": 0.6, "width": 0.8, "height": 0.2},
                "pixel_roi": {"x": 80, "y": 360, "width": 640, "height": 120},
                "expectation": "TEXT",
                "expected_ocr": {
                    "lines": ["The gate is open."],
                    "normalized_text": "The gate is open.",
                },
                "tags": ["NORMAL"],
            }
        ],
    }


def test_canonical_fixture_bundle_is_structurally_valid_but_not_at_real_game_gate() -> None:
    bundle = _validate(FIXTURE_ROOT)
    report = assess_phase0_gate(bundle)

    assert report.translation_case_count == 104
    assert report.actual_translation_case_count == 0
    assert report.context_case_count == 30
    assert report.screenshot_count == 0
    assert len(bundle.fixture_set_sha256) == 64
    assert int(bundle.fixture_set_sha256, 16) >= 0
    assert bundle.fixture_set_sha256 == (
        FIXTURE_ROOT / "fixture-set.sha256"
    ).read_text(encoding="utf-8").strip()
    assert not report.ready
    assert any("screenshot Region coverage" in issue for issue in report.issues)


def test_fixture_set_fingerprint_is_independent_of_json_line_endings(
    tmp_path: Path,
) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    before = _validate(fixture_root).fixture_set_sha256
    path = fixture_root / "schemas" / "dialogues.schema.json"
    contents = path.read_text(encoding="utf-8")
    path.write_bytes(contents.replace("\r\n", "\n").replace("\n", "\r\n").encode())

    assert _validate(fixture_root).fixture_set_sha256 == before


def test_cli_exit_codes_distinguish_valid_pending_and_invalid(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    common_args = [str(FIXTURE_ROOT), "--requirements", str(REQUIREMENTS_PATH)]
    assert main(common_args) == 0
    assert "validation passed" in capsys.readouterr().out

    assert main([*common_args, "--require-gate"]) == 2
    assert "GATE:" in capsys.readouterr().out

    fixture_root = _copy_fixture_root(tmp_path)
    (fixture_root / "context_cases.json").write_text("{NaN}", encoding="utf-8")
    assert main([str(fixture_root), "--requirements", str(REQUIREMENTS_PATH)]) == 1
    assert "ERROR:" in capsys.readouterr().out


def test_fixture_path_rejects_traversal_symlink_escape_and_symlink_loop(
    tmp_path: Path,
) -> None:
    fixture_root = tmp_path / "fixtures"
    fixture_root.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"outside")

    assert _safe_fixture_path(fixture_root, "../outside.png") is None

    escape = fixture_root / "escape.png"
    loop = fixture_root / "loop.png"
    try:
        escape.symlink_to(outside)
        loop.symlink_to(loop)
    except OSError as error:
        pytest.skip(f"symlink creation is unavailable: {error}")

    assert _safe_fixture_path(fixture_root, "escape.png") is None
    assert _safe_fixture_path(fixture_root, "loop.png") is None


def test_cli_rejects_fixture_root_symlink_loop_without_traceback(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    loop_root = tmp_path / "loop-root"
    try:
        loop_root.symlink_to(loop_root, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"directory symlink creation is unavailable: {error}")

    assert main([str(loop_root), "--requirements", str(REQUIREMENTS_PATH)]) == 1
    assert "fixture root 경로를 해석할 수 없습니다" in capsys.readouterr().out


def test_every_explicit_schema_object_rejects_unknown_fields() -> None:
    for schema_path in sorted((FIXTURE_ROOT / "schemas").glob("*.schema.json")):
        schema = _read_json(schema_path)
        explicit_objects = [
            node
            for node in _walk_json(schema)
            if isinstance(node, dict) and node.get("type") == "object"
        ]
        assert explicit_objects
        assert all(node.get("additionalProperties") is False for node in explicit_objects)


def test_broken_local_schema_reference_is_rejected_even_for_empty_array(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    schema_path = fixture_root / "schemas" / "screenshots.schema.json"
    schema = _read_json(schema_path)
    schema["properties"]["fixtures"]["items"]["$ref"] = "#/$defs/does-not-exist"
    _write_json(schema_path, schema)

    with pytest.raises(FixtureValidationError, match=r"존재하지 않는 local \$ref"):
        _validate(fixture_root)

    assert (
        main([str(fixture_root), "--requirements", str(REQUIREMENTS_PATH)]) == 1
    )
    assert "ERROR:" in capsys.readouterr().out


def test_duplicate_case_id_and_unknown_requirement_are_rejected(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "dialogues.json"
    payload = _read_json(path)
    duplicate = copy.deepcopy(payload["cases"][0])
    duplicate["source_text"] = "A deliberately different sentence with a reused ID."
    duplicate["requirement_ids"] = ["UNKNOWN-999"]
    payload["cases"].append(duplicate)
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    message = str(caught.value)
    assert "중복 ID" in message
    assert "알 수 없는 요구사항" in message


def test_screenshot_hash_and_roi_are_verified_beyond_json_schema(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    image_path = fixture_root / "screenshots" / "synthetic-screen.png"
    Image.new("RGB", (800, 600), color="black").save(image_path)
    image_bytes = image_path.read_bytes()
    manifest_path = fixture_root / "screenshots" / "manifest.json"
    manifest = _read_json(manifest_path)
    fixture = _screenshot_fixture(
        "screenshots/synthetic-screen.png",
        hashlib.sha256(image_bytes).hexdigest(),
    )
    manifest["fixtures"].append(fixture)
    _write_json(manifest_path, manifest)

    bundle = _validate(fixture_root)
    assert len(bundle.screenshot_manifest["fixtures"]) == 1

    fixture["sha256"] = "0" * 64
    fixture["regions"][0]["normalized_roi"] = {
        "x": 0.8,
        "y": 0.6,
        "width": 0.3,
        "height": 0.2,
    }
    _write_json(manifest_path, manifest)
    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    assert "실제 SHA-256" in str(caught.value)
    assert "Client Area 범위" in str(caught.value)


def test_ocr_lines_must_normalize_to_recorded_text(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    image_path = fixture_root / "screenshots" / "synthetic-screen.png"
    Image.new("RGB", (800, 600), color="black").save(image_path)
    manifest_path = fixture_root / "screenshots" / "manifest.json"
    manifest = _read_json(manifest_path)
    fixture = _screenshot_fixture(
        "screenshots/synthetic-screen.png",
        hashlib.sha256(image_path.read_bytes()).hexdigest(),
    )
    fixture["regions"][0]["expected_ocr"] = {
        "lines": ["The gate ", " is open ."],
        "normalized_text": "A different sentence.",
    }
    manifest["fixtures"].append(fixture)
    _write_json(manifest_path, manifest)

    with pytest.raises(FixtureValidationError, match="lines 정규화 결과"):
        _validate(fixture_root)


def test_duplicate_roi_is_rejected(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    image_path = fixture_root / "screenshots" / "synthetic-screen.png"
    Image.new("RGB", (800, 600), color="black").save(image_path)
    manifest_path = fixture_root / "screenshots" / "manifest.json"
    manifest = _read_json(manifest_path)
    fixture = _screenshot_fixture(
        "screenshots/synthetic-screen.png",
        hashlib.sha256(image_path.read_bytes()).hexdigest(),
    )
    duplicate = copy.deepcopy(fixture["regions"][0])
    duplicate["region_id"] = "dialogue-copy"
    fixture["regions"].append(duplicate)
    manifest["fixtures"].append(fixture)
    _write_json(manifest_path, manifest)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    message = str(caught.value)
    assert "normalized_roi: fixture 안에서 중복" in message


def test_negative_tags_require_matching_expectation(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    image_path = fixture_root / "screenshots" / "synthetic-screen.png"
    Image.new("RGB", (800, 600), color="black").save(image_path)
    manifest_path = fixture_root / "screenshots" / "manifest.json"
    manifest = _read_json(manifest_path)
    fixture = _screenshot_fixture(
        "screenshots/synthetic-screen.png",
        hashlib.sha256(image_path.read_bytes()).hexdigest(),
    )
    fixture["regions"][0]["expectation"] = "NO_TEXT"
    fixture["regions"][0]["expected_ocr"] = {"lines": [], "normalized_text": ""}
    fixture["regions"][0]["tags"] = [
        "NO_TEXT",
        "BLACK_FRAME",
        "LOW_CONTRAST",
    ]
    manifest["fixtures"].append(fixture)
    _write_json(manifest_path, manifest)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    message = str(caught.value)
    assert "BLACK_FRAME" in message
    assert "TEXT" in message


def test_non_finite_json_number_is_rejected(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    manifest_path = fixture_root / "screenshots" / "manifest.json"
    image_path = fixture_root / "screenshots" / "synthetic-screen.png"
    Image.new("RGB", (800, 600), color="black").save(image_path)
    manifest = _read_json(manifest_path)
    fixture = _screenshot_fixture(
        "screenshots/synthetic-screen.png",
        hashlib.sha256(image_path.read_bytes()).hexdigest(),
    )
    fixture["regions"][0]["normalized_roi"]["x"] = float("nan")
    manifest["fixtures"].append(fixture)
    _write_json(manifest_path, manifest)

    with pytest.raises(FixtureValidationError, match="비표준 숫자"):
        _validate(fixture_root)


def test_duplicate_json_object_key_is_rejected(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "screenshots" / "manifest.json"
    contents = path.read_text(encoding="utf-8")
    path.write_text(
        contents.replace(
            '"schema_version": 1,',
            '"schema_version": 999,\n  "schema_version": 1,',
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(FixtureValidationError, match="중복 object key"):
        _validate(fixture_root)


def test_screenshot_must_decode_and_match_recorded_client_size(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    image_path = fixture_root / "screenshots" / "synthetic-screen.png"
    Image.new("RGB", (10, 10), color="black").save(image_path)
    manifest_path = fixture_root / "screenshots" / "manifest.json"
    manifest = _read_json(manifest_path)
    manifest["fixtures"].append(
        _screenshot_fixture(
            "screenshots/synthetic-screen.png",
            hashlib.sha256(image_path.read_bytes()).hexdigest(),
        )
    )
    _write_json(manifest_path, manifest)

    with pytest.raises(FixtureValidationError, match="실제 이미지 크기"):
        _validate(fixture_root)

    invalid_bytes = b"not an image"
    image_path.write_bytes(invalid_bytes)
    manifest["fixtures"][0]["sha256"] = hashlib.sha256(invalid_bytes).hexdigest()
    _write_json(manifest_path, manifest)
    with pytest.raises(FixtureValidationError, match="파일을 읽을 수 없습니다"):
        _validate(fixture_root)


def test_manifest_cannot_register_same_image_path_twice(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    image_path = fixture_root / "screenshots" / "synthetic-screen.png"
    Image.new("RGB", (800, 600), color="black").save(image_path)
    manifest_path = fixture_root / "screenshots" / "manifest.json"
    manifest = _read_json(manifest_path)
    fixture = _screenshot_fixture(
        "screenshots/synthetic-screen.png",
        hashlib.sha256(image_path.read_bytes()).hexdigest(),
    )
    duplicate = copy.deepcopy(fixture)
    duplicate["fixture_id"] = "synthetic-screen-002"
    duplicate["image_path"] = "screenshots/./synthetic-screen.png"
    manifest["fixtures"].extend([fixture, duplicate])
    _write_json(manifest_path, manifest)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    message = str(caught.value)
    assert "중복 이미지 경로" in message


def test_target_game_synthetic_screenshot_cannot_satisfy_gate(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    image_path = fixture_root / "screenshots" / "synthetic-screen.png"
    Image.new("RGB", (800, 600), color="black").save(image_path)
    manifest_path = fixture_root / "screenshots" / "manifest.json"
    manifest = _read_json(manifest_path)
    fixture = _screenshot_fixture(
        "screenshots/synthetic-screen.png",
        hashlib.sha256(image_path.read_bytes()).hexdigest(),
    )
    fixture["game_id"] = "pokemon-insurgence"
    manifest["fixtures"].append(fixture)
    _write_json(manifest_path, manifest)

    report = assess_phase0_gate(_validate(fixture_root))

    assert not report.ready
    assert any("실제 게임 capture 증명" in issue for issue in report.issues)
    assert any("Game Client capture 출처" in issue for issue in report.issues)
    assert any("실제 게임 자료의 사용 범위" in issue for issue in report.issues)
    assert any("실제 Window capture" in issue for issue in report.issues)
    assert any("captured_at" in issue for issue in report.issues)


def test_invalid_rfc3339_capture_timestamp_is_rejected(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    image_path = fixture_root / "screenshots" / "synthetic-screen.png"
    Image.new("RGB", (800, 600), color="black").save(image_path)
    manifest_path = fixture_root / "screenshots" / "manifest.json"
    manifest = _read_json(manifest_path)
    fixture = _screenshot_fixture(
        "screenshots/synthetic-screen.png",
        hashlib.sha256(image_path.read_bytes()).hexdigest(),
    )
    fixture["captured_at"] = "not-a-date"
    manifest["fixtures"].append(fixture)
    _write_json(manifest_path, manifest)

    with pytest.raises(FixtureValidationError, match="date-time"):
        _validate(fixture_root)


def test_dialogue_screenshot_reference_must_exist(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "dialogues.json"
    payload = _read_json(path)
    payload["cases"][0]["screenshot_fixture_id"] = "missing-screen"
    payload["cases"][0]["screenshot_region_id"] = "dialogue-main"
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError, match="알 수 없는 Region 참조"):
        _validate(fixture_root)


def test_dialogue_screenshot_reference_must_match_region_and_ocr(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    image_path = fixture_root / "screenshots" / "synthetic-screen.png"
    Image.new("RGB", (800, 600), color="black").save(image_path)
    manifest_path = fixture_root / "screenshots" / "manifest.json"
    manifest = _read_json(manifest_path)
    fixture = _screenshot_fixture(
        "screenshots/synthetic-screen.png",
        hashlib.sha256(image_path.read_bytes()).hexdigest(),
    )
    fixture["game_id"] = "pokemon-insurgence"
    fixture["regions"][0]["region_type"] = "BATTLE"
    manifest["fixtures"].append(fixture)
    _write_json(manifest_path, manifest)

    dialogue_path = fixture_root / "dialogues.json"
    dialogues = _read_json(dialogue_path)
    dialogues["cases"][0]["screenshot_fixture_id"] = fixture["fixture_id"]
    dialogues["cases"][0]["screenshot_region_id"] = fixture["regions"][0]["region_id"]
    _write_json(dialogue_path, dialogues)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    assert "region_type과 일치하지 않습니다" in str(caught.value)
    assert "OCR 정답과 일치하지 않습니다" in str(caught.value)


def test_stage2_details_must_map_every_stage1_item(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "dialogues.json"
    payload = _read_json(path)
    payload["cases"][0]["stage2"]["details"].pop()
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError, match="정확히 대응"):
        _validate(fixture_root)


def test_stage1_surface_is_lexical_span_and_not_proper_noun_glossary(
    tmp_path: Path,
) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "dialogues.json"
    payload = _read_json(path)
    case = payload["cases"][1]
    case["glossary"] = [
        {"source": "scouts", "target": "정찰대", "entry_type": "CHARACTER"}
    ]
    item = next(item for item in case["stage1_items"] if item["surface_text"] == "scouts")
    detail = next(
        detail for detail in case["stage2"]["details"] if detail["item_id"] == item["item_id"]
    )
    item["surface_text"] = "out"
    detail["surface_text"] = "out"
    case["glossary"][0]["source"] = "out"
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    message = str(caught.value)
    assert "독립된 어휘 span" in message
    assert "고유명사 Glossary" in message


def test_stage1_and_related_surfaces_are_distinct(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "dialogues.json"
    payload = _read_json(path)
    case = payload["cases"][0]
    first_item, second_item = case["stage1_items"][:2]
    second_item["surface_text"] = first_item["surface_text"].upper()
    second_item["meaning"] = first_item["meaning"]
    second_detail = next(
        detail
        for detail in case["stage2"]["details"]
        if detail["item_id"] == second_item["item_id"]
    )
    second_detail["surface_text"] = second_item["surface_text"]
    first_detail = case["stage2"]["details"][0]
    first_detail["related_items"][1]["surface_text"] = first_detail["related_items"][0][
        "surface_text"
    ].upper()
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    message = str(caught.value)
    assert "stage1_items: surface_text가 중복" in message
    assert "related_items: surface_text가 중복" in message


def test_synthetic_translation_balance_and_boundaries_are_locked(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "dialogues.json"
    payload = _read_json(path)
    first_case = payload["cases"][0]
    first_case["region_type"] = "CHOICE"
    removed_item = first_case["stage1_items"].pop()
    first_case["stage2"]["details"] = [
        detail
        for detail in first_case["stage2"]["details"]
        if detail["item_id"] != removed_item["item_id"]
    ]
    first_case["stage2"]["details"][0]["related_items"] = first_case["stage2"][
        "details"
    ][0]["related_items"][:1]
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    message = str(caught.value)
    assert "13개 균형" in message
    assert "최대 4개 경계" in message
    assert "최대 2개 경계" in message


def test_stage2_explanation_and_difference_must_be_sentences(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "dialogues.json"
    payload = _read_json(path)
    first_detail = payload["cases"][0]["stage2"]["details"][0]
    first_detail["explanation"] = "fragment"
    first_detail["related_items"][0]["difference"] = "fragment"
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    assert "1~2문장" in str(caught.value)
    assert "정확히 한 문장" in str(caught.value)


def test_stage2_legacy_aliases_cannot_replace_surface_and_explanation(
    tmp_path: Path,
) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "dialogues.json"
    payload = _read_json(path)
    detail = payload["cases"][0]["stage2"]["details"][0]
    detail["stage1_surface_text"] = detail.pop("surface_text")
    detail["explanation_must_preserve"] = [detail.pop("explanation")]
    related = detail["related_items"][0]
    related["text"] = related.pop("surface_text")
    payload["cases"][0]["stage2"]["expected_related_items"] = []
    payload["cases"][0]["reference_translations"] = ["legacy alias"]
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    message = str(caught.value)
    assert "stage1_surface_text" in message
    assert "explanation_must_preserve" in message
    assert "expected_related_items" in message
    assert "reference_translations" in message
    assert "surface_text' is a required property" in message
    assert "explanation' is a required property" in message


def test_normalized_duplicate_source_and_profile_game_mismatch_are_rejected(
    tmp_path: Path,
) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "dialogues.json"
    payload = _read_json(path)
    payload["cases"][1]["source_text"] = (
        "  " + payload["cases"][0]["source_text"].upper() + "  "
    )
    payload["profiles"][0]["game_id"] = "pokemon_xenoverse"
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    message = str(caught.value)
    assert "평가 원문은 서로 달라야" in message
    assert "Profile 정의와 일치하지 않습니다" in message


def test_dialogue_profiles_are_exactly_the_two_used_target_profiles(
    tmp_path: Path,
) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "dialogues.json"
    payload = _read_json(path)
    extra = copy.deepcopy(payload["profiles"][0])
    extra["profile_id"] = "unused_profile"
    payload["profiles"].append(extra)
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    message = str(caught.value)
    assert "두 대상 게임 Profile만 정확히" in message
    assert "사용되지 않은 Profile" in message


def test_dialogue_corpus_provenance_matches_case_provenance(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "dialogues.json"
    payload = _read_json(path)
    payload["provenance"]["type"] = "game_capture"
    payload["provenance"]["game_extracted"] = True
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError, match="case 출처 구성"):
        _validate(fixture_root)


def test_translation_oracle_cannot_accept_and_forbid_same_answer(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "dialogues.json"
    payload = _read_json(path)
    accepted = payload["cases"][0]["accepted_translations"][0]
    payload["cases"][0]["accepted_translations"].append(f"  {accepted}  ")
    payload["cases"][0]["forbidden_mistranslations"].append(f"  {accepted}  ")
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    message = str(caught.value)
    assert "accepted_translations: 정규화 후 중복" in message
    assert "accepted translation" in message


def test_translation_case_requires_learning_items_and_forbidden_oracle(
    tmp_path: Path,
) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "dialogues.json"
    payload = _read_json(path)
    payload["cases"][0]["forbidden_mistranslations"] = []
    payload["cases"][0]["stage1_items"] = []
    payload["cases"][0]["stage2"]["details"] = []
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    message = str(caught.value)
    assert "forbidden_mistranslations" in message
    assert "stage1_items" in message


def test_context_pair_reference_must_be_mutual(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "context_cases.json"
    payload = _read_json(path)
    payload["cases"][0]["paired_case_id"] = payload["cases"][0]["case_id"]
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError, match="pair 상호 참조"):
        _validate(fixture_root)


def test_context_comparison_references_paired_negative_case(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "context_cases.json"
    payload = _read_json(path)
    case = next(
        case for case in payload["cases"] if case["context_free_comparison_case_id"]
    )
    case["context_free_comparison_case_id"] = case["case_id"]
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError, match="같은 pair의 negative case"):
        _validate(fixture_root)


def test_context_expected_and_excluded_ids_partition_previous_sentences(
    tmp_path: Path,
) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "context_cases.json"
    payload = _read_json(path)
    case = next(case for case in payload["cases"] if case["excluded_context_sentence_ids"])
    case["excluded_context_sentence_ids"].pop()
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError, match="없는 이전 문장"):
        _validate(fixture_root)


def test_context_reset_events_must_match_case_state(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "context_cases.json"
    payload = _read_json(path)
    session_case = next(
        case
        for case in payload["cases"]
        if any(event["event_type"] == "SESSION_CHANGED" for event in case["events"])
    )
    session_case["events"][0]["from_session_id"] = "unrelated-session"
    timeout_case = next(
        case
        for case in payload["cases"]
        if any(event["event_type"] == "INACTIVITY_TIMEOUT" for event in case["events"])
    )
    timeout_case["events"][0]["elapsed_seconds"] = 1
    timeout_case["elapsed_seconds_since_previous"] = 1
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    assert "Session 변경 계약" in str(caught.value)
    assert "비활성 Timeout 계약" in str(caught.value)


def test_context_oracle_derives_timeout_enabled_session_budget_and_dedup(
    tmp_path: Path,
) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "context_cases.json"
    payload = _read_json(path)
    by_role = {case["pair_role"]: case for case in payload["cases"]}

    by_role["WITHIN_INACTIVITY_THRESHOLD"]["elapsed_seconds_since_previous"] = 301

    disabled_case = by_role["DISABLED_REGION_NEGATIVE"]
    disabled_case["expected_context_sentence_ids"] = [
        disabled_case["previous"][1]["sentence_id"]
    ]
    disabled_case["excluded_context_sentence_ids"] = [
        disabled_case["previous"][0]["sentence_id"]
    ]

    by_role["SAME_SESSION_CONTROL"]["previous"][0]["session_id"] = "other-session"
    by_role["TOKEN_BUDGET_SUFFICIENT"]["context_policy"]["token_budget"] = 1
    by_role["TOKEN_BUDGET_TRIM_NEGATIVE"]["context_policy"]["token_budget"] = 1200

    duplicate_case = by_role["NORMALIZED_DUPLICATE_ONCE"]
    duplicate_case["expected_context_sentence_ids"] = [
        entry["sentence_id"] for entry in duplicate_case["previous"]
    ]
    duplicate_case["excluded_context_sentence_ids"] = []
    duplicate_case["expected_normalized_context_counts"] = {
        "wait by the north gate.": 2
    }
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    message = str(caught.value)
    assert "비활성 시간과 Timeout event" in message
    assert "Disabled Region" in message
    assert "다른 Session" in message
    assert "Token budget 기반" in message
    assert "정규화 중복 문장은 한 번만" in message
    assert "정규화 중복은 최초 관측만" in message


def test_context_roles_require_oracle_metadata_and_region_conditions(
    tmp_path: Path,
) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "context_cases.json"
    payload = _read_json(path)
    by_role = {case["pair_role"]: case for case in payload["cases"]}

    token_case = by_role["TOKEN_BUDGET_TRIM_NEGATIVE"]
    for entry in token_case["previous"]:
        entry.pop("estimated_context_tokens")

    duplicate_case = by_role["NORMALIZED_DUPLICATE_ONCE"]
    duplicate_case.pop("expected_normalized_context_counts")
    for entry in duplicate_case["previous"]:
        entry.pop("normalized_source")
        entry.pop("ocr_observation_order")

    multi_region_case = by_role["DEFAULT_AND_ADDITIONAL_ENABLED"]
    for entry in multi_region_case["previous"]:
        entry.pop("processing_order")

    by_role["DIALOGUE_TO_CHOICE"]["previous"][0]["region_type"] = "BATTLE"
    by_role["HISTORY_ZERO_NEGATIVE"]["context_policy"]["history_limit"] = 1
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    message = str(caught.value)
    assert "문장별 token 추정치" in message
    assert "OCR 정규화 case의 oracle metadata" in message
    assert "OCR 관측 순서 1, 2" in message
    assert "Multi Region 처리 순서 oracle" in message
    assert "고정 role 조건" in message
    assert "고정 policy 경계" in message


def test_optional_token_estimates_do_not_override_reset_or_default_off(
    tmp_path: Path,
) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "context_cases.json"
    payload = _read_json(path)
    roles = {
        "BATTLE_DEFAULT_OFF_NEGATIVE",
        "MANUAL_RESET_NEGATIVE",
        "INACTIVITY_RESET_NEGATIVE",
    }
    for case in payload["cases"]:
        if case["pair_role"] in roles:
            for entry in case["previous"]:
                entry["estimated_context_tokens"] = 1
    _write_json(path, payload)

    _validate(fixture_root)


def test_context_baseline_count_and_pair_current_source_are_locked(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "context_cases.json"
    payload = _read_json(path)
    payload["cases"] = payload["cases"][:2]
    payload["cases"][1]["current"]["source"] = "An unrelated sentence."
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    assert "30개" in str(caught.value)
    assert "현재 원문이 서로 다릅니다" in str(caught.value)


def test_context_metadata_matches_case_material_provenance(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "context_cases.json"
    payload = _read_json(path)
    payload["fixture_metadata"].update(
        {
            "status": "FROZEN_GAME_GATE",
            "source_type": "GAME_CAPTURE",
            "actual_game_material": True,
            "phase_gate_eligible": True,
        }
    )
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError, match="case 자료 구성"):
        _validate(fixture_root)


def test_each_context_pair_requires_one_negative_and_one_control(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "context_cases.json"
    payload = _read_json(path)
    first_pair_id = payload["cases"][0]["pair_id"]
    first_pair = [case for case in payload["cases"] if case["pair_id"] == first_pair_id]
    second_pair_id = next(
        case["pair_id"] for case in payload["cases"] if case["pair_id"] != first_pair_id
    )
    second_pair = [case for case in payload["cases"] if case["pair_id"] == second_pair_id]
    for case in first_pair:
        case["negative_case"] = False
    for case in second_pair:
        case["negative_case"] = True
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError, match="negative/control이 하나씩"):
        _validate(fixture_root)


def test_context_pair_role_distribution_is_locked(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "context_cases.json"
    payload = _read_json(path)
    case = next(
        case
        for case in payload["cases"]
        if case["pair_role"] == "CHOICE_USES_DIALOGUE_CONTROL"
    )
    case["pair_role"] = "CONTEXT_ON"
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError, match="pair role 분포"):
        _validate(fixture_root)


def test_context_pair_roles_bind_negative_direction_and_reset_event(
    tmp_path: Path,
) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "context_cases.json"
    payload = _read_json(path)
    session_case = next(
        case for case in payload["cases"] if case["pair_role"] == "SESSION_RESET_NEGATIVE"
    )
    manual_case = next(
        case for case in payload["cases"] if case["pair_role"] == "MANUAL_RESET_NEGATIVE"
    )
    session_case["pair_role"], manual_case["pair_role"] = (
        manual_case["pair_role"],
        session_case["pair_role"],
    )
    first_pair = [
        case for case in payload["cases"] if case["pair_id"] == "ctx-pronoun-pair-001"
    ]
    first_pair[0]["negative_case"], first_pair[1]["negative_case"] = (
        first_pair[1]["negative_case"],
        first_pair[0]["negative_case"],
    )
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError, match="고정 역할 계약"):
        _validate(fixture_root)


def test_normalized_context_count_oracle_matches_selected_sentences(
    tmp_path: Path,
) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "context_cases.json"
    payload = _read_json(path)
    case = next(
        case
        for case in payload["cases"]
        if "expected_normalized_context_counts" in case
    )
    case["expected_normalized_context_counts"] = {"unrelated normalized key": 10}
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError, match="normalized_source 집계"):
        _validate(fixture_root)


def test_context_normalized_source_is_derived_from_source(tmp_path: Path) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "context_cases.json"
    payload = _read_json(path)
    case = next(
        case
        for case in payload["cases"]
        if "expected_normalized_context_counts" in case
    )
    selected_id = case["expected_context_sentence_ids"][0]
    entry = next(
        entry for entry in case["previous"] if entry["sentence_id"] == selected_id
    )
    entry["normalized_source"] = "fabricated"
    case["expected_normalized_context_counts"] = {"fabricated": 1}
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError, match="source 정규화 결과"):
        _validate(fixture_root)


def test_context_dedup_pair_contains_duplicate_and_distinct_controls(
    tmp_path: Path,
) -> None:
    fixture_root = _copy_fixture_root(tmp_path)
    path = fixture_root / "context_cases.json"
    payload = _read_json(path)
    by_role = {case["pair_role"]: case for case in payload["cases"]}
    duplicate_case = by_role["NORMALIZED_DUPLICATE_ONCE"]
    duplicate_case["previous"][1]["source"] = "A completely different line."
    duplicate_case["previous"][1]["normalized_source"] = "a completely different line."
    distinct_case = by_role["DISTINCT_TEXT_NEGATIVE_CONTROL"]
    distinct_case["previous"][1]["source"] = distinct_case["previous"][0]["source"]
    distinct_case["previous"][1]["normalized_source"] = distinct_case["previous"][0][
        "normalized_source"
    ]
    _write_json(path, payload)

    with pytest.raises(FixtureValidationError) as caught:
        _validate(fixture_root)

    message = str(caught.value)
    assert "정규화 중복 원문 변형" in message
    assert "서로 다른 정규화 문장 control" in message
