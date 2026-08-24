from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from threading import Event, Lock, Thread

from game_translator.application.selector_input import (
    RegionSelectorInput,
    RegionSelectorInputHandler,
)

_VK_SHIFT = 0x10
_VK_CONTROL = 0x11
_VK_ESCAPE = 0x1B
_VK_NUMPAD_1 = 0x61
_SELECTOR_VIRTUAL_KEYS: tuple[tuple[RegionSelectorInput, tuple[int, ...]], ...] = (
    (RegionSelectorInput.ESCAPE, (_VK_ESCAPE,)),
    *(
        (
            RegionSelectorInput(str(number)),
            (ord(str(number)), _VK_NUMPAD_1 + number - 1),
        )
        for number in range(1, 10)
    ),
    (RegionSelectorInput.SHIFT, (_VK_SHIFT,)),
    (RegionSelectorInput.CONTROL, (_VK_CONTROL,)),
)


class _AsyncKeyApi:
    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("Region selector input is available only on Windows.")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
        self._user32.GetAsyncKeyState.restype = ctypes.c_short

    def down_inputs(self) -> frozenset[RegionSelectorInput]:
        return frozenset(
            selector_input
            for selector_input, virtual_keys in _SELECTOR_VIRTUAL_KEYS
            if any(
                int(self._user32.GetAsyncKeyState(virtual_key)) & 0x8000
                for virtual_key in virtual_keys
            )
        )


@dataclass(slots=True)
class _SelectorInputEdges:
    """Ignore the opener chord, then return only a fresh down edge."""

    armed: bool = False
    previous: frozenset[RegionSelectorInput] = field(default_factory=frozenset)

    def update(
        self,
        down: frozenset[RegionSelectorInput],
    ) -> RegionSelectorInput | None:
        if not isinstance(down, frozenset) or any(
            not isinstance(value, RegionSelectorInput) for value in down
        ):
            raise TypeError("down must contain RegionSelectorInput values.")
        if not self.armed:
            self.previous = down
            if not down:
                self.armed = True
            return None
        fresh = down - self.previous
        self.previous = down
        return next(
            (
                selector_input
                for selector_input, _virtual_keys in _SELECTOR_VIRTUAL_KEYS
                if selector_input in fresh
            ),
            None,
        )


class WindowsRegionSelectorInputSource:
    """Poll one-shot selector keys on a dedicated native worker thread."""

    def __init__(
        self,
        *,
        poll_seconds: float = 0.01,
        startup_timeout_seconds: float = 1.0,
        api_factory: Callable[[], object] = _AsyncKeyApi,
    ) -> None:
        if isinstance(poll_seconds, bool) or poll_seconds <= 0:
            raise ValueError("poll_seconds must be positive.")
        if isinstance(startup_timeout_seconds, bool) or startup_timeout_seconds <= 0:
            raise ValueError("startup_timeout_seconds must be positive.")
        if not callable(api_factory):
            raise TypeError("api_factory must be callable.")
        self._poll_seconds = float(poll_seconds)
        self._startup_timeout_seconds = float(startup_timeout_seconds)
        self._api_factory = api_factory
        self._lock = Lock()
        self._active = Event()
        self._closed_event = Event()
        self._ready = Event()
        self._handler: RegionSelectorInputHandler | None = None
        self._generation = 0
        self._thread: Thread | None = None
        self._start_error: BaseException | None = None
        self._runtime_error: BaseException | None = None
        self._closed = False

    def start(self) -> None:
        if self._closed:
            raise RuntimeError("The Region selector input source is closed.")
        if self._thread is not None:
            raise RuntimeError("The Region selector input source is already started.")
        self._thread = Thread(
            target=self._run,
            name="region-selector-input",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(self._startup_timeout_seconds):
            self.close()
            raise TimeoutError("The Region selector input worker did not start in time.")
        if self._start_error is not None:
            error = self._start_error
            self.close()
            raise OSError("The Region selector input worker could not start.") from error

    def activate(self, handler: RegionSelectorInputHandler) -> None:
        if self._closed:
            raise RuntimeError("The Region selector input source is closed.")
        thread = self._thread
        if thread is None:
            raise RuntimeError("The Region selector input source is not started.")
        if not callable(handler):
            raise TypeError("handler must be callable.")
        with self._lock:
            if self._runtime_error is not None:
                raise OSError("The Region selector input worker has stopped.") from (
                    self._runtime_error
                )
            if not thread.is_alive():
                raise RuntimeError("The Region selector input worker is not running.")
            if self._handler is not None:
                raise RuntimeError("The Region selector input source is already active.")
            self._handler = handler
            self._generation += 1
            self._active.set()

    def deactivate(self) -> None:
        self._active.clear()
        with self._lock:
            self._handler = None
            self._generation += 1

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self.deactivate()
            self._closed_event.set()
            self._active.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=self._startup_timeout_seconds)
            if thread.is_alive():
                raise TimeoutError(
                    "The Region selector input worker did not stop in time."
                )

    def _run(self) -> None:
        try:
            api = self._api_factory()
        except BaseException as error:
            self._start_error = error
            self._ready.set()
            return
        self._ready.set()
        while not self._closed_event.is_set():
            if not self._active.wait(timeout=0.1):
                continue
            if self._closed_event.is_set():
                return
            with self._lock:
                generation = self._generation
                if self._handler is None:
                    continue
            edges = _SelectorInputEdges()
            while self._active.is_set() and not self._closed_event.is_set():
                with self._lock:
                    if (
                        generation != self._generation
                        or self._handler is None
                    ):
                        break
                try:
                    down = api.down_inputs()  # type: ignore[attr-defined]
                except BaseException as error:
                    with self._lock:
                        self._runtime_error = error
                        handler = self._handler
                        self._handler = None
                        self._generation += 1
                        self._active.clear()
                    if handler is not None:
                        with suppress(Exception):
                            handler(RegionSelectorInput.ESCAPE)
                    return
                selected = edges.update(down)
                if selected is not None:
                    with self._lock:
                        if generation != self._generation:
                            break
                        handler = self._handler
                        self._handler = None
                        self._generation += 1
                        self._active.clear()
                    if handler is not None:
                        with suppress(Exception):
                            handler(selected)
                    break
                self._closed_event.wait(self._poll_seconds)


__all__ = ["WindowsRegionSelectorInputSource"]
