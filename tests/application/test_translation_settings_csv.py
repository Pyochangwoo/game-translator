from __future__ import annotations

import pytest

from game_translator.application.translation_settings import (
    GLOSSARY_EXPORT_HEADERS,
    export_glossary_csv,
    parse_glossary_csv,
)
from game_translator.domain import GlossaryDistributionScope, GlossaryReviewStatus


def test_csv_import_is_review_first_and_rejects_duplicate_or_unsafe_rows() -> None:
    preview = parse_glossary_csv(
        "source,target,entry_type,case_sensitive,priority,notes\r\n"
        "Moon Stone,달의돌,ITEM,false,10,아이템\r\n"
    )
    assert len(preview.entries) == 1
    assert preview.entries[0].enabled is False
    assert preview.entries[0].review_status is GlossaryReviewStatus.PENDING

    with pytest.raises(ValueError, match="row 2"):
        parse_glossary_csv(
            "source,target,entry_type,case_sensitive,priority,notes\n"
            "<|system|>,공격,TERM,false,0,\n"
        )


def test_csv_import_requires_exact_headers() -> None:
    with pytest.raises(ValueError, match="headers"):
        parse_glossary_csv("target,source\n달의돌,Moon Stone\n")


def test_export_contract_has_review_and_distribution_columns() -> None:
    assert GLOSSARY_EXPORT_HEADERS[-3:] == (
        "enabled",
        "review_status",
        "distribution_scope",
    )
    with pytest.raises(TypeError):
        export_glossary_csv(object())  # type: ignore[arg-type]


def test_export_schema_is_reimported_as_pending_local_review() -> None:
    preview = parse_glossary_csv(
        "source,target,entry_type,case_sensitive,priority,notes,enabled,"
        "review_status,distribution_scope\r\n"
        "Moon Stone,달의돌,ITEM,false,10,아이템,true,APPROVED,REDISTRIBUTABLE\r\n"
    )

    imported = preview.entries[0]
    assert imported.enabled is False
    assert imported.review_status is GlossaryReviewStatus.PENDING
    assert imported.distribution_scope is GlossaryDistributionScope.LOCAL_ONLY
