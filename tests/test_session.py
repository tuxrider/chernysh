"""ТЗ §6.3: схема SQLite, поиск FTS + LIKE, окно контекста, экспорт, удаление.

Проверяем на живом sqlite3 (расширение есть в стандартной сборке Python):
полнотекстовый индекс — то, что подменяют моками, и именно там молча отваливается
русская морфология и триггеры синхронизации.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from chernysh import i18n
from chernysh.core import session as S
from chernysh.core.session import (
    CONTEXT_MESSAGES,
    MAX_KEPT_MESSAGES,
    SCHEMA_VERSION,
    Sessions,
)

TABLES = {"sessions", "messages", "events", "settings", "messages_fts"}


@pytest.fixture
def store(tmp_path: Path) -> Sessions:
    """Чистая база в каталоге теста; закрывается сама."""
    db = Sessions(tmp_path / "data.db")
    yield db
    db.close()


@pytest.fixture
def filled(store: Sessions) -> str:
    """Диалог из трёх реплик про котёнка и файл с кодом."""
    sid = store.create("Про котёнка", model="GigaChat-Max")
    store.append(sid, "user", "Опиши котёнка в профиле")
    store.append(sid, "assistant", "Котёнок сидит на окне и смотрит на голубя")
    store.append(sid, "user", "А как это в коде?")
    return sid


# ---------------------------------------------------------------- схема §6.3


def test_schema_matches_the_spec(store: Sessions) -> None:
    names = {
        str(row[0])
        for row in store._conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert names >= TABLES


def test_messages_columns_match_the_spec(store: Sessions) -> None:
    cols = {str(row[1]) for row in store._conn.execute("PRAGMA table_info(messages)")}
    assert cols == {
        "id",
        "session_id",
        "role",
        "kind",
        "content",
        "created_at",
        "tokens_in",
        "tokens_out",
        "meta",
    }


def test_sessions_columns_match_the_spec(store: Sessions) -> None:
    cols = {str(row[1]) for row in store._conn.execute("PRAGMA table_info(sessions)")}
    assert cols == {"id", "title", "model", "created_at", "updated_at", "system_prompt"}


def test_fts_triggers_exist(store: Sessions) -> None:
    trig = {
        str(row[0])
        for row in store._conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
    }
    assert {"messages_fts_ai", "messages_fts_ad", "messages_fts_au"} <= trig


def test_version_is_written_and_idempotent(tmp_path: Path) -> None:
    first = Sessions(tmp_path / "data.db")
    assert first.version == SCHEMA_VERSION
    first.append(first.create("Проверка"), "user", "Раз")
    first.close()
    again = Sessions(tmp_path / "data.db")
    assert again.version == SCHEMA_VERSION
    assert [e.content for e in again.entries(again.dialogs()[0].id)] == ["Раз"]
    again.close()


def test_busy_timeout_follows_the_spec(store: Sessions) -> None:
    assert store.pragma("busy_timeout") == "5000"


def test_journal_mode_is_wal(store: Sessions) -> None:
    assert store.pragma("journal_mode") == "wal"


def test_default_path_comes_from_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(S.config, "data_db_path", lambda: tmp_path / "data.db")
    db = Sessions()
    assert db.path == tmp_path / "data.db"
    db.close()


def test_context_window_is_twenty(store: Sessions) -> None:
    assert CONTEXT_MESSAGES == 20


# ------------------------------------------------------------- диалоги §13.9


def test_created_dialog_keeps_title_and_model(store: Sessions) -> None:
    sid = store.create("Первый", model="GigaChat-Max")
    got = store.get(sid)
    assert got is not None and got.title == "Первый" and got.model == "GigaChat-Max"


def test_missing_dialog_reads_as_none(store: Sessions) -> None:
    assert store.get("нет-такого") is None


def test_dialogs_are_ordered_by_activity(store: Sessions) -> None:
    old, fresh = store.create("Старый"), store.create("Свежий")
    store.touch(old)
    assert [d.id for d in store.dialogs()] == [old, fresh]


def test_rename_lifts_the_dialog_and_changes_its_title(store: Sessions) -> None:
    sid = store.create("Черновик")
    store.rename(sid, "Отчёт по кварталу")
    assert store.dialogs()[0].title == "Отчёт по кварталу"


def test_model_is_remembered_for_the_export(store: Sessions) -> None:
    sid = store.create("Т")
    store.set_model(sid, "GigaChat-Pro")
    assert store.get(sid) is not None and store.get(sid).model == "GigaChat-Pro"


def test_system_prompt_is_stored_per_dialog(store: Sessions) -> None:
    sid = store.create("Т")
    store.set_system_prompt(sid, "Отвечай коротко")
    assert store.get(sid) is not None and store.get(sid).system_prompt == "Отвечай коротко"


def test_append_creates_a_missing_dialog_with_a_title(store: Sessions) -> None:
    entry = store.append("новое-окно", "user", "Длинная первая реплика про котят и лужайку")
    dialog = store.get("новое-окно")
    assert dialog is not None
    assert dialog.title.startswith("Длинная первая")
    assert entry.session_id == "новое-окно"


def test_auto_title_is_cut_to_sixty_chars(store: Sessions) -> None:
    store.append("s", "user", "А" * 200)
    assert len(store.get("s").title) == 60  # type: ignore[union-attr]


def test_delete_removes_the_dialog_and_its_rows(store: Sessions, filled: str) -> None:
    assert store.delete(filled) is True
    assert store.get(filled) is None
    assert store.entries(filled) == []
    assert store.message_count == 0


def test_delete_of_unknown_dialog_is_quiet(store: Sessions) -> None:
    assert store.delete("пусто") is False


def test_clear_empties_everything(store: Sessions, filled: str) -> None:
    assert store.clear() == 3
    assert store.dialogs() == [] and store.message_count == 0


def test_search_finds_nothing_after_delete(store: Sessions, filled: str) -> None:
    store.delete(filled)
    assert store.search("котёнка") == []


def test_merge_moves_messages_between_dialogs(store: Sessions) -> None:
    a, b = store.create("А"), store.create("Б")
    store.append(a, "user", "Раз")
    store.append(a, "assistant", "Два")
    assert store.merge(a, b) == 2
    assert store.entries(b) != [] and store.entries(a) == []
    assert store.get(a) is None


# ------------------------------------------------------------ сообщения §6.1


def test_roles_and_order_survive_round_trip(store: Sessions, filled: str) -> None:
    assert [(e.role, e.content[:5]) for e in store.entries(filled)] == [
        ("user", "Опиши"),
        ("assistant", "Котён"),
        ("user", "А как"),
    ]


def test_message_ids_increase(store: Sessions, filled: str) -> None:
    ids = [e.id for e in store.entries(filled)]
    assert ids == sorted(ids) and len(set(ids)) == 3


def test_meta_round_trips_as_json(store: Sessions) -> None:
    sid = store.create("Т")
    entry = store.append(sid, "user", "Файл", meta={"file_ids": ["f1"], "kind": "doc"})
    again = store.entries(sid)[0]
    assert again.id == entry.id and again.meta == {"file_ids": ["f1"], "kind": "doc"}


def test_time_stamp_is_iso_with_zone(store: Sessions) -> None:
    sid = store.create("Т")
    entry = store.append(sid, "user", "Раз")
    assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}\+00:00$", entry.created_at)


def test_time_stamps_never_tie(store: Sessions) -> None:
    """Часы в Windows тикают ~раз в 16 мс: метки обязаны расти и без этого."""
    sid = store.create("Т")
    stamps = [store.append(sid, "user", f"Раз {n}").created_at for n in range(50)]
    assert stamps == sorted(set(stamps))


def test_explicit_time_is_respected(store: Sessions) -> None:
    sid = store.create("Т")
    entry = store.append(sid, "user", "Раз", when="2026-01-02T03:04:05+00:00")
    assert entry.created_at == "2026-01-02T03:04:05+00:00"


def test_limit_keeps_the_tail_in_order(store: Sessions, filled: str) -> None:
    tail = store.entries(filled, limit=2)
    assert [e.content for e in tail] == [
        "Котёнок сидит на окне и смотрит на голубя",
        "А как это в коде?",
    ]


def test_update_writes_the_draft_and_keeps_searchable(store: Sessions) -> None:
    sid = store.create("Т")
    entry = store.append(sid, "assistant", "Перв", kind=S.KIND_CANCELLED)
    store.update(entry.id, "Первоисточник", kind=S.KIND_TEXT)
    again = store.entries(sid)[0]
    assert again.content == "Первоисточник" and not again.cancelled
    assert [h.message_id for h in store.search("Первоисточник")] == [entry.id]


def test_cancelled_flag_is_readable(store: Sessions) -> None:
    sid = store.create("Т")
    entry = store.append(sid, "assistant", "Оборвалось", kind=S.KIND_CANCELLED)
    assert entry.cancelled and store.last(sid).cancelled  # type: ignore[union-attr]


def test_last_picks_by_role(store: Sessions, filled: str) -> None:
    assert store.last(filled, "assistant").content.startswith("Котёнок")  # type: ignore[union-attr]
    assert store.last(filled).content == "А как это в коде?"  # type: ignore[union-attr]


def test_missing_message_id_raises(store: Sessions) -> None:
    with pytest.raises(KeyError):
        store._entry(10_0500)


def test_retention_drops_the_oldest_rows(tmp_path: Path) -> None:
    db = Sessions(tmp_path / "data.db", kept=5)
    sid = db.create("Лента")
    for n in range(12):
        db.append(sid, "user", f"Сообщение {n}")
    assert db.message_count == 5
    assert [e.content for e in db.entries(sid)][:2] == ["Сообщение 7", "Сообщение 8"]
    db.close()


def test_retention_keeps_search_consistent(tmp_path: Path) -> None:
    db = Sessions(tmp_path / "data.db", kept=4)
    sid = db.create("Лента")
    db.append(sid, "user", "уникальное слово альфабет")
    for n in range(10):
        db.append(sid, "user", f"фон {n}")
    assert db.search("альфабет") == []
    assert db.message_count == 4


def test_default_retention_is_a_thousand() -> None:
    assert MAX_KEPT_MESSAGES == 1000


# ------------------------------------------------------- окно контекста §6.1


def test_context_returns_messages_objects(store: Sessions, filled: str) -> None:
    ctx = store.context(filled)
    assert [m.role for m in ctx] == ["user", "assistant", "user"]


def test_system_prompt_goes_first(store: Sessions, filled: str) -> None:
    ctx = store.context(filled, system_prompt="Ты ассистент")
    assert (ctx[0].role, ctx[0].content) == ("system", "Ты ассистент")


def test_window_takes_the_newest(store: Sessions, filled: str) -> None:
    assert [m.content for m in store.context(filled, window=1)] == ["А как это в коде?"]


def test_token_cap_drops_the_oldest_but_keeps_the_tail(store: Sessions) -> None:
    sid = store.create("Т")
    for n in range(30):
        store.append(sid, "user", "слово " * 40 + str(n))
    ctx = store.context(sid, window=30, max_tokens=60)
    assert 2 <= len(ctx) < 30
    assert ctx[-1].content.endswith("29")
    assert ctx[-2].content.endswith("28")
    assert not ctx[0].content.endswith(" 0")


def test_estimate_tokens_is_chars_over_four_plus_margin() -> None:
    assert S.estimate_tokens("1234") == int(4 / 4 * 1.2)


def test_empty_dialog_context_is_empty(store: Sessions) -> None:
    assert store.context(store.create("Пусто")) == []


# ---------------------------------------------------------------- поиск §13.9


def test_search_finds_a_word(store: Sessions, filled: str) -> None:
    hits = store.search("котёнок")
    assert hits and "Котёнок" in hits[0].snippet


def test_search_finds_russian_cases_by_like(store: Sessions) -> None:
    sid = store.create("Т")
    store.append(sid, "user", "Расскажи про котёнка и лужайку")
    assert [h.title for h in store.search("котёнка")] == ["Т"]


def test_search_snippet_has_no_markup(store: Sessions, filled: str) -> None:
    for hit in store.search("котёнок"):
        assert S.SNIPPET_OPEN not in hit.snippet and S.SNIPPET_CLOSE not in hit.snippet
        assert hit.snippet == hit.snippet.strip()


def test_search_returns_dialog_and_message_ids(store: Sessions, filled: str) -> None:
    hit = store.search("голубя")[0]
    assert (hit.session_id, hit.role) == (filled, "assistant")
    assert hit.message_id > 0


def test_search_respects_the_limit(store: Sessions) -> None:
    sid = store.create("Т")
    for n in range(10):
        store.append(sid, "user", f"упоминание орхидеи номер {n}")
    assert len(store.search("орхидеи", limit=4)) == 4


def test_empty_query_finds_nothing(store: Sessions, filled: str) -> None:
    assert store.search("") == [] and store.search("   ") == []


def test_unknown_word_finds_nothing(store: Sessions, filled: str) -> None:
    assert store.search("жабо") == []


def test_search_survives_markup_and_cyrillic(store: Sessions) -> None:
    sid = store.create("Т")
    store.append(sid, "user", "SELECT * FROM messages; — как это починить?")
    assert store.search("починить")


def test_events_round_trip(store: Sessions) -> None:
    sid = store.create("Т")
    store.append_event(sid, "status", {"state": "connecting"}, seq=1)
    store.append_event(sid, "trace", {"step": "call:read", "ok": True}, seq=2)
    got = store.events(sid)
    assert [e["type"] for e in got] == ["status", "trace"]
    assert got[0]["payload"] == {"state": "connecting"}


def test_events_support_a_cursor(store: Sessions) -> None:
    sid = store.create("Т")
    first = store.append_event(sid, "status", {"state": "idle"}, seq=1)
    store.append_event(sid, "status", {"state": "generating"}, seq=2)
    assert [e["id"] for e in store.events(sid, after=first)] == [first + 1]


def test_broken_payload_does_not_break_the_listing(store: Sessions) -> None:
    sid = store.create("Т")
    store.append_event(sid, "status", {"state": "idle"}, seq=1)
    store._conn.execute("UPDATE events SET payload=?", ("не json",))
    store._conn.commit()
    assert store.events(sid)[0]["payload"] == {}


def test_events_of_other_dialogs_stay_apart(store: Sessions) -> None:
    a, b = store.create("А"), store.create("Б")
    store.append_event(a, "status", {"state": "idle"})
    assert store.events(b) == []


def test_settings_round_trip(store: Sessions) -> None:
    store.set_setting("last_dialog", "abc")
    assert store.setting("last_dialog") == "abc"
    store.set_setting("last_dialog", "def")
    assert store.setting("last_dialog") == "def"


def test_missing_setting_falls_back_to_default(store: Sessions) -> None:
    assert store.setting("нет", "нет-значение") == "нет-значение"


# ------------------------------------------------------------- экспорт §6.3


def test_export_md_keeps_markdown(store: Sessions) -> None:
    sid = store.create("Т")
    store.append(sid, "user", "**жирный** и `код`")
    text = store.export(sid, "md")
    assert "**жирный**" in text and "`код`" in text


def test_export_txt_is_plain(store: Sessions) -> None:
    sid = store.create("Т")
    store.append(sid, "user", "**не разметка**")
    assert "**" not in store.export(sid, "txt")


def test_export_html_escapes_and_wraps(store: Sessions) -> None:
    sid = store.create("Т")
    store.append(sid, "user", "<script>bad()</script>")
    page = store.export(sid, "html")
    assert "<script>" not in page
    assert "&lt;script&gt;" in page
    assert page.count("<section>") == 1


def test_export_names_roles_from_the_catalog(store: Sessions, filled: str) -> None:
    tr = i18n.translator("ru")
    text = store.export(filled, "txt")
    assert tr.t("cli.prompt").rstrip(" :") in text
    assert tr.t("cli.answer").rstrip(" :") in text


def test_export_in_english_has_english_labels(tmp_path: Path, filled: str) -> None:
    """ТЗ §13 шаг 9: выгрузка обязана быть на языке интерфейса."""
    tr = i18n.translator("en")
    with Sessions(tmp_path / "data.db", locale="en") as db:
        text = db.export(filled, "txt")
    assert tr.t("cli.prompt").rstrip(" :") in text
    assert tr.t("cli.answer").rstrip(" :") in text
    assert i18n.translator("ru").t("cli.answer").rstrip(" :") not in text


def test_export_html_declares_the_locale(tmp_path: Path, filled: str) -> None:
    with Sessions(tmp_path / "data.db", locale="en") as db:
        assert 'lang="en"' in db.export(filled, "html")


def test_export_skips_the_system_prompt(store: Sessions, filled: str) -> None:
    store.set_system_prompt(filled, "Служебный промпт профиля")
    assert "Служебный" not in store.export(filled, "md")


def test_export_remembers_the_model(store: Sessions, filled: str) -> None:
    assert "GigaChat-Max" in store.export(filled, "md")


def test_export_of_cancelled_draft_is_marked(store: Sessions) -> None:
    sid = store.create("Т")
    store.append(sid, "assistant", "Оборванный ответ", kind=S.KIND_CANCELLED)
    assert "Оборванный ответ" in store.export(sid, "md")


def test_export_of_unknown_dialog_is_empty(store: Sessions) -> None:
    assert store.export("нет", "md") == ""


def test_export_bad_format_raises(store: Sessions, filled: str) -> None:
    with pytest.raises(ValueError):
        store.export(filled, "pdf")  # type: ignore[arg-type]


def test_export_name_shape() -> None:
    name = S.export_name(None, "md", when="2026-01-02T03:04:05+00:00")
    assert re.fullmatch(r"chernysh-\d{4}-\d{2}-\d{2}-\d{4}\.md", name)


def test_export_name_uses_the_dialog_time(store: Sessions) -> None:
    sid = store.create("Т")
    store.append(sid, "user", "Раз", when="2026-05-06T07:08:09+00:00")
    name = S.export_name(store.get(sid), "txt")
    assert name.startswith("chernysh-2026-05-06-") and name.endswith(".txt")


def test_save_writes_the_named_file(store: Sessions, filled: str, tmp_path: Path) -> None:
    path = store.save(filled, "html", directory=tmp_path / "exports")
    assert path.exists() and path.suffix == ".html"
    assert path.read_text(encoding="utf-8") == store.export(filled, "html")


# ------------------------------------------------------------------- утилиты


def test_clean_snippet_strips_marks() -> None:
    raw = f"{S.SNIPPET_OPEN}котёнок{S.SNIPPET_CLOSE} сидит"
    assert S.clean_snippet(raw) == "котёнок сидит"
    both = f"про {S.SNIPPET_OPEN}кот{S.SNIPPET_CLOSE}а и {S.SNIPPET_OPEN}котёнка{S.SNIPPET_CLOSE}"
    assert S.clean_snippet(both) == "про кота и котёнка"


def test_snippet_of_centers_on_the_word() -> None:
    text = "преамбула " * 20 + "иголка" + " хвост" * 20
    snip = S.snippet_of(text, ["иголка"])
    assert "иголка" in snip and len(snip) <= 100


def test_snippet_of_without_a_match_is_a_head() -> None:
    assert S.snippet_of("совсем другое", ["нет"]) == "совсем другое"


def test_draft_title_collapses_spaces() -> None:
    assert S._draft_title("  раз\n\tдва   три ") == "раз два три"


def test_all_is_exported() -> None:
    assert {"Sessions", "Entry", "Hit", "Session", "export_name", "estimate_tokens"} <= set(
        S.__all__
    )


def test_json_meta_is_stored_as_text(store: Sessions) -> None:
    sid = store.create("Т")
    entry = store.append(sid, "user", "Раз", meta={"n": 1})
    raw = store._conn.execute("SELECT meta FROM messages WHERE id=?", (entry.id,)).fetchone()
    assert json.loads(str(raw[0])) == {"n": 1}


def test_two_handles_on_one_file_see_the_same_rows(tmp_path: Path) -> None:
    path = tmp_path / "data.db"
    a = Sessions(path)
    sid = a.create("Т")
    a.append(sid, "user", "Видно второму?")
    b = Sessions(path)
    assert [e.content for e in b.entries(sid)] == ["Видно второму?"]
    a.close()
    b.close()
