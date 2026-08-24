import logging

from game_translator.infrastructure.logging import configure_logging


def test_logging_redacts_authorization_and_api_keys(tmp_path) -> None:
    runtime = configure_logging(tmp_path, "INFO")
    runtime.logger.info("Authorization: Bearer super-secret api_key=plain-secret")
    runtime.close()
    content = (tmp_path / "game-translator.log").read_text(encoding="utf-8")
    assert "super-secret" not in content
    assert "plain-secret" not in content
    assert "[REDACTED]" in content


def test_logging_redacts_quoted_headers_and_exception_tracebacks(tmp_path) -> None:
    runtime = configure_logging(tmp_path, "INFO")
    runtime.logger.info(
        'headers={"Authorization": "Bearer quoted-secret", "api_key": "json-secret"}'
    )
    try:
        raise RuntimeError("api_key=trace-secret")
    except RuntimeError:
        runtime.logger.exception("provider failed")
    runtime.close()

    content = (tmp_path / "game-translator.log").read_text(encoding="utf-8")
    for secret in ("quoted-secret", "json-secret", "trace-secret"):
        assert secret not in content
    assert content.count("[REDACTED]") >= 3
    assert "RuntimeError" in content


def test_logging_redacts_any_authorization_scheme_and_spaced_api_key_label(tmp_path) -> None:
    runtime = configure_logging(tmp_path, "INFO")
    runtime.logger.warning(
        'headers={"Authorization": "Basic basic-secret", "API key": "spaced-secret"}'
    )
    runtime.logger.warning("Authorization: ApiKey custom-scheme-secret")
    runtime.close()

    content = (tmp_path / "game-translator.log").read_text(encoding="utf-8")
    assert "basic-secret" not in content
    assert "spaced-secret" not in content
    assert "custom-scheme-secret" not in content
    assert content.count("[REDACTED]") >= 2


def test_logging_redacts_digest_aws_and_folded_authorization_values(tmp_path) -> None:
    runtime = configure_logging(tmp_path, "INFO")
    runtime.logger.warning(
        "Authorization: Digest username=alice, realm=test, response=digest-secret"
    )
    runtime.logger.warning(
        "Authorization: AWS4-HMAC-SHA256 Credential=abc, Signature=aws-secret"
    )
    runtime.logger.warning("Authorization:\r\n Bearer folded-secret")
    runtime.close()

    content = (tmp_path / "game-translator.log").read_text(encoding="utf-8")
    for secret in ("digest-secret", "aws-secret", "folded-secret"):
        assert secret not in content
    assert content.count("[REDACTED]") == 3


def test_configuring_logging_twice_does_not_duplicate_handlers(tmp_path) -> None:
    first = configure_logging(tmp_path / "first")
    first.close()
    second = configure_logging(tmp_path / "second")
    assert len(logging.getLogger("game_translator").handlers) == 1
    second.close()


def test_close_releases_the_rotating_log_file_on_windows(tmp_path) -> None:
    runtime = configure_logging(tmp_path)
    runtime.logger.info("shutdown smoke")
    runtime.close()
    runtime.close()
    log_path = tmp_path / "game-translator.log"
    moved_path = tmp_path / "released.log"
    log_path.replace(moved_path)
    assert moved_path.read_text(encoding="utf-8").endswith("shutdown smoke\n")
