from __future__ import annotations

import json
from pathlib import Path

import pytest

from game_translator.application.ports.translation import (
    ChatCompletionRequest,
    ChatMessage,
    ChatRole,
)
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.evaluation.phase5_replay import (
    _RepairFactory,
    replay_phase5_dialogues,
)


def test_replay_repair_never_retransmits_raw_output_or_app_ids() -> None:
    app_ids = (
        "request-private",
        "capture-private",
        "session-private",
        "region-private",
        "sentence-private",
        "item-private",
    )
    correlation = TranslationCorrelation(
        app_ids[0],
        app_ids[1],
        app_ids[2],
        TranslationStage.STAGE_1,
        (RegionSentenceCorrelation(app_ids[3], app_ids[4], (app_ids[5],)),),
    )
    original = ChatCompletionRequest(
        correlation,
        (ChatMessage(ChatRole.USER, "Translate this source text."),),
        {"type": "object"},
    )
    invalid_output = (
        '{"region_id":"region-private","translation":"sensitive-marker"}'
    )

    repaired = _RepairFactory().build(
        original,
        invalid_output=invalid_output,
        validation_errors=("item-private failed validation",),
    )

    assert repaired.messages[:-1] == original.messages
    assert repaired.messages[-1].role is ChatRole.USER
    assert all(message.role is not ChatRole.ASSISTANT for message in repaired.messages)
    assert all(invalid_output not in message.content for message in repaired.messages)
    assert all(
        app_id not in message.content
        for message in repaired.messages
        for app_id in app_ids
    )
    with pytest.raises(json.JSONDecodeError):
        json.loads(repaired.messages[-1].content)
    assert "{" not in repaired.messages[-1].content
    assert "}" not in repaired.messages[-1].content
    assert repaired.repair_attempt == 1


def test_replay_accepts_non_empty_canonical_glossary() -> None:
    fixture = {
        "cases": [
            {
                "case_id": "canonical-glossary-case",
                "source_text": "Mara says the gate is sealed.",
                "glossary": [
                    {
                        "source": "Mara",
                        "target": "마라",
                        "entry_type": "CHARACTER",
                    }
                ],
                "accepted_translations": ["마라는 문이 봉인되어 있다고 말한다."],
                "stage1_items": [
                    {
                        "item_id": "canonical-item-1",
                        "kind": "word",
                        "surface_text": "sealed",
                        "meaning": "봉인된",
                    }
                ],
                "stage2": {
                    "details": [
                        {
                            "item_id": "canonical-item-1",
                            "surface_text": "sealed",
                            "explanation": "이 문맥에서는 봉인되어 있다는 뜻이다.",
                            "related_items": [],
                        }
                    ]
                },
            }
        ]
    }

    summary = replay_phase5_dialogues(fixture)

    assert summary.case_count == 1
    assert summary.stage1_first_pass_successes == 1
    assert summary.stage2_first_pass_successes == 1
    assert summary.stage1_repair_successes == 1
    assert summary.stage2_repair_successes == 1
    assert summary.stage1_final_invalid == 1
    assert summary.stage2_final_invalid == 1
    assert summary.invalid_overlay_commits == 0
    assert summary.invalid_database_commits == 0


def test_all_synthetic_dialogues_replay_first_repair_and_invalid_paths() -> None:
    fixture_path = Path(__file__).parents[1] / "fixtures" / "dialogues.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))

    summary = replay_phase5_dialogues(fixture)

    assert summary.classification == "SYNTHETIC_NON_GATE"
    assert summary.model_inference is False
    assert summary.phase_5_actual_model_gate == "NOT_EVALUATED"
    assert summary.case_count == 104
    assert summary.stage1_first_pass_successes == 104
    assert summary.stage2_first_pass_successes == 104
    assert summary.stage1_repair_successes == 104
    assert summary.stage2_repair_successes == 104
    assert summary.stage1_final_invalid == 104
    assert summary.stage2_final_invalid == 104
    assert summary.invalid_overlay_commits == 0
    assert summary.invalid_database_commits == 0
    assert summary.gate_eligible is False
    assert summary.phase_gate_passed is None
