import pytest

from game_translator.domain.models import NormalizedRect, RegionType, RelatedRelation


def test_normalized_rect_accepts_region_inside_client_area() -> None:
    rect = NormalizedRect(x=0.07, y=0.69, width=0.86, height=0.24)
    assert rect.x + rect.width <= 1
    assert rect.y + rect.height <= 1


@pytest.mark.parametrize(
    "values",
    [
        (-0.1, 0, 0.5, 0.5),
        (0, 0, 0, 0.5),
        (0.8, 0, 0.3, 0.5),
        (0, 0.9, 0.5, 0.2),
    ],
)
def test_normalized_rect_rejects_invalid_region(values: tuple[float, ...]) -> None:
    with pytest.raises(ValueError):
        NormalizedRect(*values)


def test_mvp_enums_are_intentionally_bounded() -> None:
    assert RegionType.DIALOGUE.value == "DIALOGUE"
    assert {relation.value for relation in RelatedRelation} == {
        "NEAR_SYNONYM",
        "ALTERNATIVE_EXPRESSION",
    }

