"""Private scheduling panel and durable delivery queue for /예약메시지."""
from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import tasks

KST = timezone(timedelta(hours=9))
PAGE = 5
HOOK = "rere-scheduled-message"
log = logging.getLogger(__name__)


def parse_time(text: str, now: datetime) -> int:
    now = now.astimezone(KST)
    text = re.sub(r"^(\d{4}[-./]\d{1,2}[-./]\d{1,2})\s+", r"\1일", text.strip())
    text = re.sub(r"\s+", "", text)
    relative = re.fullmatch(r"(?:(\d+)시간)?(?:(\d+)분)?(?:후|뒤)", text)
    try:
        if relative and any(relative.groups()):
            when = now + timedelta(hours=int(relative[1] or 0), minutes=int(relative[2] or 0))
        else:
            match = re.fullmatch(
                r"(?:(오늘|내일|모레)|(\d{4})[-./](\d{1,2})[-./](\d{1,2})일)?"
                r"(오전|오후)?(\d{1,2})(?::(\d{1,2})|시(?:(\d{1,2})분?)?)", text)
            if not match:
                raise ValueError
            day, y, m, d, period, hour, minute, korean_minute = match.groups()
            date = datetime(int(y), int(m), int(d), tzinfo=KST) if y else now + timedelta(
                days={"내일": 1, "모레": 2}.get(day, 0))
            hour = int(hour)
            if period:
                if not 1 <= hour <= 12:
                    raise ValueError
                hour = hour % 12 + (12 if period == "오후" else 0)
            when = date.replace(hour=hour, minute=int(minute or korean_minute or 0), second=0, microsecond=0)
            if not day and not y and when <= now:
                when += timedelta(days=1)
    except (ValueError, OverflowError):
        raise ValueError("시간을 확인해 주세요! 예를 들어 ‘10분 후’, ‘내일 오후 3시’, ‘2027-01-01 09:00’처럼 적어 주세요.") from None
    if when <= now:
        raise ValueError("지금보다 나중 시간을 적어 주세요!")
    return int(when.timestamp())


def stamp(ts):
    return datetime.fromtimestamp(ts, KST).strftime("%Y-%m-%d %H:%M")


class Queue:
    def __init__(self, path: Path):
        self.path = path

    def run(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            return db.execute(sql, args).fetchall()

    def setup(self):
        self.run("""CREATE TABLE IF NOT EXISTS scheduled (
            id INTEGER PRIMARY KEY AUTOINCREMENT, guild INTEGER, owner INTEGER,
            channel INTEGER, due INTEGER, body TEXT, state TEXT DEFAULT 'waiting',
            revision INTEGER DEFAULT 0)""")
        self.run("CREATE INDEX IF NOT EXISTS scheduled_due ON scheduled(state,due)")

    def recover(self):
        # Discord may already have accepted a request interrupted by a restart.
        self.run("UPDATE scheduled SET state='unknown' WHERE state='sending'")

    def page(self, guild, owner, offset):
        return self.run("""SELECT * FROM scheduled WHERE guild=? AND owner=? AND state!='sending'
                         ORDER BY due,id LIMIT ? OFFSET ?""", (guild, owner, PAGE + 1, offset))

    def change(self, guild, owner, channel, due, body, row=None):
        if row is None:
            return self.run("INSERT INTO scheduled(guild,owner,channel,due,body) VALUES(?,?,?,?,?) RETURNING id",
                            (guild, owner, channel, due, body))
        return self.run("""UPDATE scheduled SET due=?,body=?,state='waiting',revision=revision+1
                         WHERE guild=? AND owner=? AND id=? AND revision=? AND state!='sending' RETURNING id""",
                        (due, body, guild, owner, row["id"], row["revision"]))

    def cancel(self, guild, owner, row):
        return self.run("""DELETE FROM scheduled WHERE guild=? AND owner=? AND id=?
                         AND revision=? AND state!='sending' RETURNING id""",
                        (guild, owner, row["id"], row["revision"]))

    def claim(self, now):
        return self.run("""UPDATE scheduled SET state='sending', revision=revision+1 WHERE id=(
            SELECT id FROM scheduled WHERE state='waiting' AND due<=? ORDER BY due,id LIMIT 1)
            AND state='waiting' RETURNING *""", (now,))

    def finish(self, ident, state):
        if state == "sent":
            self.run("DELETE FROM scheduled WHERE id=? AND state='sending'", (ident,))
        else:
            self.run("UPDATE scheduled SET state=? WHERE id=? AND state='sending'", (state, ident))


async def destination(client, guild_id, channel_id, owner_id):
    guild = client.get_guild(guild_id)
    if guild is None:
        raise ValueError("서버를 확인할 수 없어요.")
    channel = guild.get_channel_or_thread(channel_id) or await guild.fetch_channel(channel_id)
    thread = isinstance(channel, discord.Thread)
    if not isinstance(channel, (discord.TextChannel, discord.Thread, discord.VoiceChannel, discord.StageChannel)):
        raise ValueError("메시지를 보낼 채널이나 게시글에서 열어 주세요!")
    if thread and (channel.archived or channel.locked or channel.parent is None):
        raise ValueError("열려 있는 스레드에만 예약할 수 있어요.")
    owner = await guild.fetch_member(owner_id)
    for member in (owner, guild.me):
        perms = channel.permissions_for(member)
        if (not perms.view_channel or not (perms.send_messages_in_threads if thread else perms.send_messages)
                or member.is_timed_out()):
            raise ValueError("예약자와 레레 모두 이 채널에 글을 쓸 수 있어야 해요!")
        if thread and channel.is_private() and not perms.manage_threads:
            await channel.fetch_member(member.id)
    return channel, owner


async def deliver(client, row):
    channel, owner = await destination(client, row["guild"], row["channel"], row["owner"])
    thread = isinstance(channel, discord.Thread)
    parent = channel.parent if thread else channel
    name = owner.display_name
    allowed = discord.AllowedMentions.none()
    if parent.permissions_for(channel.guild.me).manage_webhooks:
        try:
            hooks = await parent.webhooks()
            hook = next((h for h in hooks if h.name == HOOK and h.user and h.user.id == client.user.id and h.token), None)
            if hook is None:
                hook = await parent.create_webhook(name=HOOK, reason="예약 메시지 전송")
            options = {"thread": channel} if thread else {}
            await hook.send("-# 예약 메시지\n" + row["body"], username=name[:80],
                            avatar_url=str(owner.display_avatar.url), allowed_mentions=allowed,
                            wait=True, **options)
            return
        except discord.HTTPException as exc:
            if exc.status not in (400, 403, 404):
                raise
    await channel.send(f"-# 예약 메시지 · {discord.utils.escape_markdown(name)}\n{row['body']}",
                       allowed_mentions=allowed)


async def process_due(client, queue):
    for _ in range(10):
        claimed = await asyncio.to_thread(queue.claim, int(time.time()))
        if not claimed:
            return
        row = claimed[0]
        try:
            await deliver(client, row)
            state = "sent"
        except (ValueError, discord.Forbidden, discord.NotFound):
            state = "failed"
        except Exception as exc:
            log.warning("Scheduled delivery %s interrupted (%s)", row["id"], type(exc).__name__)
            state = "unknown"
        await asyncio.to_thread(queue.finish, row["id"], state)


STALE = "이미 전송됐거나 변경된 예약이에요. 목록을 다시 확인해 주세요!"


def preview(body):
    return " ".join(body.split())[:65]


class Editor(discord.ui.Modal):
    def __init__(self, panel, row=None):
        super().__init__(title="예약 수정" if row else "새 예약 메시지")
        self.panel = panel
        self.row = row
        self.channel_id = row["channel"] if row else panel.channel_id
        self.when = discord.ui.TextInput(label="보낼 시간 (한국 시간)", max_length=45,
            placeholder="10분 후 / 내일 오후 3시 / 2027-01-01 09:00",
            default=stamp(row["due"]) if row else None)
        self.body = discord.ui.TextInput(label="보낼 내용", style=discord.TextStyle.paragraph,
            max_length=1800, default=row["body"] if row else None)
        self.add_item(self.when)
        self.add_item(self.body)

    async def on_submit(self, interaction):
        await interaction.response.defer()
        try:
            now = datetime.now(KST)
            due = (self.row["due"] if self.row and self.when.value == stamp(self.row["due"])
                   and self.row["due"] > now.timestamp() else parse_time(self.when.value, now))
            body = self.body.value.strip()
            if not body:
                raise ValueError("보낼 내용을 적어 주세요!")
            await destination(interaction.client, interaction.guild_id, self.channel_id, interaction.user.id)
            result = await asyncio.to_thread(self.panel.queue.change, interaction.guild_id, interaction.user.id,
                                             self.channel_id, due, body, self.row)
        except (ValueError, discord.HTTPException) as exc:
            notice = str(exc) if isinstance(exc, ValueError) else "채널과 전송 권한을 확인해 주세요!"
            await interaction.followup.send(notice, ephemeral=True)
            return
        notice = f"**{stamp(due)}**에 <#{self.channel_id}>로 보내드릴게요!" if result else STALE
        await self.panel.refresh(interaction, notice)


class Panel(discord.ui.View):
    def __init__(self, queue, channel_id, offset=0, selected=None):
        super().__init__(timeout=600)
        self.queue = queue
        self.channel_id = channel_id
        self.offset = offset
        self.selected = selected

    async def refresh(self, interaction, notice="", *, offset=None, selected=None):
        # Always query by the interacting user and guild, including stale views.
        start = self.offset if offset is None else offset
        rows = await asyncio.to_thread(self.queue.page, interaction.guild_id, interaction.user.id, start)
        if not rows and start:
            return await self.refresh(interaction, notice, offset=0)
        panel = Panel(self.queue, self.channel_id, start)
        panel.prev.disabled = start == 0
        panel.next_page.disabled = len(rows) <= PAGE
        lines = [notice or "예약할 메시지를 레레에게 맡겨 주세요!",
                 f"새 예약 채널 <#{self.channel_id}> · 한국 시간",
                 "날짜 없이 시간만 쓰면 다음에 그 시각이 될 때 보내요. 멘션 알림은 꺼져 있어요.",
                 "", f"**내 예약 · {start // PAGE + 1}페이지**"]
        if not rows:
            lines.append("아직 예약한 메시지가 없어요.")
            panel.remove_item(panel.pick)
        for index, row in enumerate(rows[:PAGE], start + 1):
            status = {"failed": "전송 실패", "unknown": "전송 확인 필요"}.get(row["state"], "")
            label = f"{index}. {stamp(row['due'])} {status}".strip()
            chosen = row["id"] == selected
            if chosen:
                panel.selected = row
            panel.pick.add_option(label=label, value=str(row["id"]), default=chosen,
                                  description=preview(row["body"]))
            lines.append(f"**{label}** <#{row['channel']}>")
            lines.append(discord.utils.escape_markdown(preview(row["body"])))
        panel.edit.disabled = panel.cancel.disabled = panel.selected is None
        if panel.selected is not None:
            lines.append(f"\n선택한 예약 · {stamp(panel.selected['due'])} · <#{panel.selected['channel']}>")
            if panel.selected["state"] == "unknown":
                lines.append("이미 전송됐을 수 있어요. 다시 예약하기 전에 채널을 확인해 주세요!")
            elif panel.selected["state"] == "failed":
                lines.append("채널과 권한을 확인한 뒤 수정해서 다시 예약할 수 있어요.")
        await interaction.edit_original_response(content="\n".join(lines), view=panel,
                                                  allowed_mentions=discord.AllowedMentions.none())
        self.stop()

    @discord.ui.select(placeholder="수정하거나 취소할 예약 선택", row=0)
    async def pick(self, interaction, select):
        await interaction.response.defer()
        await self.refresh(interaction, selected=int(select.values[0]))

    @discord.ui.button(label="새 예약", style=discord.ButtonStyle.primary, row=1)
    async def create(self, interaction, button):
        await interaction.response.send_modal(Editor(self))

    @discord.ui.button(label="수정", row=1)
    async def edit(self, interaction, button):
        await interaction.response.send_modal(Editor(self, self.selected))

    @discord.ui.button(label="예약 취소", style=discord.ButtonStyle.danger, row=1)
    async def cancel(self, interaction, button):
        await interaction.response.defer()
        result = await asyncio.to_thread(self.queue.cancel, interaction.guild_id, interaction.user.id, self.selected)
        await self.refresh(interaction, "예약을 취소했어요!" if result else STALE)

    @discord.ui.button(label="이전", row=2)
    async def prev(self, interaction, button):
        await interaction.response.defer()
        await self.refresh(interaction, offset=max(0, self.offset - PAGE))

    @discord.ui.button(label="새로고침", row=2)
    async def reload(self, interaction, button):
        await interaction.response.defer()
        await self.refresh(interaction)

    @discord.ui.button(label="다음", row=2)
    async def next_page(self, interaction, button):
        await interaction.response.defer()
        await self.refresh(interaction, offset=self.offset + PAGE)


def install(bot, data_dir):
    queue = Queue(data_dir / "scheduled-messages.sqlite3")
    queue.setup()

    @tasks.loop(seconds=5)
    async def worker():
        if bot.is_ready():
            try:
                await process_due(bot, queue)
            except sqlite3.Error as exc:
                log.error("Schedule queue unavailable (%s)", type(exc).__name__)

    async def start():
        if not worker.is_running():
            queue.recover()
            worker.start()

    bot.add_listener(start, "on_ready")

    @bot.tree.command(name="예약메시지", description="메시지를 예약하거나 내 예약을 확인하고 수정할 수 있어요!")
    @app_commands.guild_only()
    @app_commands.rename(channel="채널")
    @app_commands.describe(channel="새 예약을 보낼 곳이에요. 비워두면 현재 채널로 보내요!")
    async def schedule(interaction: discord.Interaction, channel: discord.TextChannel | discord.Thread | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        panel = Panel(queue, channel.id if channel else interaction.channel_id)
        await panel.refresh(interaction)
