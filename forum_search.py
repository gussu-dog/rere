from __future__ import annotations

import asyncio
import json
import math
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import discord
from discord import app_commands


FORUM_REFRESH_INTERVAL_SECONDS = 24 * 60 * 60
FORUM_REFRESH_TIME_KST = (4, 0)
KOREA_TIMEZONE = timezone(timedelta(hours=9))


@dataclass
class SearchMessage:
    message_id: int
    author_id: int
    author_name: str
    author_avatar_url: str
    content: str
    jump_url: str


@dataclass
class ForumPost:
    thread_id: int
    title: str
    jump_url: str
    creator_id: int | None
    creator_name: str
    creator_avatar_url: str
    created_at: float | None
    archived: bool
    tags: list[str]
    last_message_id: int | None
    messages: list[SearchMessage]


@dataclass
class ForumHit:
    title: str
    jump_url: str
    creator_id: int | None
    created_at: float | None
    archived: bool
    creator_name: str
    creator_avatar_url: str
    evidence: list[str]
    tags: list[str]
    message_count: int


class ForumIndexStore:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "CREATE TABLE IF NOT EXISTS forum_index ("
                "forum_id INTEGER PRIMARY KEY, guild_id INTEGER NOT NULL, "
                "indexed_at REAL NOT NULL, checked_at REAL NOT NULL, "
                "scanned INTEGER NOT NULL, skipped INTEGER NOT NULL)"
            )
            database.execute(
                "CREATE TABLE IF NOT EXISTS forum_posts ("
                "forum_id INTEGER NOT NULL, thread_id INTEGER NOT NULL, "
                "title TEXT NOT NULL, jump_url TEXT NOT NULL, creator_id INTEGER, "
                "creator_name TEXT NOT NULL, creator_avatar_url TEXT NOT NULL DEFAULT '', "
                "created_at REAL, archived INTEGER NOT NULL, "
                "tags_json TEXT NOT NULL, last_message_id INTEGER, "
                "PRIMARY KEY (forum_id, thread_id))"
            )
            database.execute(
                "CREATE TABLE IF NOT EXISTS forum_messages ("
                "forum_id INTEGER NOT NULL, thread_id INTEGER NOT NULL, "
                "message_id INTEGER NOT NULL, author_id INTEGER NOT NULL, "
                "author_name TEXT NOT NULL, author_avatar_url TEXT NOT NULL DEFAULT '', "
                "content TEXT NOT NULL, jump_url TEXT NOT NULL, "
                "PRIMARY KEY (forum_id, thread_id, message_id))"
            )
            database.execute(
                "CREATE INDEX IF NOT EXISTS forum_messages_forum_thread "
                "ON forum_messages (forum_id, thread_id)"
            )
            post_columns = {row[1] for row in database.execute("PRAGMA table_info(forum_posts)")}
            if "creator_avatar_url" not in post_columns:
                database.execute(
                    "ALTER TABLE forum_posts ADD COLUMN creator_avatar_url TEXT NOT NULL DEFAULT ''"
                )
            message_columns = {row[1] for row in database.execute("PRAGMA table_info(forum_messages)")}
            if "author_avatar_url" not in message_columns:
                database.execute(
                    "ALTER TABLE forum_messages ADD COLUMN author_avatar_url TEXT NOT NULL DEFAULT ''"
                )

    def index_state(self, forum_id: int) -> tuple[int, int, float, float] | None:
        if not self.path.exists():
            return None
        with closing(sqlite3.connect(self.path)) as database:
            row = database.execute(
                "SELECT scanned, skipped, indexed_at, checked_at "
                "FROM forum_index WHERE forum_id = ?", (forum_id,)
            ).fetchone()
            return row

    def thread_metadata(self, forum_id: int) -> dict[int, tuple[str, bool, int | None, str]]:
        with closing(sqlite3.connect(self.path)) as database:
            rows = database.execute(
                "SELECT thread_id, title, archived, last_message_id, tags_json "
                "FROM forum_posts WHERE forum_id = ?", (forum_id,)
            ).fetchall()
        return {
            thread_id: (title, bool(archived), last_message_id, tags_json)
            for thread_id, title, archived, last_message_id, tags_json in rows
        }

    def forum_for_thread(self, thread_id: int) -> int | None:
        with closing(sqlite3.connect(self.path)) as database:
            row = database.execute(
                "SELECT forum_id FROM forum_posts WHERE thread_id = ? LIMIT 1", (thread_id,)
            ).fetchone()
        return row[0] if row else None

    def begin_index(self, forum_id: int) -> None:
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute("DELETE FROM forum_messages WHERE forum_id = ?", (forum_id,))
            database.execute("DELETE FROM forum_posts WHERE forum_id = ?", (forum_id,))

    def finish_index(self, forum_id: int, guild_id: int, scanned: int, skipped: int) -> None:
        now = time.time()
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "INSERT INTO forum_index (forum_id, guild_id, indexed_at, checked_at, scanned, skipped) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(forum_id) DO UPDATE SET "
                "guild_id=excluded.guild_id, indexed_at=excluded.indexed_at, checked_at=excluded.checked_at, "
                "scanned=excluded.scanned, skipped=excluded.skipped",
                (forum_id, guild_id, now, now, scanned, skipped),
            )

    def update_checked(self, forum_id: int, guild_id: int, skipped: int | None = None) -> None:
        now = time.time()
        with closing(sqlite3.connect(self.path)) as database, database:
            row = database.execute(
                "SELECT indexed_at, skipped FROM forum_index WHERE forum_id = ?", (forum_id,)
            ).fetchone()
            if row is None:
                return
            indexed_at, old_skipped = row
            count = database.execute(
                "SELECT COUNT(*) FROM forum_posts WHERE forum_id = ?", (forum_id,)
            ).fetchone()[0]
            database.execute(
                "UPDATE forum_index SET guild_id=?, checked_at=?, scanned=?, skipped=? WHERE forum_id=?",
                (guild_id, now, count, old_skipped if skipped is None else skipped, forum_id),
            )

    def save_creator_profile(self, forum_id: int, creator_id: int, name: str, avatar_url: str) -> None:
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "UPDATE forum_posts SET creator_name=?, creator_avatar_url=? "
                "WHERE forum_id=? AND creator_id=?",
                (name, avatar_url, forum_id, creator_id),
            )
            database.execute(
                "UPDATE forum_messages SET author_name=?, author_avatar_url=? "
                "WHERE forum_id=? AND author_id=? AND message_id=thread_id",
                (name, avatar_url, forum_id, creator_id),
            )

    def replace_post(self, forum_id: int, post: ForumPost) -> None:
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "DELETE FROM forum_messages WHERE forum_id = ? AND thread_id = ?",
                (forum_id, post.thread_id),
            )
            self._insert_posts(database, forum_id, [post])

    def upsert_post_metadata(self, forum_id: int, post: ForumPost) -> None:
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "INSERT INTO forum_posts (forum_id, thread_id, title, jump_url, creator_id, creator_name, "
                "creator_avatar_url, created_at, archived, tags_json, last_message_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(forum_id, thread_id) DO UPDATE SET title=excluded.title, jump_url=excluded.jump_url, "
                "creator_id=COALESCE(excluded.creator_id, forum_posts.creator_id), "
                "creator_name=CASE WHEN excluded.creator_name='' THEN forum_posts.creator_name ELSE excluded.creator_name END, "
                "creator_avatar_url=CASE WHEN excluded.creator_avatar_url='' THEN forum_posts.creator_avatar_url "
                "ELSE excluded.creator_avatar_url END, "
                "created_at=COALESCE(excluded.created_at, forum_posts.created_at), archived=excluded.archived, "
                "tags_json=excluded.tags_json, last_message_id=COALESCE(excluded.last_message_id, forum_posts.last_message_id)",
                self._post_values(forum_id, post),
            )

    def upsert_message(self, forum_id: int, guild_id: int, post: ForumPost, message: SearchMessage) -> None:
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "INSERT INTO forum_posts (forum_id, thread_id, title, jump_url, creator_id, creator_name, "
                "creator_avatar_url, created_at, archived, tags_json, last_message_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(forum_id, thread_id) DO UPDATE SET title=excluded.title, jump_url=excluded.jump_url, "
                "creator_id=COALESCE(excluded.creator_id, forum_posts.creator_id), "
                "creator_name=CASE WHEN excluded.creator_name='' THEN forum_posts.creator_name ELSE excluded.creator_name END, "
                "creator_avatar_url=CASE WHEN excluded.creator_avatar_url='' THEN forum_posts.creator_avatar_url "
                "ELSE excluded.creator_avatar_url END, "
                "created_at=COALESCE(excluded.created_at, forum_posts.created_at), archived=excluded.archived, "
                "tags_json=excluded.tags_json, last_message_id=MAX(COALESCE(forum_posts.last_message_id, 0), "
                "COALESCE(excluded.last_message_id, 0))",
                self._post_values(forum_id, post),
            )
            database.execute(
                "INSERT INTO forum_messages (forum_id, thread_id, message_id, author_id, author_name, "
                "author_avatar_url, content, jump_url) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(forum_id, thread_id, message_id) DO UPDATE SET "
                "author_id=excluded.author_id, author_name=excluded.author_name, "
                "author_avatar_url=excluded.author_avatar_url, content=excluded.content, jump_url=excluded.jump_url",
                (forum_id, post.thread_id, message.message_id, message.author_id,
                 message.author_name, message.author_avatar_url, message.content, message.jump_url),
            )
            database.execute(
                "UPDATE forum_index SET scanned=(SELECT COUNT(*) FROM forum_posts WHERE forum_id=?) WHERE forum_id=?",
                (forum_id, forum_id),
            )

    def update_message_content(self, thread_id: int, message_id: int, content: str) -> int | None:
        with closing(sqlite3.connect(self.path)) as database, database:
            row = database.execute(
                "SELECT forum_id FROM forum_posts WHERE thread_id = ?", (thread_id,)
            ).fetchone()
            if row is None:
                return None
            forum_id = row[0]
            database.execute(
                "UPDATE forum_messages SET content=? WHERE forum_id=? AND thread_id=? AND message_id=?",
                (content, forum_id, thread_id, message_id),
            )
            return forum_id

    def delete_message(self, thread_id: int, message_id: int) -> int | None:
        with closing(sqlite3.connect(self.path)) as database, database:
            row = database.execute(
                "SELECT forum_id FROM forum_posts WHERE thread_id = ?", (thread_id,)
            ).fetchone()
            if row is None:
                return None
            forum_id = row[0]
            database.execute(
                "DELETE FROM forum_messages WHERE forum_id=? AND thread_id=? AND message_id=?",
                (forum_id, thread_id, message_id),
            )
            return forum_id

    def delete_thread(self, forum_id: int, thread_id: int) -> None:
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "DELETE FROM forum_messages WHERE forum_id=? AND thread_id=?", (forum_id, thread_id)
            )
            database.execute(
                "DELETE FROM forum_posts WHERE forum_id=? AND thread_id=?", (forum_id, thread_id)
            )

    def remove_threads_except(self, forum_id: int, thread_ids: set[int]) -> None:
        existing = self.thread_metadata(forum_id)
        missing = set(existing) - thread_ids
        if not missing:
            return
        with closing(sqlite3.connect(self.path)) as database, database:
            for thread_id in missing:
                database.execute(
                    "DELETE FROM forum_messages WHERE forum_id=? AND thread_id=?", (forum_id, thread_id)
                )
                database.execute(
                    "DELETE FROM forum_posts WHERE forum_id=? AND thread_id=?", (forum_id, thread_id)
                )

    @staticmethod
    def _post_values(forum_id: int, post: ForumPost) -> tuple:
        return (
            forum_id, post.thread_id, post.title, post.jump_url, post.creator_id,
            post.creator_name, post.creator_avatar_url, post.created_at, int(post.archived),
            json.dumps(post.tags, ensure_ascii=False), post.last_message_id,
        )

    @classmethod
    def _insert_posts(cls, database: sqlite3.Connection, forum_id: int, posts: list[ForumPost]) -> None:
        for post in posts:
            database.execute(
                "INSERT OR REPLACE INTO forum_posts (forum_id, thread_id, title, jump_url, creator_id, creator_name, "
                "creator_avatar_url, created_at, archived, tags_json, last_message_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                cls._post_values(forum_id, post),
            )
            database.executemany(
                "INSERT OR REPLACE INTO forum_messages "
                "(forum_id, thread_id, message_id, author_id, author_name, author_avatar_url, content, jump_url) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (forum_id, post.thread_id, message.message_id, message.author_id,
                     message.author_name, message.author_avatar_url, message.content, message.jump_url)
                    for message in post.messages
                ],
            )


def clean_text(value: str, limit: int = 240) -> str:
    value = re.sub(r"<a?:[A-Za-z0-9_]+:\d+>", "", value)
    value = " ".join(value.split())
    value = discord.utils.escape_mentions(discord.utils.escape_markdown(value))
    return value if len(value) <= limit else value[: limit - 1] + "…"


def excerpt(value: str, query: str | None, limit: int = 150) -> str:
    value = " ".join(value.split())
    if query:
        position = value.casefold().find(query.casefold())
        if position > 45:
            value = "…" + value[position - 45:]
            position = 46
        if position >= 0:
            start = max(0, position - 45)
            value = value[start:start + limit]
            if position > 45:
                value = "…" + value
            if position + len(query) < len(value):
                value += "…"
    return clean_text(value or "(본문 내용 없음)", limit)


def search_saved_index(
    store: ForumIndexStore,
    forum_id: int,
    query: str | None,
    author_id: int | None,
) -> tuple[list[ForumHit], int, int]:
    query_folded = query.casefold() if query else None
    hits: list[ForumHit] = []
    current_thread_id: int | None = None
    current: dict | None = None

    def finish_post() -> None:
        if current is None:
            return
        query_matches = current["title_matches"] or bool(current["query_messages"])
        author_matches = author_id is None or current["creator_id"] == author_id
        if (query_folded and not query_matches) or not author_matches:
            return

        evidence: list[str] = []
        if current["title_matches"]:
            evidence.append("제목에서 검색어 일치")
        for message in current["query_messages"]:
            kind = "본문" if message.message_id == current["thread_id"] else "댓글"
            evidence.append(
                f"[{kind} 보기]({message.jump_url}) · {clean_text(message.author_name, 60)}\n"
                f"> {excerpt(message.content, query, 150)}"
            )
        hits.append(ForumHit(
            title=current["title"],
            jump_url=current["jump_url"],
            creator_id=current["creator_id"],
            created_at=current["created_at"],
            archived=current["archived"],
            creator_name=current["creator_name"],
            creator_avatar_url=current["creator_avatar_url"],
            evidence=evidence[:4],
            tags=current["tags"],
            message_count=current["message_count"],
        ))

    with closing(sqlite3.connect(store.path)) as database:
        cursor = database.execute(
            "SELECT p.thread_id, p.title, p.jump_url, p.creator_id, p.creator_name, "
            "p.created_at, p.archived, p.tags_json, p.creator_avatar_url, "
            "m.message_id, m.author_id, m.author_name, m.author_avatar_url, m.content, m.jump_url "
            "FROM forum_posts AS p LEFT JOIN forum_messages AS m "
            "ON m.forum_id=p.forum_id AND m.thread_id=p.thread_id "
            "WHERE p.forum_id=? ORDER BY COALESCE(p.created_at, 0) DESC, p.thread_id, m.message_id",
            (forum_id,),
        )
        while rows := cursor.fetchmany(100):
            for row in rows:
                (thread_id, title, jump_url, creator_id, creator_name, created_at,
                 archived, tags_json, creator_avatar_url, message_id, message_author_id,
                 message_author_name, message_author_avatar_url, content, message_jump_url) = row
                if current_thread_id != thread_id:
                    finish_post()
                    current_thread_id = thread_id
                    current = {
                        "thread_id": thread_id,
                        "title": title,
                        "jump_url": jump_url,
                        "creator_id": creator_id,
                        "creator_name": creator_name,
                        "creator_avatar_url": creator_avatar_url or "",
                        "created_at": created_at,
                        "archived": bool(archived),
                        "tags": json.loads(tags_json),
                        "title_matches": bool(query_folded and query_folded in title.casefold()),
                        "query_messages": [],
                        "message_count": 0,
                    }
                if message_id is None:
                    continue
                current["message_count"] += 1
                content = content or ""
                message = SearchMessage(
                    message_id, message_author_id, message_author_name,
                    message_author_avatar_url or "", content, message_jump_url,
                )
                if message_id == thread_id and not current["creator_avatar_url"]:
                    current["creator_avatar_url"] = message_author_avatar_url or ""
                if query_folded and query_folded in content.casefold() and len(current["query_messages"]) < 2:
                    current["query_messages"].append(message)
        finish_post()
        state = database.execute(
            "SELECT scanned, skipped FROM forum_index WHERE forum_id = ?", (forum_id,)
        ).fetchone()

    hits.sort(key=lambda hit: hit.created_at or 0, reverse=True)
    return hits, state[0] if state else 0, state[1] if state else 0


def message_text(message: discord.Message) -> str:
    parts = [message.content]
    for embed in message.embeds:
        parts.extend((embed.title or "", embed.description or ""))
        parts.extend(field.name + " " + field.value for field in embed.fields)
    return "\n".join(parts)


def raw_message_text(data: dict) -> str:
    parts = [data.get("content", "")]
    for embed in data.get("embeds", []):
        parts.extend((embed.get("title", ""), embed.get("description", "")))
        parts.extend(
            field.get("name", "") + " " + field.get("value", "")
            for field in embed.get("fields", [])
        )
    return "\n".join(part for part in parts if part)


def search_message(message: discord.Message) -> SearchMessage:
    return SearchMessage(
        message_id=message.id,
        author_id=message.author.id,
        author_name=message.author.display_name,
        author_avatar_url=str(message.author.display_avatar.url),
        content=message_text(message),
        jump_url=message.jump_url,
    )


def post_metadata(thread: discord.Thread, creator_name: str = "", creator_id: int | None = None) -> ForumPost:
    forum = thread.parent
    tag_names = {tag.id: tag.name for tag in forum.available_tags} if isinstance(forum, discord.ForumChannel) else {}
    member = thread.guild.get_member(thread.owner_id) if thread.owner_id else None
    return ForumPost(
        thread_id=thread.id,
        title=thread.name,
        jump_url=thread.jump_url,
        creator_id=creator_id if creator_id is not None else thread.owner_id,
        creator_name=creator_name or (member.display_name if member else ""),
        creator_avatar_url=str(member.display_avatar.url) if member else "",
        created_at=thread.created_at.timestamp() if thread.created_at else None,
        archived=thread.archived,
        tags=[tag_names[tag_id] for tag_id in thread.applied_tags if tag_id in tag_names],
        last_message_id=thread.last_message_id,
        messages=[],
    )


async def list_forum_threads(forum: discord.ForumChannel) -> list[discord.Thread]:
    threads = {thread.id: thread for thread in forum.threads}
    for thread in await forum.guild.active_threads():
        if thread.parent_id == forum.id:
            threads[thread.id] = thread
    async for thread in forum.archived_threads(limit=None):
        threads[thread.id] = thread
    return list(threads.values())


async def read_thread(thread: discord.Thread) -> ForumPost:
    messages = [message async for message in thread.history(limit=None, oldest_first=True)]
    starter = next((message for message in messages if message.id == thread.id), None)
    if starter is None:
        try:
            starter = await thread.fetch_message(thread.id)
            messages.insert(0, starter)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            pass

    creator_id = thread.owner_id or (starter.author.id if starter else None)
    post = post_metadata(
        thread,
        creator_name=starter.author.display_name if starter else "",
        creator_id=creator_id,
    )
    if not post.creator_name and creator_id:
        member = thread.guild.get_member(creator_id)
        post.creator_name = member.display_name if member else "작성자 정보 없음"
    if not post.creator_name:
        post.creator_name = "작성자 정보 없음"
    if starter:
        post.creator_avatar_url = str(starter.author.display_avatar.url)
    post.messages = [search_message(message) for message in messages]
    return post


def make_lock(forum_id: int) -> asyncio.Lock:
    return forum_locks.setdefault(forum_id, asyncio.Lock())


async def publish_progress(forum_id: int, message: str, progress=None) -> None:
    forum_progress[forum_id] = (message, time.monotonic())
    if progress:
        await progress(message)


async def wait_for_index_progress(
    forum_id: int,
    lock: asyncio.Lock,
    progress,
) -> None:
    last_message = None
    while lock.locked():
        current = forum_progress.get(forum_id)
        if current and time.monotonic() - current[1] <= 15:
            message = current[0]
        else:
            message = "레레가 게시판을 살펴보고 있어요. 조금만 기다려 주세요!"
        if message != last_message:
            await progress(message)
            last_message = message
        await asyncio.sleep(2)


async def search_forum(
    forum: discord.ForumChannel,
    query: str | None,
    author: discord.Member | None,
    store: ForumIndexStore,
    progress=None,
) -> tuple[list[ForumHit], int, int]:
    await load_forum_index(forum, store, progress)
    return await asyncio.to_thread(
        search_saved_index,
        store,
        forum.id,
        query,
        author.id if author else None,
    )


async def load_forum_index(
    forum: discord.ForumChannel,
    store: ForumIndexStore,
    progress=None,
    *,
    force_reconcile: bool = False,
) -> tuple[int, int]:
    lock = make_lock(forum.id)
    state = await asyncio.to_thread(store.index_state, forum.id)
    if state is not None and not force_reconcile and (
        time.time() - state[3] < FORUM_REFRESH_INTERVAL_SECONDS
        or forum.id in forum_background_refreshing
    ):
        await publish_progress(forum.id, "레레가 저장된 색인에서 글을 찾고 있어요!", progress)
        return state[0], state[1]

    await publish_progress(forum.id, "레레가 게시판을 살펴보고 있어요!", progress)
    if progress and lock.locked():
        await wait_for_index_progress(forum.id, lock, progress)
    async with lock:
        state = await asyncio.to_thread(store.index_state, forum.id)
        # Search only waits for a metadata reconciliation when the periodic
        # background check has fallen behind its freshness window.
        should_reconcile = state is not None and (
            force_reconcile or time.time() - state[3] >= FORUM_REFRESH_INTERVAL_SECONDS
        )

        if state is None:
            await publish_progress(
                forum.id,
                "레레가 이 게시판을 처음 살펴보고 있어요. 글이 많으면 조금 걸릴 수 있어요.",
                progress,
            )
            threads = await list_forum_threads(forum)
            estimated_pages = sum(
                max(1, math.ceil((max(getattr(thread, "total_message_sent", 0) or 0,
                                       thread.message_count or 0) + 1) / 100))
                for thread in threads
            )
            estimated_seconds = max(3, estimated_pages * 0.25 + len(threads) * 0.25)

            def eta_text(seconds: float) -> str:
                minutes = math.ceil(seconds / 60)
                return "1분 이내" if minutes <= 1 else f"약 {minutes}분"

            await publish_progress(
                forum.id,
                f"레레가 글을 찾고 있어요! 예상 소요시간은 {eta_text(estimated_seconds)}예요.\n"
                f"살펴본 게시글: 0/{len(threads)}",
                progress,
            )
            await asyncio.to_thread(store.begin_index, forum.id)
            scanned = 0
            skipped = 0
            scan_started = time.monotonic()
            last_progress = scan_started
            for position, thread in enumerate(threads, 1):
                try:
                    post = await read_thread(thread)
                except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                    skipped += 1
                    continue
                await asyncio.to_thread(store.replace_post, forum.id, post)
                scanned += 1
                now = time.monotonic()
                if position == len(threads) or position % 10 == 0 or now - last_progress >= 8:
                    elapsed = now - scan_started
                    remaining = elapsed / position * (len(threads) - position) if position else estimated_seconds
                    await publish_progress(
                        forum.id,
                        f"레레가 글을 찾고 있어요! 예상 소요시간은 {eta_text(remaining)}예요.\n"
                        f"살펴본 게시글: {position}/{len(threads)}",
                        progress,
                    )
                    last_progress = now
            await asyncio.to_thread(store.finish_index, forum.id, forum.guild.id, scanned, skipped)
            await publish_progress(forum.id, "레레가 찾은 글을 정리하고 있어요!", progress)
            return scanned, skipped

        if should_reconcile:
            await reconcile_forum(forum, store, progress)

        state = await asyncio.to_thread(store.index_state, forum.id)
        if state is None:
            await publish_progress(forum.id, "레레가 찾은 글을 정리하고 있어요!", progress)
            return 0, 0
        await publish_progress(forum.id, "레레가 찾은 글을 정리하고 있어요!", progress)
        return state[0], state[1]


async def reconcile_forum(forum: discord.ForumChannel, store: ForumIndexStore, progress=None) -> None:
    await publish_progress(
        forum.id, "레레가 새 글이나 바뀐 글이 있는지 살펴보고 있어요!", progress
    )
    threads = await list_forum_threads(forum)
    existing = await asyncio.to_thread(store.thread_metadata, forum.id)
    current_ids = {thread.id for thread in threads}
    await asyncio.to_thread(store.remove_threads_except, forum.id, current_ids)

    changed: list[discord.Thread] = []
    metadata_only: list[ForumPost] = []
    for thread in threads:
        post = post_metadata(thread)
        old = existing.get(thread.id)
        tags_json = json.dumps(post.tags, ensure_ascii=False)
        if old is None or (post.last_message_id is not None and old[2] != post.last_message_id):
            changed.append(thread)
        elif old[0] != post.title or old[1] != post.archived or old[3] != tags_json:
            metadata_only.append(post)

    for post in metadata_only:
        await asyncio.to_thread(store.upsert_post_metadata, forum.id, post)

    skipped = 0
    for position, thread in enumerate(changed, 1):
        try:
            post = await read_thread(thread)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            skipped += 1
            continue
        await asyncio.to_thread(store.replace_post, forum.id, post)
        if position == len(changed) or position % 10 == 0:
            await publish_progress(
                forum.id,
                f"레레가 새 글을 확인하고 있어요!\n"
                f"확인한 글: {position}/{len(changed)}",
                progress,
            )

    await asyncio.to_thread(store.update_checked, forum.id, forum.guild.id, skipped)


def post_from_thread_event(thread: discord.Thread, creator_name: str = "") -> ForumPost:
    post = post_metadata(thread, creator_name=creator_name)
    if not post.creator_name:
        post.creator_name = "작성자 정보 없음"
    return post


class SearchResultsView(discord.ui.View):
    PAGE_SIZE = 5

    def __init__(self, hits: list[ForumHit], forum: discord.ForumChannel, query: str | None,
                 author: discord.Member | None, scanned: int, skipped: int, store: ForumIndexStore):
        super().__init__(timeout=300)
        self.hits = hits
        self.forum = forum
        self.query = query
        self.author = author
        self.scanned = scanned
        self.skipped = skipped
        self.store = store
        self.page = 0

        self.back_ten = discord.ui.Button(label="<<", style=discord.ButtonStyle.secondary, row=0)
        self.back_ten.callback = self.previous_ten_pages
        self.add_item(self.back_ten)
        self.previous = discord.ui.Button(label="<", style=discord.ButtonStyle.secondary, row=0)
        self.previous.callback = self.previous_page
        self.add_item(self.previous)
        self.following = discord.ui.Button(label=">", style=discord.ButtonStyle.secondary, row=0)
        self.following.callback = self.next_page
        self.add_item(self.following)
        self.forward_ten = discord.ui.Button(label=">>", style=discord.ButtonStyle.secondary, row=0)
        self.forward_ten.callback = self.next_ten_pages
        self.add_item(self.forward_ten)
        self.first = discord.ui.Button(label="맨앞으로", style=discord.ButtonStyle.secondary, row=1)
        self.first.callback = self.first_page
        self.add_item(self.first)
        self.last = discord.ui.Button(label="맨뒤로", style=discord.ButtonStyle.secondary, row=1)
        self.last.callback = self.last_page
        self.add_item(self.last)
        self.update_buttons()

    async def load_page_avatars(self) -> None:
        start = self.page * self.PAGE_SIZE
        for hit in self.hits[start:start + self.PAGE_SIZE]:
            if hit.creator_avatar_url or not hit.creator_id:
                continue
            member = self.forum.guild.get_member(hit.creator_id)
            if member is None:
                try:
                    member = await self.forum.guild.fetch_member(hit.creator_id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    thread = self.forum.guild.get_thread(hit.thread_id)
                    if thread is None:
                        try:
                            channel = await self.forum.guild.fetch_channel(hit.thread_id)
                            thread = channel if isinstance(channel, discord.Thread) else None
                        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                            thread = None
                    if thread is None:
                        continue
                    try:
                        starter = await thread.fetch_message(hit.thread_id)
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        continue
                    member = starter.author
            hit.creator_name = member.display_name
            hit.creator_avatar_url = str(member.display_avatar.url)
            await asyncio.to_thread(
                self.store.save_creator_profile,
                self.forum.id,
                hit.creator_id,
                hit.creator_name,
                hit.creator_avatar_url,
            )

    @property
    def page_count(self) -> int:
        return max(1, (len(self.hits) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)

    def update_buttons(self) -> None:
        at_start = self.page == 0
        at_end = self.page >= self.page_count - 1
        self.back_ten.disabled = at_start
        self.previous.disabled = at_start
        self.first.disabled = at_start
        self.following.disabled = at_end
        self.forward_ten.disabled = at_end
        self.last.disabled = at_end

    def render(self) -> tuple[str, list[discord.Embed]]:
        criteria = []
        if self.query:
            criteria.append(f"검색어: {clean_text(self.query, 80)}")
        if self.author:
            criteria.append(f"작성자: {clean_text(self.author.display_name, 80)}")
        summary = f"#{self.forum.name} · {' · '.join(criteria)} · 검색 결과 {len(self.hits)}개"
        if self.skipped:
            summary += f" · 읽지 못한 게시글 {self.skipped}개 제외"

        start = self.page * self.PAGE_SIZE
        page_hits = self.hits[start:start + self.PAGE_SIZE]
        embeds: list[discord.Embed] = []
        for hit in page_hits:
            avatar_url = hit.creator_avatar_url
            if not avatar_url and hit.creator_id:
                member = self.forum.guild.get_member(hit.creator_id)
                if member:
                    avatar_url = str(member.display_avatar.url)
            embed = discord.Embed(
                title=clean_text(hit.title, 180),
                url=hit.jump_url,
                description="\n\n".join(hit.evidence)[:900] or "게시글 작성자와 일치해요.",
                color=discord.Color.blurple(),
            )
            embed.set_author(
                name=clean_text(hit.creator_name or "작성자 정보 없음", 80),
                icon_url=avatar_url or None,
            )
            state = "보관됨" if hit.archived else "진행 중"
            footer = []
            if hit.created_at:
                post_date = datetime.fromtimestamp(
                    hit.created_at, ZoneInfo("Asia/Seoul")
                ).strftime("%Y.%m.%d")
                footer.append(post_date)
            footer.extend((f"댓글 {max(0, hit.message_count - 1)}개", state))
            if hit.tags:
                footer.append("태그 · " + ", ".join(hit.tags))
            embed.set_footer(text=" · ".join(footer)[:200])
            embeds.append(embed)

        content = f"{summary} · {self.page + 1}/{self.page_count}페이지"
        return content, embeds

    async def change_page(self, interaction: discord.Interaction, delta: int) -> None:
        await interaction.response.defer()
        self.page = max(0, min(self.page_count - 1, self.page + delta))
        self.update_buttons()
        await self.load_page_avatars()
        content, embeds = self.render()
        await interaction.edit_original_response(content=content, embeds=embeds, view=self)

    async def previous_page(self, interaction: discord.Interaction) -> None:
        await self.change_page(interaction, -1)

    async def next_page(self, interaction: discord.Interaction) -> None:
        await self.change_page(interaction, 1)

    async def previous_ten_pages(self, interaction: discord.Interaction) -> None:
        await self.change_page(interaction, -10)

    async def next_ten_pages(self, interaction: discord.Interaction) -> None:
        await self.change_page(interaction, 10)

    async def first_page(self, interaction: discord.Interaction) -> None:
        await self.change_page(interaction, -self.page)

    async def last_page(self, interaction: discord.Interaction) -> None:
        await self.change_page(interaction, self.page_count - 1 - self.page)


async def post_result_and_remove_progress(
    interaction: discord.Interaction,
    content: str,
    *,
    embeds: list[discord.Embed] | None = None,
    view: discord.ui.View | None = None,
) -> None:
    try:
        await interaction.channel.send(
            content,
            embeds=embeds or [],
            view=view,
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except (discord.HTTPException, OSError) as exc:
        print(f"Forum search result delivery failed ({type(exc).__name__}).", flush=True)
        await interaction.edit_original_response(content="검색 결과를 채널에 올리지 못했어요. 잠시 후 다시 시도해 주세요.", embeds=[], view=None)
        return

    try:
        await interaction.delete_original_response()
    except (discord.HTTPException, OSError) as exc:
        print(f"Forum search progress cleanup failed ({type(exc).__name__}).", flush=True)


def install(bot: discord.Client, data_dir: Path) -> asyncio.Event:
    store = ForumIndexStore(data_dir / "forum-search.sqlite3")
    warm_complete = asyncio.Event()
    forum_locks.clear()
    forum_progress.clear()
    forum_background_refreshing.clear()
    warm_started = False
    refresh_task: asyncio.Task[None] | None = None

    async def refresh_indices_periodically() -> None:
        while not bot.is_closed():
            now = datetime.now(KOREA_TIMEZONE)
            next_refresh = now.replace(
                hour=FORUM_REFRESH_TIME_KST[0], minute=FORUM_REFRESH_TIME_KST[1], second=0, microsecond=0
            )
            if next_refresh <= now:
                next_refresh += timedelta(days=1)
            await asyncio.sleep((next_refresh - now).total_seconds())
            if bot.is_closed():
                return
            for guild in bot.guilds:
                forums = [channel for channel in guild.channels if isinstance(channel, discord.ForumChannel)]
                for forum in forums:
                    state = await asyncio.to_thread(store.index_state, forum.id)
                    if state is None or time.time() - state[3] < FORUM_REFRESH_INTERVAL_SECONDS:
                        continue
                    lock = make_lock(forum.id)
                    if lock.locked():
                        continue
                    forum_background_refreshing.add(forum.id)
                    try:
                        async with lock:
                            current = await asyncio.to_thread(store.index_state, forum.id)
                            if current is not None and time.time() - current[3] >= FORUM_REFRESH_INTERVAL_SECONDS:
                                await reconcile_forum(forum, store)
                    except (discord.HTTPException, sqlite3.Error, OSError) as exc:
                        print(
                            f"Forum search background refresh failed for #{forum.name} ({type(exc).__name__}).",
                            flush=True,
                        )
                    finally:
                        forum_background_refreshing.discard(forum.id)
                    await asyncio.sleep(0.1)

    async def warm_indices() -> None:
        nonlocal warm_started, refresh_task
        if warm_started:
            await warm_complete.wait()
            return
        warm_started = True
        try:
            for guild in bot.guilds:
                for forum in (channel for channel in guild.channels if isinstance(channel, discord.ForumChannel)):
                    try:
                        scanned, skipped = await load_forum_index(
                            forum,
                            store,
                            lambda message: _log_warm_progress(forum.name, message),
                            force_reconcile=True,
                        )
                        print(
                            f"Forum search index ready: #{forum.name} "
                            f"({scanned} posts, {skipped} skipped).",
                            flush=True,
                        )
                    except (discord.HTTPException, sqlite3.Error, OSError) as exc:
                        print(f"Forum search index warm-up failed for #{forum.name} ({type(exc).__name__}).", flush=True)
        finally:
            warm_complete.set()
            if refresh_task is None or refresh_task.done():
                refresh_task = asyncio.create_task(refresh_indices_periodically())

    async def on_message(message: discord.Message) -> None:
        thread = message.channel
        if not isinstance(thread, discord.Thread) or not isinstance(thread.parent, discord.ForumChannel):
            return
        lock = make_lock(thread.parent_id)
        async with lock:
            try:
                if await asyncio.to_thread(store.index_state, thread.parent_id) is None:
                    return
                post = post_from_thread_event(thread, message.author.display_name if message.id == thread.id else "")
                post.last_message_id = max(post.last_message_id or 0, message.id)
                if message.id == thread.id:
                    post.creator_avatar_url = str(message.author.display_avatar.url)
                await asyncio.to_thread(store.upsert_message, thread.parent_id, thread.guild.id, post, search_message(message))
            except (sqlite3.Error, OSError) as exc:
                print(f"Forum search index message update failed ({type(exc).__name__}).", flush=True)

    async def on_thread_create(thread: discord.Thread) -> None:
        if not isinstance(thread.parent, discord.ForumChannel):
            return
        lock = make_lock(thread.parent_id)
        async with lock:
            try:
                if await asyncio.to_thread(store.index_state, thread.parent_id) is None:
                    await asyncio.to_thread(store.upsert_post_metadata, thread.parent_id, post_from_thread_event(thread))
                    return
                post = post_from_thread_event(thread)
                try:
                    starter = await thread.fetch_message(thread.id)
                    post.creator_id = starter.author.id
                    post.creator_name = starter.author.display_name
                    post.creator_avatar_url = str(starter.author.display_avatar.url)
                    post.messages = [search_message(starter)]
                    post.last_message_id = max(post.last_message_id or 0, starter.id)
                    await asyncio.to_thread(store.replace_post, thread.parent_id, post)
                    await asyncio.to_thread(store.update_checked, thread.parent_id, thread.guild.id)
                except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                    post.last_message_id = None
                    await asyncio.to_thread(store.upsert_post_metadata, thread.parent_id, post)
            except (sqlite3.Error, OSError) as exc:
                print(f"Forum search index thread update failed ({type(exc).__name__}).", flush=True)

    async def on_thread_update(before: discord.Thread, after: discord.Thread) -> None:
        if not isinstance(after.parent, discord.ForumChannel):
            return
        lock = make_lock(after.parent_id)
        async with lock:
            try:
                await asyncio.to_thread(store.upsert_post_metadata, after.parent_id, post_from_thread_event(after))
            except (sqlite3.Error, OSError) as exc:
                print(f"Forum search index thread update failed ({type(exc).__name__}).", flush=True)

    async def on_thread_delete(thread: discord.Thread) -> None:
        forum_id = thread.parent_id
        if await asyncio.to_thread(store.index_state, forum_id) is None:
            return
        lock = make_lock(forum_id)
        async with lock:
            try:
                await asyncio.to_thread(store.delete_thread, forum_id, thread.id)
            except (sqlite3.Error, OSError) as exc:
                print(f"Forum search index thread delete failed ({type(exc).__name__}).", flush=True)

    async def on_raw_message_edit(payload: discord.RawMessageUpdateEvent) -> None:
        thread_id = payload.channel_id
        channel = bot.get_channel(thread_id)
        forum_id = channel.parent_id if isinstance(channel, discord.Thread) else None
        if forum_id is None:
            forum_id = await asyncio.to_thread(store.forum_for_thread, thread_id)
        if forum_id is None:
            return
        lock = make_lock(forum_id)
        async with lock:
            try:
                if await asyncio.to_thread(store.index_state, forum_id) is None:
                    return
                thread = channel if isinstance(channel, discord.Thread) else bot.get_channel(thread_id)
                if not isinstance(thread, discord.Thread):
                    if "content" in payload.data or "embeds" in payload.data:
                        await asyncio.to_thread(
                            store.update_message_content, thread_id, payload.message_id,
                            raw_message_text(payload.data),
                        )
                    return
                try:
                    message = await thread.fetch_message(payload.message_id)
                    post = post_from_thread_event(thread)
                    post.last_message_id = max(post.last_message_id or 0, message.id)
                    await asyncio.to_thread(
                        store.upsert_message, forum_id, thread.guild.id, post, search_message(message),
                    )
                except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                    if "content" in payload.data or "embeds" in payload.data:
                        await asyncio.to_thread(
                            store.update_message_content, thread_id, payload.message_id,
                            raw_message_text(payload.data),
                        )
            except (sqlite3.Error, OSError) as exc:
                print(f"Forum search index message edit failed ({type(exc).__name__}).", flush=True)

    async def on_raw_message_delete(payload: discord.RawMessageDeleteEvent) -> None:
        channel = bot.get_channel(payload.channel_id)
        if isinstance(channel, discord.Thread):
            forum_id = channel.parent_id
        else:
            forum_id = await asyncio.to_thread(store.forum_for_thread, payload.channel_id)
        if forum_id is None:
            return
        lock = make_lock(forum_id)
        async with lock:
            try:
                await asyncio.to_thread(store.delete_message, channel.id, payload.message_id)
            except (sqlite3.Error, OSError) as exc:
                print(f"Forum search index message delete failed ({type(exc).__name__}).", flush=True)

    async def on_raw_bulk_message_delete(payload: discord.RawBulkMessageDeleteEvent) -> None:
        channel = bot.get_channel(payload.channel_id)
        if isinstance(channel, discord.Thread):
            forum_id = channel.parent_id
        else:
            forum_id = await asyncio.to_thread(store.forum_for_thread, payload.channel_id)
        if forum_id is None:
            return
        lock = make_lock(forum_id)
        async with lock:
            try:
                for message_id in payload.message_ids:
                    await asyncio.to_thread(store.delete_message, channel.id, message_id)
            except (sqlite3.Error, OSError) as exc:
                print(f"Forum search index bulk delete failed ({type(exc).__name__}).", flush=True)

    bot.add_listener(warm_indices, "on_ready")
    bot.add_listener(on_message, "on_message")
    bot.add_listener(on_thread_create, "on_thread_create")
    bot.add_listener(on_thread_update, "on_thread_update")
    bot.add_listener(on_thread_delete, "on_thread_delete")
    bot.add_listener(on_raw_message_edit, "on_raw_message_edit")
    bot.add_listener(on_raw_message_delete, "on_raw_message_delete")
    bot.add_listener(on_raw_bulk_message_delete, "on_raw_bulk_message_delete")

    @bot.tree.command(name="검색", description="원하시는 글을 게시판에서 찾아드릴게요!")
    @app_commands.guild_only()
    @app_commands.rename(forum="게시판", query="검색어", author="작성자")
    @app_commands.describe(
        forum="검색할 포럼 게시판",
        query="게시글 제목·본문·댓글에서 찾을 단어 또는 문구",
        author="검색 결과에 포함할 게시글 작성자",
    )
    async def search(
        interaction: discord.Interaction,
        forum: discord.ForumChannel,
        query: str | None = None,
        author: discord.Member | None = None,
    ) -> None:
        query = query.strip() if query else None
        if query and len(query) > 100:
            await interaction.response.send_message("검색어는 100자 이내로 적어 주세요.", ephemeral=True)
            return
        if not query and author is None:
            await interaction.response.send_message("검색어 또는 작성자를 입력해 주세요.", ephemeral=True)
            return
        member = interaction.guild.me if interaction.guild else None
        permissions = forum.permissions_for(member) if member else discord.Permissions.none()
        user_permissions = forum.permissions_for(interaction.user) if isinstance(interaction.user, discord.Member) else discord.Permissions.none()
        if (not permissions.view_channel or not permissions.read_message_history
                or not user_permissions.view_channel or not user_permissions.read_message_history):
            await interaction.response.send_message(
                "이 게시판의 게시글을 읽을 권한이 없어요. 레레에게 채널 보기와 메시지 기록 보기 권한을 주세요.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(thinking=True)

        async def update_progress(text: str) -> None:
            try:
                await interaction.edit_original_response(content=text, embeds=[], view=None)
            except (discord.HTTPException, OSError):
                pass

        try:
            hits, scanned, skipped = await search_forum(forum, query, author, store, update_progress)
        except discord.Forbidden:
            await interaction.edit_original_response(content="게시판을 읽지 못했어요. 채널 권한을 확인해 주세요.")
            return
        except (discord.HTTPException, sqlite3.Error, OSError) as exc:
            print(f"Forum search failed ({type(exc).__name__}).", flush=True)
            await interaction.edit_original_response(content="검색 중 문제가 생겼어요. 잠시 후 다시 시도해 주세요.")
            return

        if not hits:
            content = "조건에 맞는 게시글이 없어요."
            if skipped:
                content += f"\n읽지 못한 게시글 {skipped}개가 있어요. 레레의 메시지 기록 권한을 확인해 주세요."
            await post_result_and_remove_progress(interaction, content)
            return

        view = SearchResultsView(hits, forum, query, author, scanned, skipped, store)
        await view.load_page_avatars()
        content, embeds = view.render()
        await post_result_and_remove_progress(interaction, content, embeds=embeds, view=view)

    return warm_complete


async def _log_warm_progress(forum_name: str, message: str) -> None:
    if message.strip() == "레레가 찾은 글을 정리하고 있어요!":
        return
    print(f"Forum search warm-up #{forum_name}: {' | '.join(message.splitlines())}", flush=True)


forum_locks: dict[int, asyncio.Lock] = {}
forum_progress: dict[int, tuple[str, float]] = {}
forum_background_refreshing: set[int] = set()
