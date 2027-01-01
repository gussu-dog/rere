"""Create a forum session and its Discord event from a recruitment post."""
from __future__ import annotations

import asyncio
from calendar import monthrange
from contextlib import closing, ExitStack
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import re
import sqlite3
import tempfile

import discord
from discord import app_commands

from scheduled_messages import KST, parse_time

GUILD = 673078674450415616
RECRUITING = 1354837119452975124
SESSIONS = 1422043999975505940
NONE = discord.AllowedMentions.none()
log = logging.getLogger(__name__)


WEEKDAYS = "월화수목금토일"
DATE_PART = re.compile(
    r"(?<!\d)(?:(?:(\d{4})\s*년\s*)?(?:(\d{1,2})\s*월\s*)?(\d{1,2})\s*일"
    r"|(?:(\d{4})[./-])?(\d{1,2})[./-](\d{1,2})(?!\d))")
TIME_HELP = "날짜와 시간을 확인해 주세요! 예) 일요일 오후 9시, 23일 오후 9시 일요일, 1/10 21:00"


def calendar_start(match, clock, now):
    year, month, day = match.groups()[:3] if match[3] else match.groups()[3:]
    if year and not month:
        raise ValueError
    if month:
        start = clock.replace(year=int(year or now.year), month=int(month), day=int(day))
        if not year and start <= now:
            start = start.replace(year=now.year + 1)
        return start
    # A bare day number means the next occurrence, even across a short month.
    for offset in range(3):
        y, m = divmod(now.year * 12 + now.month - 1 + offset, 12)
        if 1 <= int(day) <= monthrange(y, m + 1)[1]:
            start = clock.replace(year=y, month=m + 1, day=int(day))
            if start > now:
                return start
    raise ValueError


def parse_start(text: str, now: datetime) -> datetime:
    now = now.astimezone(KST)
    text = text.strip()
    if text.endswith(("후", "뒤")):
        return datetime.fromtimestamp(parse_time(text, now), KST)

    def take(pattern):
        nonlocal text
        match = re.search(pattern, text)
        if match:
            text = (text[:match.start()] + " " + text[match.end():]).strip()
        return match

    weekday = take(r"\(\s*([월화수목금토일])(?:요일)?\s*\)|([월화수목금토일])요일")
    week = take(r"(이번|다음)\s*주")
    relative = take(r"오늘|내일|모레")
    date_part = take(DATE_PART)
    if (week and not weekday) or (relative and date_part):
        raise ValueError(TIME_HELP)
    text = re.sub(r"시\s*반$", "시30분", text)
    text = re.sub(r"밤\s*12(?=\s*(?:시|:))", "오전 12", text).replace("밤", "오후")
    if not re.fullmatch(r"(?:오전|오후)?\s*\d{1,2}\s*(?::\s*\d{1,2}|시(?:\s*\d{1,2}\s*분?)?)", text):
        raise ValueError(TIME_HELP)
    clock = datetime.combine(now.date(), datetime.fromtimestamp(parse_time(text, now), KST).timetz())
    if weekday:
        index = WEEKDAYS.index(weekday[1] or weekday[2])
        expected = clock + timedelta(days=index - now.weekday())
        if week and week[1] == "다음":
            expected += timedelta(days=7)
        elif not week and expected <= now:
            expected += timedelta(days=7)
    if date_part:
        try:
            start = calendar_start(date_part, clock, now)
        except (ValueError, OverflowError):
            raise ValueError(TIME_HELP) from None
    elif relative:
        start = clock + timedelta(days={"오늘": 0, "내일": 1, "모레": 2}[relative[0]])
    elif weekday:
        start = expected
    else:
        start = clock if clock > now else clock + timedelta(days=1)
    if weekday and start.weekday() != index:
        raise ValueError(f"{start:%Y년 %m월 %d일}은 {WEEKDAYS[start.weekday()]}요일이에요! 입력한 날짜와 요일을 확인해 주세요.")
    if week and start != expected:
        raise ValueError(f"{week[1]} 주 {WEEKDAYS[index]}요일은 {expected:%Y년 %m월 %d일}이에요! 날짜를 확인해 주세요.")
    if start <= now:
        raise ValueError("이미 지난 시간이에요! 앞으로의 일시를 적어 주세요.")
    return start


def times(start, hours):
    end = start + timedelta(hours=hours)
    finish = end.strftime("%H:%M" if end.date() == start.date() else "%m/%d %H:%M")
    return f"{start:%Y.%m.%d}({WEEKDAYS[start.weekday()]}) {start:%H:%M} ~ {finish} (한국 시간)"


@dataclass
class Signup:
    people: list[int]
    emojis: list[str]
    images: list

    def identity(self):
        return self.people, self.emojis, [a.id for a in self.images]

    @property
    def mentions(self):
        return " ".join(f"<@{uid}>" for uid in self.people) or "아직 신청한 사람이 없어요."


async def read_signup(source):
    post = await source.fetch_message(source.id)
    users = set()
    emojis = []
    for reaction in post.reactions:
        emojis.append(str(reaction.emoji))
        for kind in (discord.ReactionType.normal, discord.ReactionType.burst):
            if kind == discord.ReactionType.burst and not reaction.burst_count:
                continue
            async for person in reaction.users(limit=None, type=kind):
                if not person.bot:
                    users.add(person.id)
    images = [a for a in post.attachments if (a.content_type or "").startswith("image/")
              or (not a.content_type and a.filename.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")))]
    return Signup(sorted(users), emojis, images)


def defaults(source, forum):
    if any(tag.name.casefold() == "coc" for tag in source.applied_tags):
        return [t.id for t in forum.available_tags if t.name.casefold() == "coc"][:1]
    return []


@dataclass
class Plan:
    name: str
    timestamp: int
    hours: int
    tags: list[int]
    room: int = 0
    event: int = 0
    notified: bool = False
    done: bool = False
    emojis: list[str] | None = None

    @property
    def start(self):
        return datetime.fromtimestamp(self.timestamp, KST)

    @property
    def link(self):
        return f"https://discord.com/channels/{GUILD}/{self.room}"

    @property
    def event_link(self):
        return f"https://discord.com/events/{GUILD}/{self.event}"

    def links(self):
        links = f"[세션방 바로가기]({self.link})" if self.room else ""
        if self.event:
            links += f" · [이벤트 바로가기]({self.event_link})"
        return links


class Store:
    """One durable record per recruitment post, including unfinished work."""
    def __init__(self, path: Path):
        self.path = path
        self.busy = set()

    def query(self, sql, *args):
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS sessions (source INTEGER PRIMARY KEY, plan TEXT NOT NULL)")
            return db.execute(sql, args).fetchone()

    def get(self, source):
        row = self.query("SELECT plan FROM sessions WHERE source=?", source)
        return Plan(**json.loads(row[0])) if row else None

    def save(self, source, plan):
        self.query("INSERT OR REPLACE INTO sessions VALUES (?, ?)", source, json.dumps(asdict(plan)))

    def reserve(self, source, plan):
        return self.query("INSERT OR IGNORE INTO sessions VALUES (?, ?) RETURNING source",
                          source, json.dumps(asdict(plan))) is not None

    def release(self, source):
        self.query("DELETE FROM sessions WHERE source=?", source)


async def open_room(forum, source, plan, signup, tags):
    text = (f"세션방이 준비됐어요! 다들 모여 주세요!\n\n**세션 일시**\n{times(plan.start, plan.hours)}"
            f"\n\n**참가자**\n{signup.mentions}\n\n[구인게시글](<{source.jump_url}>)")
    if len(text) > 1900:
        raise ValueError("한 게시글에 담을 수 있는 참가자 수를 넘었어요.")
    # Keep the original images on disk during upload rather than buffering the whole set.
    with ExitStack() as stack:
        files = []
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory())) if signup.images else None
        for image in signup.images:
            if image.size > source.guild.filesize_limit:
                raise ValueError("구인글에 서버의 첨부 용량 제한을 넘는 이미지가 있어요.")
            path = tmp / str(image.id)
            await image.save(path)
            file = discord.File(path, filename=image.filename, spoiler=image.is_spoiler(),
                                description=image.description)
            stack.callback(file.close)
            files.append(file)
        allowed = discord.AllowedMentions(users=[discord.Object(id=uid) for uid in signup.people],
                                          roles=False, everyone=False, replied_user=False)
        return await forum.create_thread(name=plan.name, content=text, applied_tags=tags,
                                         files=files or discord.utils.MISSING, allowed_mentions=allowed)


async def publish(source, forum, plan, signup, tags, store):
    guild = source.guild
    if not plan.room:
        plan.emojis = signup.emojis
        if not store.reserve(source.id, plan):
            raise ValueError("이미 생성 중인 요청이 있어요. 잠시 후 다시 확인해 주세요!")
        try:
            room, starter = await open_room(forum, source, plan, signup, tags)
        except (ValueError, discord.Forbidden, discord.NotFound):
            store.release(source.id)
            raise
        except discord.HTTPException as exc:
            if exc.status < 500:
                store.release(source.id)
            raise
        plan.room = room.id
        store.save(source.id, plan)
    else:
        room = await guild.fetch_channel(plan.room)
        if room.parent_id != SESSIONS:
            raise ValueError("기존 세션방의 위치를 확인해 주세요.")
        starter = await room.fetch_message(room.id)
    if not plan.event:
        # Recover an event whose API response was lost before its ID could be saved.
        existing = await guild.fetch_scheduled_events(with_counts=False)
        event = next((e for e in existing if e.location == plan.link and e.creator_id == guild.me.id), None)
        if event is None:
            event = await guild.create_scheduled_event(
                name=plan.name, start_time=plan.start, end_time=plan.start + timedelta(hours=plan.hours),
                entity_type=discord.EntityType.external, privacy_level=discord.PrivacyLevel.guild_only,
                location=plan.link, description=f"세션방 {plan.link}\n구인게시글 {source.jump_url}")
        plan.event = event.id
        store.save(source.id, plan)
    if plan.event_link not in starter.content:
        await starter.edit(content=starter.content + f" · [이벤트 바로가기](<{plan.event_link}>)",
                           allowed_mentions=NONE)
    skipped = []
    for emoji in plan.emojis if plan.emojis is not None else signup.emojis:
        try:
            await starter.add_reaction(discord.PartialEmoji.from_str(emoji))
        except discord.HTTPException:
            skipped.append(emoji)
    if not plan.notified:
        await source.send(f"세션방이 열렸어요! {plan.links()}", allowed_mentions=NONE, nonce=source.id,
                          suppress_embeds=True)
        plan.notified = True
        store.save(source.id, plan)
    fresh = await guild.fetch_channel(source.id)
    remove = [t for t in fresh.applied_tags if t.name == "구인중"]
    if remove:
        await fresh.remove_tags(*remove)
    plan.done = True
    store.save(source.id, plan)
    return skipped


async def pending_plan(source, forum, store):
    plan = store.get(source.id)
    if not plan or plan.room:
        return plan
    # Creation may have succeeded even though Discord never returned a response.
    for room in await source.guild.active_threads():
        if room.parent_id != forum.id or room.owner_id != source.guild.me.id or room.name != plan.name:
            continue
        starter = await room.fetch_message(room.id)
        if source.jump_url in starter.content:
            plan.room = room.id
            store.save(source.id, plan)
            return plan
    store.release(source.id)
    return None


def preview(plan, signup, tags):
    title = discord.utils.escape_markdown(plan.name)
    lines = [
        "세션방을 만들 준비가 됐어요! 내용을 확인해 주세요!",
        f"**{title}**", times(plan.start, plan.hours),
        f"태그  ·  {', '.join(t.name for t in tags) or '하나 이상 골라 주세요.'}",
        f"이미지 {len(signup.images)}장  ·  반응 {len(signup.emojis)}개",
        f"참가자 {len(signup.people)}명  ·  {signup.mentions}",
    ]
    if plan.room:
        lines[0] = "기존 세션방에서 남은 작업을 이어갈게요! 참가자를 다시 언급하지 않아요."
        lines.append(plan.links())
    else:
        lines.append("생성하면 번갯불에 참가자를 언급하고 이벤트를 등록해요. 구인중 태그도 내려요!")
    text = "\n".join(lines)
    if len(text) > 2000:
        raise ValueError("참가자가 너무 많아 미리보기 한 화면에 표시할 수 없어요.")
    return text


class Preview(discord.ui.View):
    def __init__(self, owner, source, forum, plan, signup, store):
        super().__init__(timeout=600)
        self.owner = owner
        self.source = source
        self.forum = forum
        self.plan = plan
        self.signup = signup
        self.store = store
        self.working = False
        self.choose.options = [
            discord.SelectOption(label=t.name, value=str(t.id), default=t.id in plan.tags)
            for t in forum.available_tags
        ]
        self.choose.max_values = min(5, len(self.choose.options))
        self.choose.disabled = bool(plan.room)
        if plan.room:
            self.confirm.label = "이어서 완료"
        self.confirm.disabled = not (plan.tags or plan.room)

    def selected(self):
        return [t for t in self.forum.available_tags if t.id in self.plan.tags]

    def render(self):
        return preview(self.plan, self.signup, self.selected())

    async def interaction_check(self, interaction):
        if (interaction.user.id != self.owner or self.working or self.is_finished()
                or self.source.id in self.store.busy):
            await interaction.response.send_message("이미 처리 중이거나 사용할 수 없는 창이에요.", ephemeral=True)
            return False
        return True

    @discord.ui.select(placeholder="번갯불 태그 선택 (최대 5개)", min_values=1, row=0)
    async def choose(self, interaction, select):
        self.plan.tags = [int(value) for value in select.values]
        for option in select.options:
            option.default = int(option.value) in self.plan.tags
        self.confirm.disabled = not self.plan.tags
        await interaction.response.edit_message(content=self.render(), view=self, allowed_mentions=NONE)

    @discord.ui.button(label="취소", style=discord.ButtonStyle.secondary, row=1)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="취소했어요!", view=None)

    @discord.ui.button(label="세션방 생성", style=discord.ButtonStyle.primary, row=1)
    async def confirm(self, interaction, button):
        key = self.source.id
        if self.working or key in self.store.busy or self.is_finished():
            await interaction.response.send_message("이미 처리 중이거나 완료된 요청이에요.", ephemeral=True)
            return
        self.store.busy.add(key)
        self.working = True
        try:
            await interaction.response.defer()
            await interaction.edit_original_response(content="레레가 세션방을 준비하고 있어요!", view=None)
            try:
                result = await self.create()
            except ValueError as exc:
                result = str(exc)
            except Exception as exc:
                log.warning("Session creation failed for %s (%s)", key, type(exc).__name__)
                result = "세션 생성 중 오류가 났어요. /세션생성 명령어로 다시 확인해 주세요!\n" + self.plan.links()
            if result is None:
                await interaction.edit_original_response(
                    content="구인글이 바뀌었어요. 다시 확인해 주세요!\n" + self.render(),
                    view=self, allowed_mentions=NONE)
            else:
                self.stop()
                await interaction.edit_original_response(content=result, view=None, allowed_mentions=NONE)
        finally:
            self.store.busy.discard(key)
            self.working = False

    async def create(self):
        source, plan = self.source, self.plan
        previous = self.store.get(source.id)
        if previous and (previous.done or previous.room != plan.room or not previous.room):
            return "이미 만들어진 세션방이 있어요!\n" + previous.links()
        if previous:
            self.plan = plan = previous
        if not plan.event and plan.start <= datetime.now(KST):
            return "시작 시간이 지났어요. 일시를 다시 확인해 주세요!"
        if not plan.room:
            fresh = await read_signup(source)
            if fresh.identity() != self.signup.identity():
                self.signup = fresh
                return None
            self.signup = fresh
            if not 1 <= len(self.selected()) <= 5 or len(self.selected()) != len(plan.tags):
                return "태그 목록이 바뀌었어요. /세션생성 명령어로 다시 골라 주세요!"
        skipped = await publish(source, self.forum, plan, self.signup, self.selected(), self.store)
        result = "세션방을 만들고 이벤트도 등록했어요!\n" + plan.links()
        if skipped:
            result += "\n사용할 수 없었던 반응  ·  " + " ".join(skipped)
        return result


def install(bot, data_dir):
    store = Store(data_dir / "session-rooms.sqlite3")

    @bot.tree.command(name="세션생성", description="구인글로 번갯불 세션방과 디스코드 이벤트를 만들어 드릴게요!")
    @app_commands.guild_only()
    @app_commands.rename(name="이름", when="일시", hours="진행시간")
    @app_commands.describe(name="세션 이름", when="한국 시간 · 일요일 오후 9시, 23일 오후 9시 일요일, 1/10 21:00",
                           hours="진행 시간 (시간 단위, 기본 3시간)")
    async def create_session(interaction: discord.Interaction, name: app_commands.Range[str, 1, 100],
                             when: str, hours: app_commands.Range[int, 1, 24] = 3):
        source = interaction.channel
        if (interaction.guild_id != GUILD or not isinstance(source, discord.Thread)
                or source.parent_id != RECRUITING):
            await interaction.response.send_message("구인게시판의 구인글 안에서 사용해 주세요!", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            forum = interaction.guild.get_channel(SESSIONS)
            if not isinstance(forum, discord.ForumChannel) or not forum.available_tags:
                raise ValueError("번갯불 게시판이나 태그를 찾지 못했어요.")
            if source.id in store.busy:
                raise ValueError("이미 세션방을 만드는 중이에요. 잠시 후 확인해 주세요!")
            store.busy.add(source.id)
            try:
                plan = await pending_plan(source, forum, store)
            finally:
                store.busy.discard(source.id)
            if plan and plan.done:
                await interaction.edit_original_response(content="이미 세션방이 있어요!\n" + plan.links())
                return
            if not plan:
                name = name.strip()
                if not name or "\n" in name:
                    raise ValueError("세션 이름을 한 줄로 적어 주세요!")
                start = parse_start(when, datetime.now(KST))
                plan = Plan(name, int(start.timestamp()), hours, defaults(source, forum))
            signup = await read_signup(source)
            panel = Preview(interaction.user.id, source, forum, plan, signup, store)
            await interaction.edit_original_response(content=panel.render(), view=panel, allowed_mentions=NONE)
        except ValueError as exc:
            await interaction.edit_original_response(content=str(exc))
        except Exception as exc:
            log.warning("Session preview failed for %s (%s)", source.id, type(exc).__name__)
            await interaction.edit_original_response(content="구인글을 불러오지 못했어요. 잠시 후 다시 시도해 주세요!")
