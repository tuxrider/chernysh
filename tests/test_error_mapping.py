"""Маппинг ошибок в коды событий и озвучку (ТЗ §4.5)."""

from __future__ import annotations

import copy
import ssl

import httpx
import pytest

from chernysh.core.capabilities import ProbeResult
from chernysh.core.events import error_payload, spoken_for
from chernysh.core.provider import (
    Capabilities,
    ProviderError,
    as_list,
    cert_problem,
    error_from_status,
    estimate_tokens,
    extract_error_message,
    mask_secrets,
    network_error,
    normalize_finish,
    parse_retry_after,
)
from chernysh.i18n import Translator

CASES = [
    (401, "auth", "error.auth.spoken", 0),
    (402, "auth", "error.quota.spoken", 0),
    (403, "auth", "error.forbidden.spoken", 0),
    (404, "validation", "error.model_unavailable.spoken", 0),
    (413, "validation", "error.too_big.spoken", 0),
    (422, "validation", "error.too_big.spoken", 0),
    (429, "rate_limit", "error.rate_limit.spoken", 3),
    (500, "server", "error.server.spoken", 2),
    (502, "server", "error.server.spoken", 2),
    (503, "server", "error.server.spoken", 2),
    (504, "server", "error.server.spoken", 2),
]


@pytest.mark.parametrize(
    ("status", "code", "i18n_key", "attempts"),
    CASES,
    ids=[str(case[0]) for case in CASES],
)
def test_http_status_maps_to_code_and_phrase(
    tr: Translator, status: int, code: str, i18n_key: str, attempts: int
) -> None:
    # Act
    err = error_from_status(status, body={"status": status, "message": "technical"})

    # Assert
    assert err.code == code
    assert err.i18n_key == i18n_key
    assert err.retry_attempts == attempts


def test_technical_detail_never_reaches_spoken(tr: Translator) -> None:
    # Arrange
    err = error_from_status(500, body={"message": "Traceback (most recent call last): ..."})

    # Act
    payload = error_payload(err, tr)

    # Assert: в ``message`` — исходник для логов, в ``spoken`` — человеческая фраза (§17.6)
    assert "Traceback" in payload["message"]
    assert "Traceback" not in payload["spoken"]


def test_openai_error_object_is_read(tr: Translator) -> None:
    # Act
    err = error_from_status(400, body={"error": {"message": "Bad key", "code": "invalid_api_key"}})

    # Assert
    assert err.code == "validation"
    assert err.detail == "Bad key"


def test_quota_code_maps_to_quota_phrase(tr: Translator) -> None:
    # Act
    err = error_from_status(429, body={"error": {"code": "insufficient_quota"}})

    # Assert: отдельная озвучка «Закончилась квота провайдера.» (§4.3)
    assert err.i18n_key == "error.quota.spoken"
    assert err.code == "auth"


def test_gigachat_404_hint_is_appended_once(tr: Translator) -> None:
    # Act
    err = error_from_status(404, body={}, hint_key="error.hint.gigachat_404")

    # Assert: базовая фраза + ровно одно уточнение адаптера (§4.5)
    assert spoken_for(err, tr) == (
        "Модель недоступна. Выберите другую, клавиша F4. Попробуйте GigaChat-2."
    )


def test_openai_401_hint_is_appended_once(tr: Translator) -> None:
    # Act
    err = error_from_status(401, body={}, hint_key="error.hint.openai_401")

    # Assert
    assert spoken_for(err, tr).endswith("Проверьте base_url и ключ.")


def test_rate_limit_spoken_contains_seconds(tr: Translator) -> None:
    # Arrange
    err = error_from_status(429, body={}, retry_after="12")

    # Act
    text = spoken_for(err, tr)

    # Assert: число цифрами — слова делает speakable.py в Ф1 (§8.2, приложение B)
    assert text == "Превышен лимит запросов. Повторю через 12 секунд."


def test_server_spoken_counts_attempts(tr: Translator) -> None:
    # Arrange
    err = error_from_status(503, body={})

    # Act
    text = spoken_for(err, tr, attempt=2, total=3)

    # Assert
    assert text == "Сервис недоступен. Повторяю, попытка 2 из 3."


def test_retry_after_http_date_is_ignored() -> None:
    # Act / Assert: считаем только секунды, дату парсит экспонента
    assert parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT") is None
    assert parse_retry_after("7") == 7.0
    assert parse_retry_after(None) is None


def test_error_message_reads_both_providers_formats() -> None:
    # Assert
    assert extract_error_message({"status": 401, "message": "Unauthorized"}) == "Unauthorized"
    assert extract_error_message({"error": {"message": "No model"}}) == "No model"
    assert extract_error_message(None) == ""


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("stop", "stop"),
        ("length", "length"),
        ("tool_calls", "tool_calls"),
        ("function_call", "tool_calls"),
        ("content_filter", "content_filter"),
        ("response_blacklist", "content_filter"),
        ("request_filter", "content_filter"),
        ("function_call_error", "error"),
        ("abort", "cancelled"),
        ("", "stop"),
        ("совершенно_неизвестно", "stop"),
    ],
    ids=[
        "stop",
        "length",
        "openai-tools",
        "gigachat-function",
        "openai-filter",
        "gigachat-blacklist",
        "gigachat-filter",
        "bad-arguments",
        "abort",
        "empty",
        "unknown",
    ],
)
def test_finish_reasons_are_normalized(raw: str, expected: str) -> None:
    # Act
    reason, source = normalize_finish(raw)

    # Assert: неизвестное значение не роняет стрим (§18), исходник сохраняется
    assert reason == expected
    assert source == raw


def test_secrets_are_masked_in_output() -> None:
    # Arrange
    noisy = (
        "Authorization: Bearer abcdef123456\n"
        "key=0123456789abcdef0123456789abcdef\n"
        "curl -H 'Basic dXNlcjpwYXNz' https://api.test"
    )

    # Act
    masked = mask_secrets(noisy, marker="X")

    # Assert (инвариант §1.2.5)
    assert "abcdef123456" not in masked
    assert "0123456789abcdef0123456789abcdef" not in masked
    assert "dXNlcjpwYXNz" not in masked


def test_token_estimate_is_quarter_of_length() -> None:
    # Act / Assert (§4.3)
    assert estimate_tokens("a" * 40) == 10
    assert estimate_tokens("") == 0


def test_as_list_survives_broken_payloads() -> None:
    # Act / Assert
    assert as_list({"data": [1, 2]}, "data") == [1, 2]
    assert as_list({"data": None}, "data") == []
    assert as_list({}, "data") == []
    assert as_list({"data": "строкой"}, "data") == []


def _wrapped(reason: str, cause: BaseException | None = None) -> httpx.ConnectError:
    """Так выглядит настоящая TLS-ошибка: `httpx.ConnectError`, внутри — ssl."""
    err = httpx.ConnectError(reason)
    if cause is not None:
        err.__cause__ = cause
    return err


def test_cert_failure_is_not_reported_as_a_network_outage(tr: Translator) -> None:
    """§4.5, ADR-0019: «цепочка не пройденa» и «сети нет» лечатся по-разному."""
    # Arrange: за httpx-обёрткой лежит настоящая причина
    cause = ssl.SSLCertVerificationError(
        "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
        "self-signed certificate in certificate chain (_ssl.c:1010)"
    )

    # Act
    err = network_error(_wrapped("ConnectError", cause))

    # Assert: отдельный код, повторов нет, фраза называет действие
    assert err.code == "cert"
    assert err.i18n_key == "error.cert.spoken"
    assert err.retry_attempts == 0
    assert "Минцифры" in spoken_for(err, tr)
    assert "GIGACHAT_CA_BUNDLE_PATH" in spoken_for(err, tr)


def test_real_connect_error_stays_network(tr: Translator) -> None:
    # Act
    err = network_error(_wrapped("ConnectError"))

    # Assert: обычный обрыв — тот же код и те же два повтора (§4.5)
    assert err.code == "network"
    assert err.retry_attempts == 2
    assert spoken_for(err, tr) == "Нет связи с сервером. Проверьте подключение."


@pytest.mark.parametrize(
    ("reason", "cert"),
    [
        ("[SSL: CERTIFICATE_VERIFY_FAILED] bad", True),
        ("self-signed certificate in chain", True),
        ("unable to get local issuer certificate", True),
        ("peer closed connection without response", False),
    ],
    ids=["verify", "self-signed", "issuer", "closed"],
)
def test_cert_problem_follows_the_text(reason: str, cert: bool) -> None:
    # Act / Assert: тип верхнего уровня врёт, поэтому читаем текст и цепочку
    assert cert_problem(_wrapped(reason)) is cert


def test_cert_problem_stops_on_a_cause_loop() -> None:
    # Arrange: цикл не должен зациклить обход
    outer = httpx.ConnectError("внешняя")
    inner = ValueError("внутренняя")
    outer.__cause__ = inner
    inner.__cause__ = outer

    # Act / Assert
    assert cert_problem(outer) is False


def test_provider_error_survives_deepcopy() -> None:
    """Копия ошибки не должна производить новую ошибку (§17.3).

    Без `__deepcopy__` стандартный `copy.deepcopy` зовёт `Exception.__new__` и
    падает на обязательном `i18n_key` — трещина всплывала ровно там, где ошибку
    хотели сохранить или залогировать целиком.
    """
    # Arrange
    err = ProviderError(
        "network", i18n_key="error.network.spoken", status=599, params={"n": 2}, retry_attempts=2
    )

    # Act
    clone = copy.deepcopy(err)

    # Assert: поля совпадают, словарь не общий
    assert clone.code == "network" and clone.i18n_key == "error.network.spoken"
    assert clone.status == 599 and clone.retry_attempts == 2
    assert clone.params == {"n": 2} and clone.params is not err.params


def test_probe_result_copies_with_its_error() -> None:
    # Arrange: проба не дошла — ошибка живёт в результате (§4.4)
    result = ProbeResult(
        capabilities=Capabilities(),
        ok=False,
        notes=["probe"],
        error=ProviderError("auth", i18n_key="error.forbidden.spoken"),
    )

    # Act
    other = copy.deepcopy(result)

    # Assert
    assert other.error is not None and other.error is not result.error
    assert other.notes == ["probe"]
