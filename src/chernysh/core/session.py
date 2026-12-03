"""Хранилище диалогов: SQLite, полнотекстовый поиск, экспорт (ТЗ §6.3).

Один файл ``data.db`` в каталоге данных: диалоги, сообщения, события и
настройки. Схема повторяет §6.3 буквально — таблицы и колонки берутся оттуда,
чтобы экспорт и последующие фазы читали ровно то, что написал Ф1.

Три правила определяют дизайн:

* **Запись до стрима** (§6.3): сообщение попадает в базу до того, как начнётся
  стрим, — оборванный ответ остаётся в истории. Поэтому :meth:`Sessions.append`
  синхронная и мгновенная.
* **Секретов в базе нет** (§1.2 правило 5). Здесь лежат только текст реплик и
  метаданные; ключи провайдера живут в keyring (:mod:`chernysh.config`), и ни
  один метод этого файла их не читает.
* **Ретенция** (:data:`MAX_KEPT_MESSAGES`): держим последние N сообщений,
  старое удаляем при записи. Без этого база растёт бесконечно и поиск
  замедляется; чистка идёт в той же транзакции, что запись.

Поиск — FTS5 (§6.3). Токенизатор ``unicode61`` хорошо режет слова, но не
знает русских падежей: запрос «котёнка» не найдёт «котёнком». Поэтому к FTS
добавляется ``LIKE`` — он закрывает морфологию и подстроки, а результаты
склеиваются без дублей (§13, шаг 9 приёмки).
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

from chernysh import config
from chernysh.core.provider import Message, Role

#: номер схемы; ``PRAGMA user_version`` доводится до него при открытии
SCHEMA_VERSION = 1

#: сколько сообщений хранить всего — база не должна расти бесконечно
MAX_KEPT_MESSAGES = 1000

#: окно контекста для модели: последние N сообщений (§6.1)
CONTEXT_MESSAGES = 20

#: грубая оценка токенов, когда ``count_tokens`` недоступен (§4.4: символы/4)
CHARS_PER_TOKEN = 4

#: запас при оценке токенов (§4.4: 20 %)
TOKEN_MARGIN = 1.2

#: формат экспорта (§6.3: .md с разметкой, .txt plain, .html читаемый)
ExportFormat = Literal["md", "txt", "html"]

#: вид сообщения: обычный текст или прерванный черновик (§6.1)
KIND_TEXT = "text"
KIND_CANCELLED = "cancelled"

#: чем ``snippet()`` помечает совпадения; невидимые маркеры, чтобы скобки из
#: текста (ссылки, код) не путались с разметкой поиска
SNIPPET_OPEN = "\x02"
SNIPPET_CLOSE = "\x03"

_WORD = re.compile(r"[\w]+", re.UNICODE)

#: отемпен, чтобы метки времени шли строго возрастая (см. :func:`now_iso`)
_LAST_TS: list[datetime] = []

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    model TEXT,
    created_at TEXT,
    updated_at TEXT,
    system_prompt TEXT
);
CREATE TABLE IF NOT EXISTS messages(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT,
    role TEXT,
    kind TEXT DEFAULT 'text',
    content TEXT,
    created_at TEXT,
    tokens_in INTEGER,
    tokens_out INTEGER,
    meta TEXT
);
CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT,
    seq INTEGER,
    ts TEXT,
    type TEXT,
    payload TEXT
);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    content,
    content='messages',
    content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS messages_fts_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TRIGGER IF NOT EXISTS messages_fts_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content)
    VALUES ('delete', old.id, old.content);
END;
CREATE TRIGGER IF NOT EXISTS messages_fts_au AFTER UPDATE OF content ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.id, old.content);
    INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
END;
"""


def now_iso() -> str:
    """Метка времени ISO 8601 с таймзоной и микросекундами.

    Точнее секунды нарочно: по этой колонке сортируется список диалогов, а два
    действия в одном тике часов (в Windows это ~16 мс) иначе путаются местами.
    Поэтому значение ещё и монотонное: если часы не успели уйти вперёд,
    прибавляется микросекунда. Ф3 читает те же метки в SSE.
    """
    moment = datetime.now(UTC)
    if _LAST_TS and moment <= _LAST_TS[0]:
        moment = _LAST_TS[0] + timedelta(microseconds=1)
    _LAST_TS[:] = [moment]
    return moment.isoformat(timespec="microseconds")


def estimate_tokens(text: str) -> int:
    """Оценка токенов ``len // 4`` с запасом 20 % — путь без ``count_tokens`` (§4.4)."""
    return int(len(text) / CHARS_PER_TOKEN * TOKEN_MARGIN)


@dataclass(frozen=True, slots=True)
class Session:
    """Диалог: заголовок, модель и метки времени (таблица ``sessions``, §6.3)."""

    id: str
    title: str = ""
    created_at: str = ""
    updated_at: str = ""
    model: str = ""
    system_prompt: str = ""


@dataclass(frozen=True, slots=True)
class Entry:
    """Одно сообщение истории."""

    id: int
    session_id: str
    role: Role
    content: str
    created_at: str = ""
    kind: str = KIND_TEXT
    tokens_in: int = 0
    tokens_out: int = 0
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def cancelled(self) -> bool:
        """Прерванный черновик: он сохранён, но ответ не дочитан (§6.1)."""
        return self.kind == KIND_CANCELLED


@dataclass(frozen=True, slots=True)
class Hit:
    """Находка поиска: диалог, сообщение и фрагмент с совпадением."""

    session_id: str
    title: str
    message_id: int
    role: Role
    created_at: str
    snippet: str


class Sessions:
    """Хранилище диалогов поверх одного файла SQLite (ТЗ §6.3).

    Example:
        >>> store = Sessions(tmp_path / "data.db")
        >>> sid = store.create("Проба")
        >>> _ = store.append(sid, "user", "Привет")
        >>> [m.role for m in store.context(sid)]
        ['user']
    """

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        kept: int = MAX_KEPT_MESSAGES,
        busy_timeout_ms: int = 5000,
        locale: str = "",
    ) -> None:
        """Открыть (или создать) базу и поднять схему.

        Args:
            path: файл БД; по умолчанию :func:`config.data_db_path`.
            kept: сколько сообщений хранить; ``0`` — чистку не делать.
            busy_timeout_ms: ``PRAGMA busy_timeout`` (§6.3 — 5000), чтобы
                чат и веб-окно ждали блокировку, а не падали с ``database is
                locked``.
            locale: язык выгрузки; пусто — из настроек (§17.5: ролей в коде нет).
        """
        self._path = Path(path) if path is not None else config.data_db_path()
        self._locale = locale
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._kept = max(0, kept)
        self._conn = sqlite3.connect(str(self._path), timeout=busy_timeout_ms / 1000)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    # --- состояние ---------------------------------------------------------

    @property
    def path(self) -> Path:
        return self._path

    @property
    def version(self) -> int:
        """Номер миграции, записанный в файл (``PRAGMA user_version``)."""
        return int(self._one("PRAGMA user_version") or 0)

    def pragma(self, name: str) -> str:
        """Значение PRAGMA — чтобы ``doctor`` и тесты не писали SQL напрямую."""
        return str(self._one(f"PRAGMA {name}") or "")

    @property
    def message_count(self) -> int:
        return int(self._one("SELECT count(*) FROM messages") or 0)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Sessions:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # --- диалоги -----------------------------------------------------------

    def create(
        self,
        title: str = "",
        *,
        model: str = "",
        system_prompt: str = "",
        session_id: str = "",
    ) -> str:
        """Начать диалог и вернуть его id."""
        sid = session_id or uuid4().hex[:12]
        stamp = now_iso()
        with self._conn:
            self._conn.execute(
                "INSERT INTO sessions(id, title, model, created_at, updated_at, system_prompt)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (sid, title, model, stamp, stamp, system_prompt),
            )
        return sid

    def dialogs(self, *, limit: int = 0, offset: int = 0) -> list[Session]:
        """Диалоги: последние изменённые — наверху (§13, шаг 9)."""
        sql = "SELECT * FROM sessions ORDER BY updated_at DESC, rowid DESC"
        args: list[Any] = []
        if limit:
            sql += " LIMIT ?"
            args.append(int(limit))
            if offset:
                sql += " OFFSET ?"
                args.append(int(offset))
        return [self._session(row) for row in self._conn.execute(sql, args)]

    def get(self, session_id: str) -> Session | None:
        row = self._conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        return self._session(row) if row else None

    def rename(self, session_id: str, title: str) -> None:
        """Переименовать диалог: он поднимется в списке и сменится в выдаче."""
        with self._conn:
            self._conn.execute(
                "UPDATE sessions SET title=?, updated_at=? WHERE id=?",
                (title, now_iso(), session_id),
            )

    def touch(self, session_id: str) -> None:
        """Поднять диалог в списке, не меняя сообщений."""
        with self._conn:
            self._conn.execute(
                "UPDATE sessions SET updated_at=? WHERE id=?", (now_iso(), session_id)
            )

    def set_model(self, session_id: str, model: str) -> None:
        """Запомнить модель диалога: экспорт обязан её называть (§6.1)."""
        with self._conn:
            self._conn.execute("UPDATE sessions SET model=? WHERE id=?", (model, session_id))

    def set_system_prompt(self, session_id: str, prompt: str) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE sessions SET system_prompt=? WHERE id=?", (prompt, session_id)
            )

    def delete(self, session_id: str) -> bool:
        """Удалить диалог со всеми сообщениями и событиями (триггеры снимут FTS)."""
        with self._conn:
            self._conn.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
            self._conn.execute("DELETE FROM events WHERE session_id=?", (session_id,))
            cursor = self._conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))
        return cursor.rowcount > 0

    def clear(self) -> int:
        """Удалить всё; вернуть число удалённых сообщений.

        Индекс чистить отдельно нельзя (внешний контент): ``DELETE FROM
        messages`` снимает строки FTS триггером.
        """
        with self._conn:
            removed = self.message_count
            self._conn.execute("DELETE FROM messages")
            self._conn.execute("DELETE FROM events")
            self._conn.execute("DELETE FROM sessions")
            self._conn.execute("DELETE FROM sqlite_sequence WHERE name='messages'")
        return removed

    def merge(self, from_id: str, to_id: str) -> int:
        """Перенести сообщения одного диалога в другой; вернуть их число."""
        with self._conn:
            moved = self._conn.execute(
                "UPDATE messages SET session_id=? WHERE session_id=?", (to_id, from_id)
            ).rowcount
            self._conn.execute("DELETE FROM events WHERE session_id=?", (from_id,))
            self._conn.execute("DELETE FROM sessions WHERE id=?", (from_id,))
            self._conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now_iso(), to_id))
        return int(moved)

    # --- сообщения ---------------------------------------------------------

    def append(
        self,
        session_id: str,
        role: Role,
        content: str,
        *,
        kind: str = KIND_TEXT,
        meta: dict[str, Any] | None = None,
        tokens_in: int = 0,
        tokens_out: int = 0,
        when: str = "",
    ) -> Entry:
        """Записать сообщение и поднять диалог в списке (§6.3 — до начала стрима).

        Args:
            session_id: диалог; если его нет, он создаётся с этим id.
            role: ``system`` / ``user`` / ``assistant`` / ``tool``.
            content: текст реплики.
            kind: ``text`` либо ``cancelled`` — прерванный черновик (§6.1).
            meta: что положить в ``meta`` (id файлов, вызовов); секреты тут
                запрещены (§1.2 правило 5).
            tokens_in: служебная оценка для обрезки контекста.
            tokens_out: заполняет агент; здесь — просто колонка.
            when: метка времени; пусто — текущая (в тестах передаётся своя).

        Returns:
            Записанное сообщение.
        """
        stamp = when or now_iso()
        with self._conn:
            if (
                self._conn.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone()
                is None
            ):
                self._conn.execute(
                    "INSERT INTO sessions(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    (session_id, _draft_title(content), stamp, stamp),
                )
            else:
                self._conn.execute(
                    "UPDATE sessions SET updated_at=? WHERE id=?", (stamp, session_id)
                )
            cursor = self._conn.execute(
                "INSERT INTO messages(session_id, role, kind, content, created_at,"
                " tokens_in, tokens_out, meta) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    role,
                    kind,
                    content,
                    stamp,
                    tokens_in,
                    tokens_out,
                    json.dumps(meta or {}, ensure_ascii=False),
                ),
            )
        entry = self._entry(int(cursor.lastrowid or 0))
        self._trim()
        return entry

    def update(
        self,
        message_id: int,
        content: str,
        *,
        kind: str | None = None,
        tokens_out: int | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        """Дозаписать черновик по мере стрима; индекс обновит триггер."""
        with self._conn:
            self._conn.execute(
                "UPDATE messages SET content=?,"
                " kind=COALESCE(?, kind),"
                " tokens_out=COALESCE(?, tokens_out),"
                " meta=COALESCE(?, meta)"
                " WHERE id=?",
                (
                    content,
                    kind,
                    tokens_out,
                    json.dumps(meta, ensure_ascii=False) if meta is not None else None,
                    message_id,
                ),
            )

    def entries(self, session_id: str, *, limit: int = 0) -> list[Entry]:
        """Сообщения диалога по порядку; ``limit`` — оставить последние N."""
        rows = self._conn.execute(
            "SELECT * FROM messages WHERE session_id=? ORDER BY id", (session_id,)
        ).fetchall()
        if limit:
            rows = rows[-limit:]
        return [_entry(row) for row in rows]

    def last(self, session_id: str, role: Role | None = None) -> Entry | None:
        """Последнее сообщение (или последнее ``assistant`` — для ``F3``/«повтори»)."""
        sql = "SELECT * FROM messages WHERE session_id=?"
        args: list[Any] = [session_id]
        if role:
            sql += " AND role=?"
            args.append(role)
        row = self._conn.execute(sql + " ORDER BY id DESC LIMIT 1", args).fetchone()
        return _entry(row) if row else None

    def context(
        self,
        session_id: str,
        *,
        window: int = CONTEXT_MESSAGES,
        system_prompt: str = "",
        max_tokens: int = 0,
    ) -> list[Message]:
        """Собрать ``messages`` запроса: system первым, затем окно истории (§6.1).

        Args:
            window: сколько последних сообщений взять (§6.1 — 20).
            system_prompt: промпт профиля; пустой — без system-сообщения.
            max_tokens: потолок оценки; при нехватке отбрасываются старые, а
                последние сообщения остаются всегда — диалог не должен
                обнулиться.
        """
        rows = self._conn.execute(
            "SELECT role, content FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (session_id, max(int(window), 0)),
        ).fetchall()
        picked: list[Message] = []
        spent = estimate_tokens(system_prompt) if system_prompt else 0
        for row in rows:  # свежие первыми: урезаем хвост, а не голову
            text = str(row["content"] or "")
            cost = estimate_tokens(text)
            if max_tokens and len(picked) > 1 and spent + cost > max_tokens:
                break
            spent += cost
            picked.append(Message(role=cast("Role", str(row["role"])), content=text))
        picked.reverse()
        if system_prompt:
            picked.insert(0, Message(role="system", content=system_prompt))
        return picked

    def set_setting(self, key: str, value: str) -> None:
        """Записать настройку в базу (не секрет!) — например, последний диалог."""
        with self._conn:
            self._conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def setting(self, key: str, default: str = "") -> str:
        row = self._conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row is not None and row["value"] is not None else default

    # --- события -----------------------------------------------------------

    def append_event(
        self,
        session_id: str,
        type_: str,
        payload: dict[str, Any] | None = None,
        *,
        seq: int = 0,
        when: str = "",
    ) -> int:
        """Записать событие шины (§3): из него позже растёт ход работы (Ф4)."""
        with self._conn:
            cursor = self._conn.execute(
                "INSERT INTO events(session_id, seq, ts, type, payload) VALUES (?, ?, ?, ?, ?)",
                (session_id, seq, when or now_iso(), type_, json.dumps(payload or {})),
            )
        return int(cursor.lastrowid or 0)

    def events(self, session_id: str, *, after: int = 0) -> list[dict[str, Any]]:
        """События диалога по порядку; ``after`` — курсор подписки (нужен Ф3)."""
        rows = self._conn.execute(
            "SELECT id, seq, ts, type, payload FROM events WHERE session_id=? AND id>? ORDER BY id",
            (session_id, int(after)),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            payload = _payload(row["payload"])
            out.append(
                {
                    "id": int(row["id"]),
                    "seq": int(row["seq"]),
                    "ts": str(row["ts"]),
                    "type": str(row["type"]),
                    "payload": payload,
                }
            )
        return out

    # --- поиск -------------------------------------------------------------

    def search(self, query: str, *, limit: int = 50) -> list[Hit]:
        """Найти фразы по истории: FTS5 по словам плюс ``LIKE`` по подстроке.

        FTS отдаёт ранжированные совпадения по началу слов; ``LIKE`` добирает то,
        чего полнотекстовый поиск не видит, — русские падежи и подстроки. Дубли
        убираются по id сообщения.
        """
        words = _WORD.findall(query)
        if not words or limit <= 0:
            return []
        seen: set[int] = set()
        hits: list[Hit] = []
        match = " AND ".join(f'"{word}"*' for word in words)
        try:
            rows = self._conn.execute(
                "SELECT m.id AS id, m.session_id AS session_id, m.role AS role,"
                " m.created_at AS created_at, s.title AS title,"
                f" snippet(messages_fts, 0, '{SNIPPET_OPEN}', '{SNIPPET_CLOSE}', '~', 12) AS sn"
                " FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid"
                " JOIN sessions s ON s.id = m.session_id"
                " WHERE messages_fts MATCH ? ORDER BY rank LIMIT ?",
                (match, int(limit)),
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for row in rows:
            seen.add(int(row["id"]))
            hits.append(_hit(row, clean_snippet(str(row["sn"] or ""))))
        like = "%" + "%".join(_escape_like(word) for word in words) + "%"
        rows = self._conn.execute(
            "SELECT m.id, m.session_id, m.role, m.created_at, s.title, m.content"
            " FROM messages m JOIN sessions s ON s.id = m.session_id"
            " WHERE lower(m.content) LIKE ? ESCAPE '\\' ORDER BY m.id DESC LIMIT ?",
            (like.lower(), int(limit)),
        ).fetchall()
        for row in rows:
            if int(row["id"]) in seen:
                continue
            seen.add(int(row["id"]))
            hits.append(_hit(row, snippet_of(str(row["content"] or ""), words)))
        return hits[:limit]

    # --- экспорт -----------------------------------------------------------

    @property
    def locale(self) -> str:
        """Язык выгрузки: заданный в конструкторе или из настроек (§17.5)."""
        return self._locale or config.load_settings().ui.locale

    def export(self, session_id: str, fmt: ExportFormat = "md") -> str:
        """Собрать файл выгрузки (§6.3): md — с разметкой, txt — plain, html — с семантикой."""
        session = self.get(session_id)
        if session is None:
            return ""
        entries = self.entries(session_id)
        match fmt:
            case "md":
                return _export_md(session, entries, self.locale)
            case "txt":
                return _export_txt(session, entries, self.locale)
            case "html":
                return _export_html(session, entries, self.locale)
            case _:
                raise ValueError(f"формат экспорта неизвестен: {fmt}")

    def save(
        self,
        session_id: str,
        fmt: ExportFormat = "md",
        *,
        directory: str | Path | None = None,
    ) -> Path:
        """Записать экспорт в ``chernysh-YYYY-MM-DD-HHMM.<fmt>`` (§6.2)."""
        target = Path(directory) if directory is not None else Path.cwd()
        target.mkdir(parents=True, exist_ok=True)
        path = target / export_name(self.get(session_id), fmt)
        path.write_text(self.export(session_id, fmt), encoding="utf-8", newline="\n")
        return path

    # --- внутреннее --------------------------------------------------------

    def _one(self, sql: str) -> Any:
        with self._conn:
            row = self._conn.execute(sql).fetchone()
        return row[0] if row is not None else None

    def _session(self, row: sqlite3.Row) -> Session:
        return Session(
            id=str(row["id"]),
            title=str(row["title"] or ""),
            created_at=str(row["created_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
            model=str(row["model"] or ""),
            system_prompt=str(row["system_prompt"] or ""),
        )

    def _entry(self, message_id: int) -> Entry:
        row = self._conn.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
        if row is None:
            raise KeyError(f"сообщение {message_id} не найдено")
        return _entry(row)

    def _migrate(self) -> None:
        """Поднять схему до :data:`SCHEMA_VERSION`: миграция — ещё один шаг здесь."""
        before = int(self._one("PRAGMA user_version") or 0)
        with self._conn:
            self._conn.executescript(_SCHEMA)
        if before != SCHEMA_VERSION:
            if before and self.message_count:
                # база была с индексом вразнобой — перестраиваем FTS целиком
                with self._conn:
                    self._conn.execute("INSERT INTO messages_fts(messages_fts) VALUES ('rebuild')")
            with self._conn:
                self._conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def _trim(self) -> None:
        """Сбросить старые сообщения сверх :attr:`_kept` (вместе с индексом)."""
        if not self._kept:
            return
        surplus = self.message_count - self._kept
        if surplus <= 0:
            return
        with self._conn:
            self._conn.execute(
                "DELETE FROM messages WHERE id IN (SELECT id FROM messages ORDER BY id LIMIT ?)",
                (surplus,),
            )


def export_name(session: Session | None, fmt: ExportFormat, *, when: str = "") -> str:
    """Имя файла выгрузки: ``chernysh-YYYY-MM-DD-HHMM.<fmt>`` (§6.2)."""
    stamp = when or (session.updated_at if session is not None else "") or now_iso()
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        moment = datetime.now(UTC)
    if moment.tzinfo is not None:
        moment = moment.astimezone()
    return f"chernysh-{moment:%Y-%m-%d-%H%M}.{fmt}"


def clean_snippet(text: str) -> str:
    """Снять разметку ``snippet()``: в речь и в файл она не годится (§8.4)."""
    return text.replace(SNIPPET_OPEN, "").replace(SNIPPET_CLOSE, "").strip()


def snippet_of(text: str, words: Sequence[str], *, width: int = 90) -> str:
    """Фрагмент вокруг первого совпадения — для выдачи поиска без FTS."""
    lowered = text.lower()
    where = -1
    for word in words:
        where = lowered.find(word.lower())
        if where >= 0:
            break
    if where < 0:
        return clean_snippet(text[:width])
    start = max(0, where - width // 3)
    end = min(len(text), start + width)
    prefix = "…" if start else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{text[start:end].strip()}{suffix}"


def _payload(raw: object) -> dict[str, Any]:
    """`payload` события из базы; битый JSON не должен ронять выдачу."""
    with suppress(json.JSONDecodeError, TypeError):
        data = json.loads(str(raw or "{}"))
        if isinstance(data, dict):
            return cast("dict[str, Any]", data)
    return {}


def _entry(row: sqlite3.Row) -> Entry:
    """Строка таблицы ``messages`` → :class:`Entry`."""
    with suppress(json.JSONDecodeError, TypeError):
        meta = json.loads(str(row["meta"] or "{}"))
        if isinstance(meta, dict):
            return Entry(
                id=int(row["id"]),
                session_id=str(row["session_id"]),
                role=cast("Role", str(row["role"])),
                content=str(row["content"] or ""),
                created_at=str(row["created_at"] or ""),
                kind=str(row["kind"] or KIND_TEXT),
                tokens_in=int(row["tokens_in"] or 0),
                tokens_out=int(row["tokens_out"] or 0),
                meta=meta,
            )
    return Entry(
        id=int(row["id"]),
        session_id=str(row["session_id"]),
        role=cast("Role", str(row["role"])),
        content=str(row["content"] or ""),
        created_at=str(row["created_at"] or ""),
        kind=str(row["kind"] or KIND_TEXT),
        tokens_in=int(row["tokens_in"] or 0),
        tokens_out=int(row["tokens_out"] or 0),
    )


def _hit(row: sqlite3.Row, snippet: str) -> Hit:
    """Строка поиска → :class:`Hit`; ``snippet`` уже очищен от разметки."""
    return Hit(
        session_id=str(row["session_id"]),
        title=str(row["title"] or ""),
        message_id=int(row["id"]),
        role=cast("Role", str(row["role"])),
        created_at=str(row["created_at"] or ""),
        snippet=snippet,
    )


def _escape_like(text: str) -> str:
    for char in ("\\", "%", "_"):
        text = text.replace(char, f"\\{char}")
    return text


def _draft_title(text: str) -> str:
    """Заголовок из первой реплики: 60 символов, чтобы список не распирало."""
    return " ".join(text.split())[:60]


def _labels(locale: str = "") -> tuple[str, str]:
    """Названия ролей для файлов — из каталога локалей, не из кода (§17.5)."""
    from chernysh.i18n import translator

    tr = translator(locale or None)
    return (
        tr.t("cli.prompt").rstrip(" :"),
        tr.t("cli.answer").rstrip(" :"),
    )


def _header(session: Session, locale: str = "") -> tuple[str, str, str]:
    """``(заголовок файла, метка пользователя, метка ассистента)``."""
    user, assistant = _labels(locale)
    title = session.title or "Chernysh"
    return f"{title} — {session.updated_at[:10]}".strip(" —"), user, assistant


def _plain(text: str) -> str:
    """Снять inline-разметку: ``.txt`` — обычный текст (§6.3)."""
    out = text.strip()
    for mark in ("**", "__", "~~", "`"):
        out = out.replace(mark, "")
    return out


def _spoken(entries: Sequence[Entry]) -> Sequence[Entry]:
    """Сообщения, которые идут в файл: служебный system-промпт — нет (§6.3)."""
    return [entry for entry in entries if entry.role != "system"]


def _model_note(session: Session, locale: str) -> str:
    """Строка «модель: …» в файле — из каталога, не из кода (§17.5)."""
    if not session.model:
        return ""
    from chernysh.i18n import translator

    return f"{translator(locale or None).t('cli.export.model')}: {session.model}"


def _export_md(session: Session, entries: Sequence[Entry], locale: str = "") -> str:
    title, user, assistant = _header(session, locale)
    lines = [f"# {title}", ""]
    for entry in _spoken(entries):
        who = user if entry.role == "user" else assistant
        lines += [f"**{who}:**", "", entry.content.strip(), ""]
    note = _model_note(session, locale)
    if note:
        lines += ["---", "", note, ""]
    return "\n".join(lines).rstrip() + "\n"


def _export_txt(session: Session, entries: Sequence[Entry], locale: str = "") -> str:
    title, user, assistant = _header(session, locale)
    lines = [title, ""]
    for entry in _spoken(entries):
        who = user if entry.role == "user" else assistant
        lines += [f"{who}:", _plain(entry.content), ""]
    note = _model_note(session, locale)
    if note:
        lines += [note, ""]
    return "\n".join(lines).rstrip() + "\n"


def _export_html(session: Session, entries: Sequence[Entry], locale: str = "") -> str:
    title, user, assistant = _header(session, locale)
    parts = [
        "<!DOCTYPE html>",
        f'<html lang="{locale or "ru"}">',
        "<head>",
        '<meta charset="utf-8">',
        f"<title>{html.escape(title)}</title>",
        "<style>",
        "body{font:16px/1.5 system-ui;margin:2rem auto;max-width:46rem}",
        "section{margin-block:1.5rem}",
        "h2{font-size:1rem;margin:0;color:#444}",
        "pre{white-space:pre-wrap;font:inherit;margin:.25rem 0 0}",
        "</style>",
        "</head>",
        "<body>",
        f"<h1>{html.escape(title)}</h1>",
    ]
    for entry in _spoken(entries):
        who = user if entry.role == "user" else assistant
        parts += [
            "<section>",
            f"<h2>{html.escape(who)}</h2>",
            f"<pre>{html.escape(entry.content.strip())}</pre>",
            "</section>",
        ]
    if session.model:
        parts.append(f"<p>{html.escape(session.model)}</p>")
    parts += ["</body>", "</html>", ""]
    return "\n".join(parts)


__all__ = [
    "CONTEXT_MESSAGES",
    "KIND_CANCELLED",
    "KIND_TEXT",
    "MAX_KEPT_MESSAGES",
    "SCHEMA_VERSION",
    "Entry",
    "ExportFormat",
    "Hit",
    "Session",
    "Sessions",
    "clean_snippet",
    "estimate_tokens",
    "export_name",
    "now_iso",
    "snippet_of",
]
