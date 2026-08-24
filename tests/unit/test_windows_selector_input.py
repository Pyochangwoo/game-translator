from threading import Event, get_ident

import pytest

from game_translator.application.selector_input import RegionSelectorInput
from game_translator.infrastructure.native.windows.selector_input import (
    WindowsRegionSelectorInputSource,
    _SelectorInputEdges,
)


def test_selector_input_waits_for_opener_modifiers_to_be_released() -> None:
    edges = _SelectorInputEdges()

    assert (
        edges.update(
            frozenset(
                {RegionSelectorInput.CONTROL, RegionSelectorInput.SHIFT}
            )
        )
        is None
    )
    assert edges.update(frozenset({RegionSelectorInput.SHIFT})) is None
    assert edges.update(frozenset()) is None
    assert (
        edges.update(frozenset({RegionSelectorInput.NUMBER_2}))
        is RegionSelectorInput.NUMBER_2
    )


def test_selector_input_uses_escape_before_simultaneous_choice() -> None:
    edges = _SelectorInputEdges()
    edges.update(frozenset())

    selected = edges.update(
        frozenset(
            {RegionSelectorInput.ESCAPE, RegionSelectorInput.NUMBER_1}
        )
    )

    assert selected is RegionSelectorInput.ESCAPE


class FakeAsyncKeyApi:
    def __init__(self) -> None:
        self.factory_thread_id = get_ident()
        self.down: frozenset[RegionSelectorInput] = frozenset()
        self.polled = Event()

    def down_inputs(self) -> frozenset[RegionSelectorInput]:
        self.polled.set()
        return self.down


def test_selector_native_poll_and_callback_stay_on_the_worker_thread() -> None:
    api_box: list[FakeAsyncKeyApi] = []

    def factory() -> FakeAsyncKeyApi:
        api = FakeAsyncKeyApi()
        api_box.append(api)
        return api

    source = WindowsRegionSelectorInputSource(
        poll_seconds=0.001,
        api_factory=factory,
    )
    source.start()
    api = api_box[0]
    selected: list[tuple[RegionSelectorInput, int]] = []
    consumed = Event()

    def consume(value: RegionSelectorInput) -> None:
        selected.append((value, get_ident()))
        consumed.set()

    source.activate(consume)
    assert api.polled.wait(0.2)
    api.down = frozenset({RegionSelectorInput.NUMBER_3})
    assert consumed.wait(0.2)
    source.close()

    assert selected == [(RegionSelectorInput.NUMBER_3, api.factory_thread_id)]
    assert api.factory_thread_id != get_ident()


def test_selector_poll_failure_dismisses_and_prevents_reactivation() -> None:
    class FailingApi:
        def down_inputs(self):
            raise OSError("injected polling failure")

    source = WindowsRegionSelectorInputSource(
        poll_seconds=0.001,
        api_factory=FailingApi,
    )
    source.start()
    selected: list[RegionSelectorInput] = []
    dismissed = Event()

    def consume(value: RegionSelectorInput) -> None:
        selected.append(value)
        dismissed.set()

    source.activate(consume)
    assert dismissed.wait(0.2)
    with pytest.raises(OSError, match="worker has stopped"):
        source.activate(consume)
    source.close()

    assert selected == [RegionSelectorInput.ESCAPE]


def test_selector_close_reports_a_wedged_native_poll() -> None:
    entered = Event()
    release = Event()

    class WedgedApi:
        def down_inputs(self):
            entered.set()
            release.wait(timeout=1)
            return frozenset()

    source = WindowsRegionSelectorInputSource(
        poll_seconds=0.001,
        startup_timeout_seconds=0.02,
        api_factory=WedgedApi,
    )
    source.start()
    source.activate(lambda _value: None)
    assert entered.wait(0.2)

    with pytest.raises(TimeoutError, match="did not stop"):
        source.close()
    release.set()
    source.close()
