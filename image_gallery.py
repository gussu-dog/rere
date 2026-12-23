from __future__ import annotations

import asyncio
import math
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import discord
from discord import app_commands


IMAGE_EXTENSIONS = {
    ".apng", ".avif", ".bmp", ".gif", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp",
}
EXCLUDED_CHANNEL_NAME = "일반"
IMAGE_REFRESH_TIME_KST = (4, 30)
KOREA_TIMEZONE = timezone(timedelta(hours=9))


@dataclass
class ImageResult:
    guild_id: int
    parent_id: int
    source_id: int
    source_name: str
    message_id: int
    author_id: int
    author_name: str
    created_at: float
    asset_key: str
    image_url: str
    filename: str
    jump_url: str


class ImageIndexStore:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "CREATE TABLE IF NOT EXISTS image_index_state ("
                "guild_id INTEGER PRIMARY KEY, ready INTEGER NOT NULL DEFAULT 0, "
                "scanned_messages INTEGER NOT NULL DEFAULT 0, skipped_sources INTEGER NOT NULL DEFAULT 0, "
                "updated_at REAL NOT NULL DEFAULT 0)"
            )
            database.execute(
                "CREATE TABLE IF NOT EXISTS image_sources ("
                "guild_id INTEGER NOT NULL, source_id INTEGER NOT NULL, parent_id INTEGER NOT NULL, "
                "source_name TEXT NOT NULL, last_message_id INTEGER NOT NULL DEFAULT 0, "
                "PRIMARY KEY (guild_id, source_id))"
            )
            database.execute(
                "CREATE TABLE IF NOT EXISTS image_items ("
                "guild_id INTEGER NOT NULL, parent_id INTEGER NOT NULL, source_id INTEGER NOT NULL, "
                "source_name TEXT NOT NULL, message_id INTEGER NOT NULL, author_id INTEGER NOT NULL, "
                "author_name TEXT NOT NULL, created_at REAL NOT NULL, asset_key TEXT NOT NULL, "
                "image_url TEXT NOT NULL, filename TEXT NOT NULL, jump_url TEXT NOT NULL, "
                "PRIMARY KEY (source_id, message_id, asset_key))"
            )
            database.execute(
                "CREATE INDEX IF NOT EXISTS image_items_author_date "
                "ON image_items (guild_id, author_id, created_at DESC)"
            )
            database.execute(
                "CREATE INDEX IF NOT EXISTS image_items_parent "
                "ON image_items (guild_id, parent_id)"
            )
            # Remove link-preview images indexed by older versions. Only
            # actual message attachments belong in the user image gallery.
            database.execute("DELETE FROM image_items WHERE asset_key LIKE 'embed:%'")

    def begin_guild_scan(self, guild_id: int) -> None:
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "INSERT OR IGNORE INTO image_index_state "
                "(guild_id, ready, scanned_messages, skipped_sources, updated_at) VALUES (?, 0, 0, 0, ?)",
                (guild_id, time.time()),
            )

    def ready_state(self, guild_id: int) -> tuple[bool, int, int]:
        with closing(sqlite3.connect(self.path)) as database:
            row = database.execute(
                "SELECT ready, scanned_messages, skipped_sources FROM image_index_state WHERE guild_id=?",
                (guild_id,),
            ).fetchone()
        return (bool(row[0]), int(row[1]), int(row[2])) if row else (False, 0, 0)

    def finish_guild_scan(self, guild_id: int, scanned: int, skipped: int) -> None:
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "INSERT INTO image_index_state (guild_id, ready, scanned_messages, skipped_sources, updated_at) "
                "VALUES (?, 1, ?, ?, ?) ON CONFLICT(guild_id) DO UPDATE SET ready=1, "
                "scanned_messages=excluded.scanned_messages, skipped_sources=excluded.skipped_sources, "
                "updated_at=excluded.updated_at",
                (guild_id, scanned, skipped, time.time()),
            )

    def source_cursor(self, guild_id: int, source_id: int) -> int | None:
        with closing(sqlite3.connect(self.path)) as database:
            row = database.execute(
                "SELECT last_message_id FROM image_sources WHERE guild_id=? AND source_id=?",
                (guild_id, source_id),
            ).fetchone()
        return int(row[0]) if row else None

    def save_batch(
        self,
        guild_id: int,
        source_id: int,
        parent_id: int,
        source_name: str,
        messages: list[dict],
        last_message_id: int,
    ) -> None:
        with closing(sqlite3.connect(self.path)) as database, database:
            for message in messages:
                database.execute(
                    "DELETE FROM image_items WHERE source_id=? AND message_id=?",
                    (source_id, message["message_id"]),
                )
                database.executemany(
                    "INSERT OR REPLACE INTO image_items "
                    "(guild_id, parent_id, source_id, source_name, message_id, author_id, author_name, "
                    "created_at, asset_key, image_url, filename, jump_url) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            guild_id, parent_id, source_id, source_name, message["message_id"],
                            message["author_id"], message["author_name"], message["created_at"],
                            asset.key, asset.url, asset.filename, message["jump_url"],
                        )
                        for asset in message["assets"]
                    ],
                )
            database.execute(
                "INSERT INTO image_sources (guild_id, source_id, parent_id, source_name, last_message_id) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(guild_id, source_id) DO UPDATE SET "
                "parent_id=excluded.parent_id, source_name=excluded.source_name, "
                "last_message_id=MAX(image_sources.last_message_id, excluded.last_message_id)",
                (guild_id, source_id, parent_id, source_name, last_message_id),
            )

    def query_images(self, guild_id: int, author_id: int) -> list[ImageResult]:
        with closing(sqlite3.connect(self.path)) as database:
            rows = database.execute(
                "SELECT guild_id, parent_id, source_id, source_name, message_id, author_id, author_name, "
                "created_at, asset_key, image_url, filename, jump_url FROM image_items "
                "WHERE guild_id=? AND author_id=? ORDER BY created_at DESC, message_id DESC, asset_key",
                (guild_id, author_id),
            ).fetchall()
        return [ImageResult(*row) for row in rows]

    def update_asset_url(self, source_id: int, message_id: int, asset_key: str, url: str) -> None:
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "UPDATE image_items SET image_url=? WHERE source_id=? AND message_id=? AND asset_key=?",
                (url, source_id, message_id, asset_key),
            )

    def delete_asset(self, source_id: int, message_id: int, asset_key: str) -> None:
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "DELETE FROM image_items WHERE source_id=? AND message_id=? AND asset_key=?",
                (source_id, message_id, asset_key),
            )

    def delete_message(self, source_id: int, message_id: int) -> None:
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "DELETE FROM image_items WHERE source_id=? AND message_id=?", (source_id, message_id)
            )

    def delete_source(self, source_id: int) -> None:
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute("DELETE FROM image_items WHERE source_id=?", (source_id,))
            database.execute("DELETE FROM image_sources WHERE source_id=?", (source_id,))

    def delete_parent(self, guild_id: int, parent_id: int) -> None:
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "DELETE FROM image_items WHERE guild_id=? AND parent_id=?", (guild_id, parent_id)
            )
            database.execute(
                "DELETE FROM image_sources WHERE guild_id=? AND parent_id=?", (guild_id, parent_id)
            )


@dataclass(frozen=True)
class ImageAsset:
    key: str
    url: str
    filename: str


def _is_image(filename: str, content_type: str | None, url: str) -> bool:
    if content_type and content_type.casefold().startswith("image/"):
        return True
    extension = Path(urlsplit(url).path).suffix.casefold()
    if not extension:
        extension = Path(filename).suffix.casefold()
    return extension in IMAGE_EXTENSIONS


def message_assets(message: discord.Message) -> list[ImageAsset]:
    result: list[ImageAsset] = []
    seen: set[str] = set()
    for attachment in message.attachments:
        url = str(attachment.url)
        if not _is_image(attachment.filename, attachment.content_type, url) or url in seen:
            continue
        seen.add(url)
        result.append(ImageAsset(f"attachment:{attachment.id}", url, attachment.filename or "이미지"))
    return result


def source_parent(source: discord.abc.GuildChannel) -> discord.abc.GuildChannel | None:
    if isinstance(source, discord.Thread):
        return source.parent
    if isinstance(source, discord.TextChannel):
        return source
    return None


def source_label(source: discord.abc.GuildChannel, parent: discord.abc.GuildChannel) -> str:
    if isinstance(source, discord.Thread):
        return f"#{parent.name} · {source.name}"
    return f"#{parent.name}"


def can_read_history(channel: discord.abc.GuildChannel, member: discord.Member) -> bool:
    permissions = channel.permissions_for(member)
    return permissions.view_channel and permissions.read_message_history


def is_excluded_parent(channel: discord.abc.GuildChannel) -> bool:
    return channel.name.casefold() == EXCLUDED_CHANNEL_NAME.casefold()


def _message_record(message: discord.Message) -> dict:
    return {
        "message_id": message.id,
        "author_id": message.author.id,
        "author_name": getattr(message.author, "display_name", message.author.name),
        "created_at": message.created_at.timestamp(),
        "jump_url": message.jump_url,
        "assets": message_assets(message),
    }


async def _image_sources(
    guild: discord.Guild,
    bot_member: discord.Member,
) -> tuple[list[tuple[discord.abc.GuildChannel, discord.abc.GuildChannel]], int]:
    roots: list[discord.abc.GuildChannel] = [
        channel for channel in [*guild.text_channels, *guild.forums]
        if not is_excluded_parent(channel)
    ]
    sources: dict[int, tuple[discord.abc.GuildChannel, discord.abc.GuildChannel]] = {}
    skipped = 0

    for root in roots:
        if not can_read_history(root, bot_member):
            skipped += 1
            continue
        if isinstance(root, discord.TextChannel):
            sources[root.id] = (root, root)

    def add_thread(thread: discord.Thread) -> None:
        nonlocal skipped
        if thread.type == discord.ChannelType.private_thread:
            return
        parent = thread.parent or guild.get_channel(thread.parent_id)
        if not isinstance(parent, (discord.TextChannel, discord.ForumChannel)):
            return
        if is_excluded_parent(parent):
            return
        if not can_read_history(parent, bot_member):
            return
        sources[thread.id] = (thread, parent)

    try:
        for thread in await guild.active_threads():
            add_thread(thread)
    except (discord.Forbidden, discord.HTTPException):
        skipped += 1

    for root in roots:
        if not can_read_history(root, bot_member):
            continue
        try:
            async for thread in root.archived_threads(limit=None):
                add_thread(thread)
        except (discord.Forbidden, discord.HTTPException, AttributeError):
            skipped += 1

    return sorted(sources.values(), key=lambda pair: pair[0].id), skipped


def _source_name(source: discord.abc.GuildChannel, parent: discord.abc.GuildChannel) -> str:
    return source_label(source, parent)


def _safe_text(value: str, limit: int = 160) -> str:
    value = " ".join((value or "").split())
    value = discord.utils.escape_mentions(discord.utils.escape_markdown(value))
    return value if len(value) <= limit else value[:limit - 1] + "…"


def _current_source_name(guild: discord.Guild, image: ImageResult) -> str:
    source = guild.get_channel(image.source_id) or guild.get_thread(image.source_id)
    if isinstance(source, (discord.TextChannel, discord.Thread)):
        parent = source_parent(source)
        if parent is not None:
            return _source_name(source, parent)
    return image.source_name


class ImageGalleryView(discord.ui.LayoutView):
    PAGE_SIZE = 10

    def __init__(self, bot: discord.Client, store: ImageIndexStore, guild: discord.Guild,
                 author: discord.Member, images: list[ImageResult], *, skipped_sources: int = 0):
        super().__init__(timeout=1800)
        self.bot = bot
        self.store = store
        self.guild = guild
        self.author = author
        self.images = images
        self.skipped_sources = skipped_sources
        self.page = 0
        self.page_images: list[ImageResult] = []
        self._build_components()

    @property
    def page_count(self) -> int:
        return max(1, math.ceil(len(self.images) / self.PAGE_SIZE))

    def _buttons(self) -> None:
        at_start = self.page == 0
        at_end = self.page >= self.page_count - 1
        first_row = discord.ui.ActionRow()
        for label, delta, disabled in (
            ("<<", -10, at_start), ("<", -1, at_start), (">", 1, at_end), (">>", 10, at_end),
        ):
            button = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary, disabled=disabled)

            async def callback(interaction: discord.Interaction, *, amount: int = delta) -> None:
                await self.change_page(interaction, amount)

            button.callback = callback
            first_row.add_item(button)
        self.add_item(first_row)

        ends_row = discord.ui.ActionRow()
        for label, target, disabled in (
            ("맨앞으로", 0, at_start), ("맨뒤로", self.page_count - 1, at_end),
        ):
            button = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary, disabled=disabled)

            async def callback(interaction: discord.Interaction, *, destination: int = target) -> None:
                await self.set_page(interaction, destination)

            button.callback = callback
            ends_row.add_item(button)
        self.add_item(ends_row)

    def _build_components(self) -> None:
        self.clear_items()
        header = (
            f"**요청하신 이미지를 모두 가져왔어요!**\n"
            f"{_safe_text(self.author.display_name, 80)} 님 · 총 {len(self.images)}장 · "
            f"{self.page + 1}/{self.page_count}페이지"
        )
        if self.skipped_sources:
            header += f"\n권한이 없어 확인하지 못한 채널 {self.skipped_sources}곳은 제외했어요."
        self.add_item(discord.ui.TextDisplay(header))

        if self.page_images:
            gallery = discord.ui.MediaGallery(*[
                discord.MediaGalleryItem(
                    image.image_url,
                    description=_safe_text(image.filename, 200),
                )
                for image in self.page_images
            ])
            self.add_item(gallery)
            self.add_item(discord.ui.Separator())
            details = ["**게시글 정보**"]
            start = self.page * self.PAGE_SIZE
            for offset, image in enumerate(self.page_images):
                date = datetime.fromtimestamp(image.created_at, ZoneInfo("Asia/Seoul")).strftime("%Y.%m.%d")
                label = _safe_text(_current_source_name(self.guild, image), 100)
                filename = _safe_text(image.filename, 90)
                details.append(
                    f"**{start + offset + 1}.** {label} · {date} · {filename} · "
                    f"[게시글 보기]({image.jump_url})"
                )
            self.add_item(discord.ui.TextDisplay("\n".join(details)))
        else:
            self.add_item(discord.ui.TextDisplay("현재 페이지에 표시할 수 있는 이미지가 없어요."))
        self._buttons()

    async def refresh_page_images(self) -> None:
        # Permissions can change while the public gallery is open. Re-check
        # access before every page refresh so private sources never leak later.
        self.images = [image for image in self.images if _everyone_can_see(self.guild, image)]
        self.page = min(self.page, self.page_count - 1)
        for _attempt in range(3):
            start = self.page * self.PAGE_SIZE
            page = self.images[start:start + self.PAGE_SIZE]
            messages: dict[tuple[int, int], discord.Message | None] = {}
            missing_messages: set[tuple[int, int]] = set()
            missing_assets: set[tuple[int, int, str]] = set()
            available: list[ImageResult] = []

            for image in page:
                message_key = (image.source_id, image.message_id)
                if message_key not in messages:
                    source = self.guild.get_channel(image.source_id) or self.guild.get_thread(image.source_id)
                    if source is None:
                        try:
                            source = await self.guild.fetch_channel(image.source_id)
                        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                            source = None
                    if not isinstance(source, (discord.TextChannel, discord.Thread)):
                        messages[message_key] = None
                        missing_messages.add(message_key)
                        continue
                    if source_parent(source) is None:
                        messages[message_key] = None
                        missing_messages.add(message_key)
                        continue
                    try:
                        messages[message_key] = await source.fetch_message(image.message_id)
                    except discord.NotFound:
                        messages[message_key] = None
                        missing_messages.add(message_key)
                    except (discord.Forbidden, discord.HTTPException, OSError):
                        messages[message_key] = None

                message = messages[message_key]
                if message is None:
                    continue
                assets = {asset.key: asset for asset in message_assets(message)}
                asset = assets.get(image.asset_key)
                if asset is None:
                    missing_assets.add((image.source_id, image.message_id, image.asset_key))
                    continue
                image.image_url = asset.url
                image.filename = asset.filename
                await asyncio.to_thread(
                    self.store.update_asset_url, image.source_id, image.message_id, image.asset_key, asset.url
                )
                available.append(image)

            if not missing_messages and not missing_assets:
                self.page_images = available
                return

            self.images = [
                image for image in self.images
                if (image.source_id, image.message_id) not in missing_messages
                and (image.source_id, image.message_id, image.asset_key) not in missing_assets
            ]
            for source_id, message_id in missing_messages:
                await asyncio.to_thread(self.store.delete_message, source_id, message_id)
            for source_id, message_id, asset_key in missing_assets:
                await asyncio.to_thread(self.store.delete_asset, source_id, message_id, asset_key)
            self.page = min(self.page, self.page_count - 1)

        self.page_images = available

    async def send_page(self, interaction: discord.Interaction) -> None:
        await self.refresh_page_images()
        self._build_components()
        await interaction.edit_original_response(view=self)

    async def change_page(self, interaction: discord.Interaction, delta: int) -> None:
        await interaction.response.defer()
        self.page = max(0, min(self.page_count - 1, self.page + delta))
        await self.send_page(interaction)

    async def set_page(self, interaction: discord.Interaction, page: int) -> None:
        await interaction.response.defer()
        self.page = max(0, min(self.page_count - 1, page))
        await self.send_page(interaction)


def _user_can_see(guild: discord.Guild, member: discord.Member, image: ImageResult) -> bool:
    parent = guild.get_channel(image.parent_id)
    if parent is None:
        source = guild.get_channel(image.source_id) or guild.get_thread(image.source_id)
        parent = source_parent(source) if isinstance(source, (discord.TextChannel, discord.Thread)) else None
    return isinstance(parent, (discord.TextChannel, discord.ForumChannel)) and can_read_history(parent, member)


def _everyone_can_see(guild: discord.Guild, image: ImageResult) -> bool:
    parent = guild.get_channel(image.parent_id)
    if parent is None:
        source = guild.get_channel(image.source_id) or guild.get_thread(image.source_id)
        parent = source_parent(source) if isinstance(source, (discord.TextChannel, discord.Thread)) else None
    if not isinstance(parent, (discord.TextChannel, discord.ForumChannel)):
        return False

    permissions = parent.permissions_for(guild.default_role)
    if not permissions.view_channel or not permissions.read_message_history:
        return False

    # A channel may be visible to @everyone while a role or member overwrite
    # hides it from some readers. Exclude those sources from a public gallery.
    channels = [parent]
    category = getattr(parent, "category", None)
    if category is not None:
        channels.append(category)
    for channel in channels:
        for overwrite in channel.overwrites.values():
            denied, _allowed = overwrite.pair()
            if denied.view_channel or denied.read_message_history:
                return False
    return True


async def _refreshable_message_channel(guild: discord.Guild, source_id: int):
    channel = guild.get_channel(source_id) or guild.get_thread(source_id)
    if channel is not None:
        return channel
    try:
        return await guild.fetch_channel(source_id)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        return None


def install(bot: discord.Client, data_dir: Path, forum_warm_complete: asyncio.Event | None = None) -> None:
    store = ImageIndexStore(data_dir / "image-gallery.sqlite3")
    warm_started = False
    scan_locks: dict[int, asyncio.Lock] = {}

    async def scan_guild(guild: discord.Guild) -> None:
        lock = scan_locks.setdefault(guild.id, asyncio.Lock())
        async with lock:
            await asyncio.to_thread(store.begin_guild_scan, guild.id)
            for channel in [*guild.text_channels, *guild.forums]:
                if is_excluded_parent(channel):
                    await asyncio.to_thread(store.delete_parent, guild.id, channel.id)
            bot_member = guild.me
            if bot_member is None:
                await asyncio.to_thread(store.finish_guild_scan, guild.id, 0, 1)
                return
            try:
                sources, skipped = await _image_sources(guild, bot_member)
            except (discord.HTTPException, OSError, AttributeError) as exc:
                print(f"Image gallery source list failed ({type(exc).__name__}).", flush=True)
                return

            scanned = 0
            skipped_total = skipped
            started = time.monotonic()
            last_log = started
            print(f"Image gallery indexing started: guild {guild.id}, {len(sources)} text sources.", flush=True)
            for source, parent in sources:
                source_id = source.id
                parent_id = parent.id
                name = _source_name(source, parent)
                cursor = await asyncio.to_thread(store.source_cursor, guild.id, source_id)
                last_message_id = cursor or 0
                if cursor is not None and (
                    source.last_message_id is None or source.last_message_id <= cursor
                ):
                    continue
                batch: list[dict] = []
                try:
                    history = source.history(
                        limit=None,
                        oldest_first=True,
                        after=discord.Object(id=cursor) if cursor is not None else None,
                    )
                    async for message in history:
                        record = _message_record(message)
                        batch.append(record)
                        last_message_id = max(last_message_id, message.id)
                        scanned += 1
                        if len(batch) >= 100:
                            await asyncio.to_thread(
                                store.save_batch, guild.id, source_id, parent_id, name, batch, last_message_id
                            )
                            batch.clear()
                        now = time.monotonic()
                        if scanned % 500 == 0 or now - last_log >= 10:
                            print(
                                f"Image gallery indexing: guild {guild.id}, {scanned} messages, "
                                f"{len(sources)} sources, elapsed {int(now - started)}s.",
                                flush=True,
                            )
                            last_log = now
                    if batch or cursor is None:
                        await asyncio.to_thread(
                            store.save_batch, guild.id, source_id, parent_id, name, batch,
                            last_message_id or source.last_message_id or 0,
                        )
                except (discord.Forbidden, discord.HTTPException, OSError, sqlite3.Error) as exc:
                    skipped_total += 1
                    if batch:
                        try:
                            await asyncio.to_thread(
                                store.save_batch, guild.id, source_id, parent_id, name, batch, last_message_id
                            )
                        except (sqlite3.Error, OSError):
                            pass
                    print(
                        f"Image gallery source skipped: {name} ({type(exc).__name__}).",
                        flush=True,
                    )
                    continue
            await asyncio.to_thread(store.finish_guild_scan, guild.id, scanned, skipped_total)
            print(
                f"Image gallery index ready: guild {guild.id}, {scanned} messages, "
                f"{skipped_total} skipped sources, elapsed {int(time.monotonic() - started)}s.",
                flush=True,
            )

    async def refresh_indices_periodically() -> None:
        while not bot.is_closed():
            now = datetime.now(KOREA_TIMEZONE)
            next_refresh = now.replace(
                hour=IMAGE_REFRESH_TIME_KST[0], minute=IMAGE_REFRESH_TIME_KST[1], second=0, microsecond=0
            )
            if next_refresh <= now:
                next_refresh += timedelta(days=1)
            await asyncio.sleep((next_refresh - now).total_seconds())
            if bot.is_closed():
                return
            for guild in bot.guilds:
                try:
                    await scan_guild(guild)
                except (discord.HTTPException, OSError, sqlite3.Error) as exc:
                    print(f"Image gallery daily refresh failed ({type(exc).__name__}).", flush=True)

    async def warm_indices() -> None:
        nonlocal warm_started
        if warm_started:
            return
        warm_started = True
        if forum_warm_complete is not None:
            await forum_warm_complete.wait()
        # Avoid a history scan on every reconnect. Catch up daily and before
        # image searches, using each source's persisted message cursor.
        asyncio.create_task(refresh_indices_periodically())

    async def index_live_message(message: discord.Message) -> None:
        if message.guild is None:
            return
        source = message.channel
        if isinstance(source, discord.Thread):
            parent = source.parent
            if parent is None:
                parent = message.guild.get_channel(source.parent_id)
            if not isinstance(parent, (discord.TextChannel, discord.ForumChannel)):
                return
            if source.type == discord.ChannelType.private_thread:
                return
        elif isinstance(source, discord.TextChannel):
            parent = source
        else:
            # Voice, stage, category, and other non-text channels are deliberately excluded.
            return
        if is_excluded_parent(parent):
            await asyncio.to_thread(store.delete_message, source.id, message.id)
            return
        record = _message_record(message)
        lock = scan_locks.setdefault(message.guild.id, asyncio.Lock())
        try:
            async with lock:
                ready, _scanned, _skipped = await asyncio.to_thread(store.ready_state, message.guild.id)
                if not ready:
                    return
                await asyncio.to_thread(
                    store.save_batch,
                    message.guild.id,
                    source.id,
                    parent.id,
                    _source_name(source, parent),
                    [record],
                    message.id,
                )
        except (sqlite3.Error, OSError) as exc:
            print(f"Image gallery live update failed ({type(exc).__name__}).", flush=True)

    async def on_raw_message_edit(payload: discord.RawMessageUpdateEvent) -> None:
        guild = bot.get_guild(payload.guild_id) if payload.guild_id else None
        if guild is None:
            return
        channel = await _refreshable_message_channel(guild, payload.channel_id)
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            return
        try:
            message = await channel.fetch_message(payload.message_id)
        except discord.NotFound:
            await asyncio.to_thread(store.delete_message, payload.channel_id, payload.message_id)
            return
        except (discord.Forbidden, discord.HTTPException, OSError):
            return
        await index_live_message(message)

    async def on_raw_message_delete(payload: discord.RawMessageDeleteEvent) -> None:
        await asyncio.to_thread(store.delete_message, payload.channel_id, payload.message_id)

    async def on_raw_bulk_message_delete(payload: discord.RawBulkMessageDeleteEvent) -> None:
        for message_id in payload.message_ids:
            await asyncio.to_thread(store.delete_message, payload.channel_id, message_id)

    async def on_thread_delete(thread: discord.Thread) -> None:
        await asyncio.to_thread(store.delete_source, thread.id)

    bot.add_listener(warm_indices, "on_ready")
    bot.add_listener(index_live_message, "on_message")
    bot.add_listener(on_raw_message_edit, "on_raw_message_edit")
    bot.add_listener(on_raw_message_delete, "on_raw_message_delete")
    bot.add_listener(on_raw_bulk_message_delete, "on_raw_bulk_message_delete")
    bot.add_listener(on_thread_delete, "on_thread_delete")

    @bot.tree.command(name="이미지모아보기", description="유저가 올린 이미지를 모아서 보여줄게요!")
    @app_commands.guild_only()
    @app_commands.rename(author="작성자")
    @app_commands.describe(author="이미지를 모아볼 유저를 선택해 주세요.")
    async def image_gallery(interaction: discord.Interaction, author: discord.Member) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("서버에서만 사용할 수 있어요.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        try:
            await scan_guild(guild)
        except (discord.HTTPException, OSError, sqlite3.Error) as exc:
            print(f"Image gallery search refresh failed ({type(exc).__name__}).", flush=True)
            await interaction.edit_original_response(content="이미지 목록을 갱신하지 못했어요. 잠시 후 다시 시도해 주세요.")
            return
        ready, _scanned, skipped = await asyncio.to_thread(store.ready_state, guild.id)
        if not ready:
            await interaction.edit_original_response(
                "레레가 이미지 목록을 준비하고 있어요. 색인이 끝난 뒤 다시 시도해 주세요.",
            )
            return

        images = await asyncio.to_thread(store.query_images, guild.id, author.id)
        images = [
            image for image in images
            if _user_can_see(guild, interaction.user, image)
            and _everyone_can_see(guild, image)
            and (guild.me is None or _user_can_see(guild, guild.me, image))
        ]
        if not images:
            try:
                await interaction.channel.send(
                    f"{_safe_text(author.display_name, 80)} 님이 올린 이미지를 찾지 못했어요.",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                await interaction.delete_original_response()
            except (discord.HTTPException, OSError) as exc:
                print(f"Image gallery empty result delivery failed ({type(exc).__name__}).", flush=True)
            return

        view = ImageGalleryView(bot, store, guild, author, images, skipped_sources=skipped)
        await view.refresh_page_images()
        if not view.images:
            try:
                await interaction.channel.send(
                    f"{_safe_text(author.display_name, 80)} 님이 올린 이미지를 찾지 못했어요.",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                await interaction.delete_original_response()
            except (discord.HTTPException, OSError) as exc:
                print(f"Image gallery empty result delivery failed ({type(exc).__name__}).", flush=True)
            return
        view._build_components()
        try:
            await interaction.channel.send(
                view=view,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            await interaction.delete_original_response()
        except (discord.HTTPException, OSError) as exc:
            print(f"Image gallery result delivery failed ({type(exc).__name__}).", flush=True)
            await interaction.edit_original_response(content="이미지 결과를 올리지 못했어요. 잠시 후 다시 시도해 주세요.")
