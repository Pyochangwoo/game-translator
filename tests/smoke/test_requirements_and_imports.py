import ast
import importlib
from pathlib import Path

from game_translator.fixtures.validation import load_and_validate_fixture_bundle

ROOT = Path(__file__).resolve().parents[2]


def test_fixture_files_are_valid_and_reference_known_requirements() -> None:
    bundle = load_and_validate_fixture_bundle(
        ROOT / "tests" / "fixtures",
        requirements_path=ROOT / "docs" / "requirements-v2.0.md",
    )
    assert len(bundle.dialogues["cases"]) >= 100
    assert len(bundle.context_cases["cases"]) >= 1


def test_phase_zero_quality_and_performance_contract_is_fully_numeric() -> None:
    performance_contract = (ROOT / "docs" / "performance-slo.md").read_text(encoding="utf-8")
    requirements = (ROOT / "docs" / "requirements-v2.0.md").read_text(encoding="utf-8")
    data_model = (ROOT / "docs" / "data-model.md").read_text(encoding="utf-8")

    for expected in (
        "warm-up 3회",
        "총 3개 Enabled Region",
        "normalized exact match는 95% 이상",
        "전체 합격률은 90% 이상",
        "중대 오역은 0건",
        "최종 실패율 1% 이하",
    ):
        assert expected in performance_contract
    assert "Rubric 합격률 ≥ 90%" in requirements
    for metric in ("stage1_ai_ms", "stage2_ai_ms", "generated_tokens", "tokens_per_second"):
        assert metric in performance_contract
        assert metric in data_model


def test_domain_and_application_do_not_import_framework_adapters() -> None:
    forbidden = {"PySide6", "sqlalchemy", "pydantic", "httpx", "win32gui", "win32api"}
    for package in ("domain", "application"):
        for path in (ROOT / "src/game_translator" / package).rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            imported: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split(".")[0])
            assert not (imported & forbidden), f"{path}: {imported & forbidden}"


def test_package_entrypoint_imports_without_starting_the_app() -> None:
    module = importlib.import_module("game_translator.bootstrap.application")
    assert callable(module.main)
