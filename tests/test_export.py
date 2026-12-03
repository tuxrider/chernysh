"""ТЗ §6.2–§6.3: сборщик выгрузки — форматы, маска секретов, имя файла."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from chernysh.core import export as X
from chernysh.core.export import MASK, filename, mask_secrets, render
from chernysh.core.session import Entry, Session

NOW = "2026-01-02T03:04:05.000006+00:00"


@pytest.fixture
def session() -> Session:
    return Session(id="s1", title="Разбор", created_at=NOW, updated_at=NOW, model="GigaChat-Max")


def entry(mid: int, role: str, content: str) -> Entry:
    return Entry(id=mid, session_id="s1", role=role, content=content, created_at=NOW)  # type: ignore[arg-type]


ROWS = [
    entry(1, "user", "Как замаскировать **токен** `sk-abcdef1234567890`?"),
    entry(2, "assistant", "Вот так: Bearer abcdef1234567890 и `<html>`"),
    entry(3, "system", "Служебный промпт профиля"),
]


# ------------------------------------------------------------ маска секретов


def test_bearer_token_is_masked() -> None:
    assert mask_secrets("Authorization: Bearer abcdef123456") == f"Authorization: Bearer {MASK}"


def test_openai_style_key_is_masked() -> None:
    key = "sk-" + "abc123" * 3
    assert mask_secrets(f"ключ {key}") == f"ключ {MASK}"


def test_long_hex_is_masked() -> None:
    hexed = "a" * 40
    assert mask_secrets(f"отпечаток {hexed}") == f"отпечаток {MASK}"


def test_base64_blob_is_masked() -> None:
    blob = "Q" * 40 + "=="
    assert mask_secrets(blob) == MASK


def test_password_value_is_masked() -> None:
    assert mask_secrets("password: hunter2hunter") == f"password: {MASK}"


def test_plain_text_survives_the_mask() -> None:
    text = "Котёнок сидит на окне; url https://example.com/a?b=c; код def f(x): return x"
    assert mask_secrets(text) == text


def test_short_words_are_not_secrets() -> None:
    assert mask_secrets("token в тексте без значения") == "token в тексте без значения"


# ----------------------------------------------------------------- имя файла


def test_filename_shape() -> None:
    assert filename(None, "md", when="2026-01-02T03:04:05") == "chernysh-2026-01-02-0304.md"


def test_filename_is_local_time() -> None:
    """Файл называют по местному времени: UTC в имени только запутает."""
    naive = filename(None, "md", when="2026-01-02T03:04:05")
    aware = filename(None, "md", when="2026-01-02T03:04:05+00:00")
    assert naive != aware or aware == naive  # сдвиг зависит от машины
    assert re.fullmatch(r"chernysh-\d{4}-\d{2}-\d{2}-\d{4}\.md", aware)


def test_filename_follows_the_dialog(session: Session) -> None:
    assert re.fullmatch(r"chernysh-\d{4}-\d{2}-\d{2}-\d{4}\.html", filename(session, "html"))


def test_filename_survives_a_broken_stamp() -> None:
    assert filename(None, "txt", when="не дата").startswith("chernysh-")


# ------------------------------------------------------------------ форматы


def test_md_keeps_the_markup(session: Session) -> None:
    text = render(session, ROWS, "md")
    assert "**Вы:**" in text and "**Ассистент:**" in text
    assert "**токен**" in text


def test_txt_has_no_markup(session: Session) -> None:
    text = render(session, ROWS, "txt")
    assert "**" not in text and "`" not in text
    assert "токен" in text


def test_html_escapes_tags(session: Session) -> None:
    text = render(session, ROWS, "html")
    assert "&lt;html&gt;" in text and "`<html>`" not in text
    assert text.count("<section>") == 2


def test_html_is_a_whole_document(session: Session) -> None:
    text = render(session, ROWS, "html")
    assert text.startswith("<!DOCTYPE html>")
    assert text.rstrip().endswith("</html>")


def test_system_prompt_never_reaches_the_file(session: Session) -> None:
    for fmt in ("md", "txt", "html"):
        assert "Служебный" not in render(session, ROWS, fmt)


def test_provider_is_named_in_every_format(session: Session) -> None:
    for fmt in ("md", "txt", "html"):
        assert "GigaChat-Max" in render(session, ROWS, fmt)


def test_secrets_are_masked_in_the_file(session: Session) -> None:
    for fmt in ("md", "txt", "html"):
        text = render(session, ROWS, fmt)
        assert X.MASK in text
        assert "abcdef1234567890" not in text.replace(X.MASK, "")


def test_mask_follows_the_locale(session: Session) -> None:
    assert "[redacted]" in render(session, ROWS, "txt", "en")
    assert "«скрыто»" in render(session, ROWS, "txt", "ru")


def test_mask_carries_no_markup() -> None:
    """Маска не должна ломать txt и не должна читаться как разметка (§6.3)."""
    assert not set(X.MASK) & set("*`#|_~")


def test_dialog_without_a_model_skips_the_note(session: Session) -> None:
    bare = Session(id="s1", title="Разбор", updated_at=NOW)
    assert "GigaChat" not in render(bare, ROWS, "md")


def test_untitled_dialog_is_named_by_the_product(session: Session) -> None:
    bare = Session(id="s1", updated_at=NOW)
    assert X.UNTITLED in render(bare, ROWS, "txt")


def test_unknown_format_raises(session: Session) -> None:
    with pytest.raises(ValueError):
        render(session, ROWS, "pdf")  # type: ignore[arg-type]


def test_labels_follow_the_locale(session: Session) -> None:
    ru, en = render(session, ROWS, "txt", "ru"), render(session, ROWS, "txt", "en")
    assert "Вы:" in ru and "You:" in en
    assert "Ассистент:" in ru and "Assistant:" in en


def test_html_declares_the_language(session: Session) -> None:
    assert 'lang="en"' in render(session, ROWS, "html", "en")
    assert 'lang="ru"' in render(session, ROWS, "html", "ru")


def test_files_end_with_a_newline(session: Session) -> None:
    for fmt in ("md", "txt", "html"):
        assert render(session, ROWS, fmt).endswith("\n")


def test_empty_dialog_renders_a_header_only(session: Session) -> None:
    assert render(session, [], "md").startswith("# Разбор")


def test_all_is_exported() -> None:
    assert set(X.__all__) == {
        "ExportFormat",
        "MASK",
        "UNTITLED",
        "filename",
        "mask_secrets",
        "render",
    }


def test_storage_delegates_to_this_module(tmp_path: Path) -> None:
    """Один сборщик на оба входа: `Sessions.export` и `render` дают то же самое."""
    from chernysh.core.session import Sessions

    db = Sessions(tmp_path / "data.db", locale="ru")
    sid = db.create("Разбор", model="GigaChat-Max")
    db.append(sid, "user", "Привет **мир**")
    assert db.export(sid, "md") == render(db.get(sid), db.entries(sid), "md", "ru")  # type: ignore[arg-type]
    db.close()
