from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from queue import Empty, Queue
from threading import Event, Thread

from game_translator.application.ports.hotkey import (
    HotkeyRegistration,
    HotkeyRegistrationError,
    HotkeyTriggerHandler,
)
from game_translator.domain.hotkey import HotkeyChord

_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_SHIFT = 0x0004
_MOD_WIN = 0x0008
_MOD_NOREPEAT = 0x4000
_WM_HOTKEY = 0x0312
_WM_APP_COMMAND = 0x8001
_PM_NOREMOVE = 0x0000

_NAMED_VIRTUAL_KEYS = {
    "BACKSPACE": 0x08,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "PAUSE": 0x13,
    "CAPS_LOCK": 0x14,
    "ESCAPE": 0x1B,
    "SPACE": 0x20,
    "PAGE_UP": 0x21,
    "PAGE_DOWN": 0x22,
    "END": 0x23,
    "HOME": 0x24,
    "LEFT": 0x25,
    "UP": 0x26,
    "RIGHT": 0x27,
    "DOWN": 0x28,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "NUM_LOCK": 0x90,
    "SCROLL_LOCK": 0x91,
}


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _Message(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("w_param", ctypes.c_size_t),
        ("l_param", ctypes.c_ssize_t),
        ("time", ctypes.c_ulong),
        ("point", _Point),
        ("private", ctypes.c_ulong),
    ]


@dataclass(frozen=True, slots=True)
class _RegisteredHotkey:
    native_id: int
    registration: HotkeyRegistration


@dataclass(slots=True)
class _Command:
    registrations: tuple[HotkeyRegistration, ...] | None
    done: Event = field(default_factory=Event)
    expired: Event = field(default_factory=Event)
    error: BaseException | None = None


class _Win32Api:
    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("RegisterHotKey is available only on Windows.")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._user32.RegisterHotKey.argtypes = (
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_uint,
        )
        self._user32.RegisterHotKey.restype = ctypes.c_int
        self._user32.UnregisterHotKey.argtypes = (ctypes.c_void_p, ctypes.c_int)
        self._user32.UnregisterHotKey.restype = ctypes.c_int
        self._user32.GetMessageW.argtypes = (
            ctypes.POINTER(_Message),
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_uint,
        )
        self._user32.GetMessageW.restype = ctypes.c_int
        self._user32.PeekMessageW.argtypes = (
            ctypes.POINTER(_Message),
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_uint,
        )
        self._user32.PeekMessageW.restype = ctypes.c_int
        self._user32.PostThreadMessageW.argtypes = (
            ctypes.c_ulong,
            ctypes.c_uint,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        )
        self._user32.PostThreadMessageW.restype = ctypes.c_int
        self._kernel32.GetCurrentThreadId.restype = ctypes.c_ulong

    def initialize_message_queue(self) -> int:
        message = _Message()
        self._user32.PeekMessageW(
            ctypes.byref(message),
            None,
            0,
            0,
            _PM_NOREMOVE,
        )
        return int(self._kernel32.GetCurrentThreadId())

    def get_message(self) -> tuple[int, int, int]:
        message = _Message()
        result = int(self._user32.GetMessageW(ctypes.byref(message), None, 0, 0))
        if result == -1:
            raise OSError(ctypes.get_last_error(), "GetMessageW failed.")
        return result, int(message.message), int(message.w_param)

    def post_command(self, thread_id: int) -> None:
        ctypes.set_last_error(0)
        if not self._user32.PostThreadMessageW(
            thread_id,
            _WM_APP_COMMAND,
            0,
            0,
        ):
            raise OSError(ctypes.get_last_error(), "PostThreadMessageW failed.")

    def register(self, native_id: int, chord: HotkeyChord) -> None:
        ctypes.set_last_error(0)
        if not self._user32.RegisterHotKey(
            None,
            native_id,
            _native_modifiers(chord),
            _virtual_key(chord.key),
        ):
            raise OSError(ctypes.get_last_error(), "RegisterHotKey failed.")

    def unregister(self, native_id: int) -> None:
        ctypes.set_last_error(0)
        if not self._user32.UnregisterHotKey(None, native_id):
            raise OSError(ctypes.get_last_error(), "UnregisterHotKey failed.")


class WindowsGlobalHotkeyRegistrar:
    def __init__(
        self,
        *,
        command_timeout_seconds: float = 2.0,
        api_factory: Callable[[], _Win32Api] = _Win32Api,
    ) -> None:
        if command_timeout_seconds <= 0:
            raise ValueError("command_timeout_seconds must be positive.")
        self._command_timeout_seconds = command_timeout_seconds
        self._api_factory = api_factory
        self._api: _Win32Api | None = None
        self._commands: Queue[_Command] = Queue()
        self._ready = Event()
        self._thread: Thread | None = None
        self._thread_id: int | None = None
        self._handler: HotkeyTriggerHandler | None = None
        self._start_error: BaseException | None = None
        self._closed = False

    def start(self, handler: HotkeyTriggerHandler) -> None:
        if self._closed:
            raise RuntimeError("The hotkey registrar is closed.")
        if self._thread is not None:
            raise RuntimeError("The hotkey registrar is already started.")
        if not callable(handler):
            raise TypeError("handler must be callable.")
        self._handler = handler
        self._thread = Thread(
            target=self._message_loop,
            name="global-hotkey-message-pump",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(self._command_timeout_seconds):
            raise HotkeyRegistrationError(
                "The Windows hotkey message pump did not start in time.",
                rollback_succeeded=False,
            )
        if self._start_error is not None:
            raise HotkeyRegistrationError(
                "The Windows hotkey message pump could not start.",
                rollback_succeeded=False,
            ) from self._start_error

    def replace_all(
        self,
        registrations: tuple[HotkeyRegistration, ...],
    ) -> None:
        if not isinstance(registrations, tuple) or any(
            not isinstance(value, HotkeyRegistration) for value in registrations
        ):
            raise TypeError("registrations must be a tuple of HotkeyRegistration.")
        self._submit(_Command(registrations))

    def clear(self) -> None:
        if self._thread is None:
            return
        self.replace_all(())

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        # Suppress application actions immediately even if the bounded native
        # shutdown command cannot wake or finish the daemon message pump.
        self._handler = None
        thread = self._thread
        if thread is None:
            return
        command = _Command(None)
        try:
            self._submit(command, allow_closed=True)
        except Exception:
            return
        thread.join(timeout=self._command_timeout_seconds)

    def _submit(self, command: _Command, *, allow_closed: bool = False) -> None:
        if self._closed and not allow_closed:
            raise RuntimeError("The hotkey registrar is closed.")
        if self._thread is None or self._thread_id is None or self._api is None:
            raise RuntimeError("The hotkey registrar is not started.")
        self._commands.put(command)
        try:
            self._api.post_command(self._thread_id)
        except BaseException:
            # Queue.remove is not available and blindly consuming the head can
            # discard an older command. Mark this exact command inert instead.
            if command.registrations is not None:
                command.expired.set()
                self._handler = None
            raise
        if not command.done.wait(self._command_timeout_seconds):
            if command.registrations is not None:
                command.expired.set()
                self._handler = None
                # The worker may already be inside RegisterHotKey. Queue a
                # best-effort clear so any late successful apply is reverted.
                self._commands.put(_Command(()))
                with suppress(Exception):
                    self._api.post_command(self._thread_id)
            raise HotkeyRegistrationError(
                "The Windows hotkey command did not complete in time.",
                rollback_succeeded=False,
            )
        if command.error is not None:
            raise command.error

    def _message_loop(self) -> None:
        current: tuple[_RegisteredHotkey, ...] = ()
        try:
            api = self._api_factory()
            self._api = api
            self._thread_id = api.initialize_message_queue()
        except BaseException as error:
            self._start_error = error
            self._ready.set()
            return
        self._ready.set()
        try:
            while True:
                result, message, native_id = api.get_message()
                if result == 0:
                    return
                if message == _WM_HOTKEY:
                    registered = next(
                        (item for item in current if item.native_id == native_id),
                        None,
                    )
                    if registered is not None and self._handler is not None:
                        with suppress(Exception):
                            self._handler(registered.registration.invocation)
                    continue
                if message != _WM_APP_COMMAND:
                    continue
                try:
                    command = self._commands.get_nowait()
                except Empty:
                    continue
                if command.expired.is_set():
                    command.done.set()
                    continue
                if command.registrations is None:
                    _clear_registered(api, current)
                    current = ()
                    command.done.set()
                    return
                desired = tuple(
                    _RegisteredHotkey(index, registration)
                    for index, registration in enumerate(command.registrations, start=1)
                )
                try:
                    current = _replace_registration_set(api, current, desired)
                    if command.expired.is_set():
                        # A timeout can race an in-flight native call. Revert
                        # before accepting another command; the queued clear in
                        # _submit also closes the final check/done race window.
                        _clear_registered(api, current)
                        current = ()
                except BaseException as error:
                    if isinstance(error, HotkeyRegistrationError) and not error.rollback_succeeded:
                        current = ()
                    command.error = error
                finally:
                    command.done.set()
        finally:
            _clear_registered(api, current)


def _replace_registration_set(
    api: object,
    current: tuple[_RegisteredHotkey, ...],
    desired: tuple[_RegisteredHotkey, ...],
) -> tuple[_RegisteredHotkey, ...]:
    try:
        for registered in current:
            api.unregister(registered.native_id)  # type: ignore[attr-defined]
    except Exception as error:
        _clear_registered(api, (*current, *desired))
        raise HotkeyRegistrationError(
            "The previous Windows hotkey registry could not be released.",
            rollback_succeeded=False,
        ) from error

    registered_desired: list[_RegisteredHotkey] = []
    for registered in desired:
        try:
            api.register(  # type: ignore[attr-defined]
                registered.native_id,
                registered.registration.chord,
            )
        except Exception as error:
            _clear_registered(api, tuple(registered_desired))
            restored: list[_RegisteredHotkey] = []
            try:
                for previous in current:
                    api.register(  # type: ignore[attr-defined]
                        previous.native_id,
                        previous.registration.chord,
                    )
                    restored.append(previous)
            except Exception as rollback_error:
                _clear_registered(api, tuple(restored))
                raise HotkeyRegistrationError(
                    "Windows rejected a hotkey and the previous registry could not be restored.",
                    registration=registered.registration,
                    rollback_succeeded=False,
                ) from rollback_error
            raise HotkeyRegistrationError(
                "Windows rejected a hotkey; the previous registry was restored.",
                registration=registered.registration,
                rollback_succeeded=True,
            ) from error
        registered_desired.append(registered)
    return desired


def _clear_registered(api: object, values: tuple[_RegisteredHotkey, ...]) -> None:
    seen: set[int] = set()
    for registered in values:
        if registered.native_id in seen:
            continue
        seen.add(registered.native_id)
        with suppress(Exception):
            api.unregister(registered.native_id)  # type: ignore[attr-defined]


def _native_modifiers(chord: HotkeyChord) -> int:
    modifiers = _MOD_NOREPEAT
    if chord.alt:
        modifiers |= _MOD_ALT
    if chord.ctrl:
        modifiers |= _MOD_CONTROL
    if chord.shift:
        modifiers |= _MOD_SHIFT
    if chord.win:
        modifiers |= _MOD_WIN
    return modifiers


def _virtual_key(key: str) -> int:
    if len(key) == 1 and (key.isalpha() or key.isdigit()):
        return ord(key)
    if key.startswith("F") and key[1:].isdigit():
        return 0x70 + int(key[1:]) - 1
    try:
        return _NAMED_VIRTUAL_KEYS[key]
    except KeyError:
        raise ValueError(f"Unsupported Windows hotkey key: {key}") from None


__all__ = ["WindowsGlobalHotkeyRegistrar"]
