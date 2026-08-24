from game_translator.application.ports.capture import CaptureProvider
from game_translator.application.ports.context_settings import ContextSettingsRepository
from game_translator.application.ports.hotkey import (
    GlobalHotkeyRegistrar,
    HotkeyRegistration,
    HotkeyRegistrationError,
    HotkeyRepository,
    HotkeyTriggerHandler,
)
from game_translator.application.ports.native import NativeCapabilities
from game_translator.application.ports.ocr import OcrPreprocessor, OcrProvider
from game_translator.application.ports.profile_preview import ProfilePreviewStore
from game_translator.application.ports.profile_repository import ProfileRepository
from game_translator.application.ports.text_replacement import TextReplacementCleaner
from game_translator.application.ports.text_source import (
    TextSourceBoundsError,
    TextSourceCancelled,
    TextSourceConnectionError,
    TextSourceDecodeError,
    TextSourceError,
    TextSourceIdentityError,
    TextSourceProtocolError,
    TextSourceProvider,
    TextSourceReadResult,
)
from game_translator.application.ports.translation import (
    ChatCompletionRequest,
    ChatGenerationOptions,
    ChatMessage,
    ChatRole,
    ContextRequestProvenance,
    GlossaryRequestProvenance,
    GuardedCommitOutcome,
    RepairRequestFactory,
    StreamingChatProvider,
    StructuredOutputCodec,
    TranslationCommitOutcome,
    TranslationCommitSink,
    TranslationDatabaseSink,
    TranslationExecutionGuard,
    TranslationOverlaySink,
    TranslationPreviewSink,
)
from game_translator.application.ports.window_catalog import WindowCatalog

__all__ = [
    "CaptureProvider",
    "ChatCompletionRequest",
    "ChatGenerationOptions",
    "ChatMessage",
    "ChatRole",
    "ContextRequestProvenance",
    "ContextSettingsRepository",
    "GlobalHotkeyRegistrar",
    "GlossaryRequestProvenance",
    "GuardedCommitOutcome",
    "HotkeyRegistration",
    "HotkeyRegistrationError",
    "HotkeyRepository",
    "HotkeyTriggerHandler",
    "NativeCapabilities",
    "OcrPreprocessor",
    "OcrProvider",
    "ProfilePreviewStore",
    "ProfileRepository",
    "RepairRequestFactory",
    "StreamingChatProvider",
    "StructuredOutputCodec",
    "TextReplacementCleaner",
    "TextSourceBoundsError",
    "TextSourceCancelled",
    "TextSourceConnectionError",
    "TextSourceDecodeError",
    "TextSourceError",
    "TextSourceIdentityError",
    "TextSourceProtocolError",
    "TextSourceProvider",
    "TextSourceReadResult",
    "TranslationCommitOutcome",
    "TranslationCommitSink",
    "TranslationDatabaseSink",
    "TranslationExecutionGuard",
    "TranslationOverlaySink",
    "TranslationPreviewSink",
    "WindowCatalog",
]
