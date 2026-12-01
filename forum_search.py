from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass

import discord
from discord import app_commands


@dataclass
class ForumHit:
    thread: discord.Thread
    creator_name: str
    evidence: list[str]
    tags: list[str]
    message_count: int


@dataclass
class SearchMessage:
    message_id: int
    author_id: int
    author_name: str
    content: str
    jump_url: str


@dataclass
class ForumPost:
    thread: discord.Thread
    creator_id: int | None
    creator_name: str
    messages: list[SearchMessage]
    tags: list[str]


CACHE_SECONDS = 60
forum_cache: dict[int, tuple[float, list[ForumPost], int, int]] = {}
forum_locks: dict[int, asyncio.Lock] = {}


def clean_text(value: str, limit: int = 240) -> str:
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
            value = value[max(0, position - 45):max(0, position - 45) + limit]
            if position > 45:
                value = "…" + value
            if position + len(query) < len(value):
                value += "…"
    return clean_text(value or "(본문 내용 없음)", limit)


def message_text(message: discord.Message) -> str:
    parts = [message.content]
    for embed in message.embeds:
        parts.extend((embed.title or "", embed.description or ""))
        parts.extend(field.name + " " + field.value for field in embed.fields)
    return "\n".join(parts)


async def list_forum_threads(forum: discord.ForumChannel) -> list[discord.Thread]:
    threads = {thread.id: thread for thread in forum.threads}
    for thread in await forum.guild.active_threads():
        if thread.parent_id == forum.id:
            threads[thread.id] = thread
    async for thread in forum.archived_threads(limit=None):
        threads[thread.id] = thread
    return list(threads.values())


async def search_forum(
    forum: discord.ForumChannel,
    query: str | None,
    author: discord.Member | None,
    progress=None,
) -> tuple[list[ForumHit], int, int]:
    query_folded = query.casefold() if query else None
    posts, scanned, skipped = await load_forum_index(forum, progress)
    hits: list[ForumHit] = []
    for post in posts:
        thread = post.thread
        creator_id = post.creator_id
        title_matches = bool(query_folded and query_folded in thread.name.casefold())
        matching_messages = [
            message for message in post.messages
            if query_folded and query_folded in message.content.casefold()
        ]
        text_matches = title_matches or bool(matching_messages)
        author_messages = [message for message in post.messages if author and message.author_id == author.id]
        author_matches = bool(author and (creator_id == author.id or author_messages))

        if query_folded and not text_matches:
            continue
        if author and not author_matches:
            continue

        evidence: list[str] = []
        if title_matches:
            evidence.append("게시글 제목에서 검색어가 일치해요.")
        for message in matching_messages[:2]:
            kind = "본문" if message.message_id == thread.id else "댓글"
            snippet = excerpt(message.content, query, 150)
            evidence.append(f"[{kind} 위치로 이동]({message.jump_url}) · {clean_text(message.author_name, 60)}: {snippet}")
        if author:
            if creator_id == author.id:
                evidence.append(f"게시글 작성자 · {author.display_name}")
            for message in author_messages[:2]:
                if creator_id == author.id and message.message_id == thread.id:
                    continue
                evidence.append(
                    f"[댓글 위치로 이동]({message.jump_url}) · 댓글 작성자 {clean_text(author.display_name, 60)}: "
                    f"{excerpt(message.content, None, 120)}"
                )

        hits.append(ForumHit(
            thread=thread,
            creator_name=post.creator_name,
            evidence=evidence[:4],
            tags=post.tags,
            message_count=len(post.messages),
        ))

    hits.sort(key=lambda hit: hit.thread.created_at.timestamp() if hit.thread.created_at else 0, reverse=True)
    return hits, scanned, skipped


async def load_forum_index(forum: discord.ForumChannel, progress=None) -> tuple[list[ForumPost], int, int]:
    cached = forum_cache.get(forum.id)
    now = time.monotonic()
    if cached and now - cached[0] < CACHE_SECONDS:
        return cached[1], cached[2], cached[3]

    lock = forum_locks.setdefault(forum.id, asyncio.Lock())
    async with lock:
        cached = forum_cache.get(forum.id)
        now = time.monotonic()
        if cached and now - cached[0] < CACHE_SECONDS:
            return cached[1], cached[2], cached[3]

        if progress:
            await progress("레레가 게시글 목록을 확인 중이에요. 잠시만 기다려 주세요!")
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

        if progress:
            await progress(f"레레가 글을 찾는 중이에요! (예상 소요시간: {eta_text(estimated_seconds)})\n게시글 0/{len(threads)}개 확인 중")

        tag_names = {tag.id: tag.name for tag in forum.available_tags}
        posts: list[ForumPost] = []
        skipped = 0
        scan_started = time.monotonic()
        last_progress = scan_started
        for position, thread in enumerate(threads, 1):
            try:
                messages = [message async for message in thread.history(limit=None, oldest_first=True)]
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                skipped += 1
                continue

            starter = next((message for message in messages if message.id == thread.id), None)
            if starter is None:
                try:
                    starter = await thread.fetch_message(thread.id)
                    messages.insert(0, starter)
                except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                    # Some older forum topics no longer have an accessible starter message.
                    pass

            creator_id = thread.owner_id or (starter.author.id if starter else None)
            creator = forum.guild.get_member(creator_id) if creator_id else None
            creator_name = starter.author.display_name if starter else creator.display_name if creator else "작성자 정보 없음"
            posts.append(ForumPost(
                thread=thread,
                creator_id=creator_id,
                creator_name=creator_name,
                messages=[SearchMessage(
                    message_id=message.id,
                    author_id=message.author.id,
                    author_name=message.author.display_name,
                    content=message_text(message),
                    jump_url=message.jump_url,
                ) for message in messages],
                tags=[tag_names[tag_id] for tag_id in thread.applied_tags if tag_id in tag_names],
            ))

            now = time.monotonic()
            if progress and (position == len(threads) or position % 10 == 0 or now - last_progress >= 8):
                elapsed = now - scan_started
                remaining = elapsed / position * (len(threads) - position) if position else estimated_seconds
                await progress(
                    f"레레가 글을 찾는 중이에요! (예상 소요시간: {eta_text(remaining)})\n"
                    f"게시글 {position}/{len(threads)}개 확인 중"
                )
                last_progress = now

        forum_cache[forum.id] = (time.monotonic(), posts, len(posts), skipped)
        return posts, len(posts), skipped


class SearchResultsView(discord.ui.View):
    PAGE_SIZE = 5

    def __init__(self, hits: list[ForumHit], forum: discord.ForumChannel, query: str | None,
                 author: discord.Member | None, scanned: int, skipped: int):
        super().__init__(timeout=300)
        self.hits = hits
        self.forum = forum
        self.query = query
        self.author = author
        self.scanned = scanned
        self.skipped = skipped
        self.page = 0

        previous = discord.ui.Button(label="이전", style=discord.ButtonStyle.secondary)
        previous.callback = self.previous_page
        self.add_item(previous)
        following = discord.ui.Button(label="다음", style=discord.ButtonStyle.secondary)
        following.callback = self.next_page
        self.add_item(following)
        self.update_buttons()

    @property
    def page_count(self) -> int:
        return max(1, (len(self.hits) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)

    def update_buttons(self) -> None:
        self.children[0].disabled = self.page == 0
        self.children[1].disabled = self.page >= self.page_count - 1

    def render(self) -> tuple[str, list[discord.Embed]]:
        criteria = []
        if self.query:
            criteria.append(f"검색어: {clean_text(self.query, 80)}")
        if self.author:
            criteria.append(f"작성자: {clean_text(self.author.display_name, 80)}")
        summary = f"#{self.forum.name} · {' · '.join(criteria)} · 게시글 {len(self.hits)}개"
        if self.skipped:
            summary += f" · 읽지 못한 게시글 {self.skipped}개 제외"

        start = self.page * self.PAGE_SIZE
        page_hits = self.hits[start:start + self.PAGE_SIZE]
        embeds: list[discord.Embed] = []
        for hit in page_hits:
            details = [f"게시글 작성자 · {clean_text(hit.creator_name, 80)}"]
            details.extend(hit.evidence)
            embed = discord.Embed(
                title=clean_text(hit.thread.name, 180),
                url=hit.thread.jump_url,
                description="\n".join(details)[:650],
                color=discord.Color.blurple(),
            )
            state = "보관됨" if hit.thread.archived else "진행 중"
            created = hit.thread.created_at
            if created:
                footer = [f"작성일 <t:{int(created.timestamp())}:d>", state,
                          f"댓글 포함 메시지 {max(0, hit.message_count - 1)}개"]
            else:
                footer = [state, f"댓글 포함 메시지 {max(0, hit.message_count - 1)}개"]
            if hit.tags:
                footer.append("태그 · " + ", ".join(hit.tags))
            embed.set_footer(text=" · ".join(footer)[:200])
            embeds.append(embed)

        content = f"{summary} · 전체 게시글 {self.scanned}개 확인 · {self.page + 1}/{self.page_count}페이지"
        return content, embeds

    async def change_page(self, interaction: discord.Interaction, delta: int) -> None:
        self.page = max(0, min(self.page_count - 1, self.page + delta))
        self.update_buttons()
        content, embeds = self.render()
        await interaction.response.edit_message(content=content, embeds=embeds, view=self)

    async def previous_page(self, interaction: discord.Interaction) -> None:
        await self.change_page(interaction, -1)

    async def next_page(self, interaction: discord.Interaction) -> None:
        await self.change_page(interaction, 1)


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


def install(bot: discord.Client) -> None:
    @bot.tree.command(name="검색", description="포럼 게시글과 댓글을 검색해요!")
    @app_commands.guild_only()
    @app_commands.rename(forum="게시판", query="검색어", author="작성자")
    @app_commands.describe(
        forum="검색할 포럼 게시판",
        query="게시글 제목·본문·댓글에서 찾을 단어 또는 문구",
        author="게시글이나 댓글 작성자로 찾을 사람",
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
            hits, scanned, skipped = await search_forum(forum, query, author, update_progress)
        except discord.Forbidden:
            await interaction.edit_original_response(content="게시판을 읽지 못했어요. 채널 권한을 확인해 주세요.")
            return
        except discord.HTTPException as exc:
            print(f"Forum search failed ({type(exc).__name__}).", flush=True)
            await interaction.edit_original_response(content="검색 중 문제가 생겼어요. 잠시 후 다시 시도해 주세요.")
            return

        if not hits:
            content = "조건에 맞는 게시글이 없어요."
            if skipped:
                content += f"\n읽지 못한 게시글 {skipped}개가 있어요. 레레의 메시지 기록 권한을 확인해 주세요."
            await post_result_and_remove_progress(interaction, content)
            return

        view = SearchResultsView(hits, forum, query, author, scanned, skipped)
        content, embeds = view.render()
        await post_result_and_remove_progress(interaction, content, embeds=embeds, view=view)
