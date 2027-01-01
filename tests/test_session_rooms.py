import tempfile
import unittest
from datetime import datetime, timedelta
from itertools import permutations
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord
from discord.ext import commands

import session_rooms as s


class SessionTimes(unittest.TestCase):
    def test_weekday_order(self):
        now = datetime(2027, 5, 19, 10, tzinfo=s.KST)
        expected = datetime(2027, 5, 23, 21, tzinfo=s.KST)
        for date in ("23일", "5/23", "2027년 5월 23일"):
            for parts in permutations((date, "오후 9시", "일요일")):
                with self.subTest(parts=parts):
                    self.assertEqual(s.parse_start(" ".join(parts), now), expected)
        for text in ("5월 23일(일) 21:00", "이번 주 일요일 밤 9시", "오후 9시 일요일"):
            self.assertEqual(s.parse_start(text, now), expected)
        self.assertIn("2027.05.23(일)", s.times(expected, 3))
        with self.assertRaisesRegex(ValueError, "일요일"):
            s.parse_start("23일 오후 9시 월요일", now)
        with self.assertRaisesRegex(ValueError, "다음 주"):
            s.parse_start("다음주 일요일 23일 21:00", now)
        for text in ("32일 21:00", "오후 9시 일요일 월요일", "이번주 21:00"):
            with self.assertRaises(ValueError):
                s.parse_start(text, now)

    def test_weekday_rollover(self):
        now = datetime(2027, 1, 31, 21, tzinfo=s.KST)
        self.assertEqual(s.parse_start("일요일 오후 9시 반", now), now + timedelta(minutes=30))
        for text in ("일요일 오후 9시", "일요일 21:00 다음 주", "다음주 일요일 21:00"):
            self.assertEqual(s.parse_start(text, now), now + timedelta(days=7))
        self.assertEqual(s.parse_start("월요일 내일 21:00", now), now + timedelta(days=1))
        self.assertEqual(s.parse_start("31일 21:00", now), now.replace(month=3))
        with self.assertRaisesRegex(ValueError, "지난"):
            s.parse_start("이번주 일요일 20:00", now)

    def test_formats(self):
        now = datetime(2026, 12, 30, 20, tzinfo=s.KST)
        for text in ("1월 10일 오후 9시", "1/10 21:00", "2027.1.10 21:00",
                     "2027년 1월 10일 오후 9시", "2027-01-10 21:00"):
            self.assertEqual(s.parse_start(text, now), datetime(2027, 1, 10, 21, tzinfo=s.KST))
        self.assertEqual(s.parse_start("오후 9시", now), now + timedelta(hours=1))
        self.assertEqual(s.parse_start("내일 오후 9시 반", now), now + timedelta(hours=25, minutes=30))
        self.assertEqual(s.parse_start("오전 12시", now), now + timedelta(hours=4))
        self.assertEqual(s.parse_start("오후 12시", now), now + timedelta(hours=16))
        self.assertIn("12/31 00:00", s.times(now + timedelta(hours=1), 3))
        for invalid in ("오후 13시", "2월 31일 20:00", "오늘 오전 8시", "2021-01-01 12:00"):
            with self.assertRaises(ValueError):
                s.parse_start(invalid, now)


def reaction(emoji, normal, burst=()):
    async def users(*, type, limit):
        for number in burst if type == discord.ReactionType.burst else normal:
            yield NS(bot=number == 99, id=number)
    return NS(emoji=emoji, burst_count=len(burst), users=users)


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = s.Store(self.root / "state.db")
        self.bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        s.install(self.bot, self.root)
        self.cmd = self.bot.tree.get_command("세션생성")
        self.guild = Mock(id=s.GUILD, filesize_limit=100000)
        self.guild.me.id = 99
        self.guild.create_scheduled_event = AsyncMock(return_value=NS(id=77))
        self.guild.fetch_scheduled_events = AsyncMock(return_value=[])
        self.coc = NS(id=1, name="Coc")
        self.open_tag = NS(id=2, name="구인중")
        self.source = Mock(spec=discord.Thread, id=123, parent_id=s.RECRUITING, guild=self.guild,
                           applied_tags=[self.coc, self.open_tag], jump_url="https://discord.com/channels/1/123")
        self.source.send = AsyncMock()
        self.source.remove_tags = AsyncMock()
        self.source.fetch_message = AsyncMock()
        self.post = NS(reactions=[reaction("🍎", [1, 2, 99]), reaction("<:star:123456789123456789>", [2], [3, 99])],
                       attachments=[])
        self.source.fetch_message.return_value = self.post
        self.room = NS(id=456, parent_id=s.SESSIONS, owner_id=99, name="달빛", fetch_message=AsyncMock())
        self.starter = NS(content="세션", add_reaction=AsyncMock(), edit=AsyncMock())
        self.room.fetch_message.return_value = self.starter
        self.forum = Mock(spec=discord.ForumChannel, id=s.SESSIONS,
                          available_tags=[NS(id=i+10, name=n) for i,n in enumerate(
                              ["COC", "펄프 크툴루", "위초", "추적", "펄프", "기타"])])
        self.forum.create_thread = AsyncMock(return_value=(self.room, self.starter))
        self.guild.fetch_channel = AsyncMock(side_effect=lambda i: self.room if i==456 else self.source)
        self.guild.get_channel.return_value = self.forum
        self.it = NS(guild_id=s.GUILD, guild=self.guild, user=NS(id=17), channel=self.source,
                     response=AsyncMock(), edit_original_response=AsyncMock())

    async def panel(self):
        await self.cmd.callback(self.it, "달빛", "내일 오후 9시")
        return self.it.edit_original_response.await_args.kwargs["view"]

    async def test_preview_and_cancel(self):
        panel = await self.panel()
        self.it.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        self.assertEqual(panel.choose.max_values, 5)
        self.assertEqual([o.label for o in panel.choose.options if o.default], ["COC"])
        self.assertEqual(panel.signup.people, [1, 2, 3])
        self.assertEqual(panel.plan.hours, 3)
        await panel.cancel.callback(self.it)
        self.forum.create_thread.assert_not_awaited()
        self.source.remove_tags.assert_not_awaited()
        self.guild.create_scheduled_event.assert_not_awaited()

    async def test_guard(self):
        self.source.parent_id = 1234
        await self.cmd.callback(self.it, "달빛", "내일 오후 9시")
        self.it.response.send_message.assert_awaited_once()
        self.source.fetch_message.assert_not_awaited()

    async def test_no_default_or_reactions(self):
        self.source.applied_tags = []
        self.post.reactions = []
        panel = await self.panel()
        self.assertTrue(panel.confirm.disabled)
        self.assertFalse(panel.signup.people)
        self.assertFalse(await panel.interaction_check(NS(user=NS(id=22), response=AsyncMock())))

    async def test_publish(self):
        image = NS(id=34, content_type="image/png", filename="a.png", read=AsyncMock(return_value=b"test"),
                   size=4, description=None, is_spoiler=lambda: False)
        image.save = lambda path: discord.Attachment.save(image, path)
        self.post.attachments = [image]
        panel = await self.panel()
        duplicate = await self.panel()
        panel.plan.tags = [10, 12]
        await panel.confirm.callback(self.it)
        self.assertTrue(panel.store.get(123).done)
        await duplicate.create()
        self.forum.create_thread.assert_awaited_once()
        kwargs = self.forum.create_thread.await_args.kwargs
        self.assertEqual([t.id for t in kwargs["applied_tags"]], [10, 12])
        self.assertEqual(kwargs["files"][0].filename, "a.png")
        self.assertIn("<@1> <@2> <@3>", kwargs["content"])
        self.assertEqual(kwargs["allowed_mentions"].to_dict()["users"], [1,2,3])
        self.assertEqual(self.starter.add_reaction.await_count, 2)
        self.guild.create_scheduled_event.assert_awaited_once()
        event = self.guild.create_scheduled_event.await_args.kwargs
        self.assertEqual(event["end_time"] - event["start_time"], timedelta(hours=3))
        self.assertEqual(event["location"], panel.plan.link)
        self.source.remove_tags.assert_awaited_once_with(self.open_tag)
        self.source.send.assert_awaited_once()

    async def test_changed_list_requires_new_confirmation(self):
        panel = await self.panel()
        self.post.reactions = [reaction("🥝", [4])]
        await panel.confirm.callback(self.it)
        self.assertEqual(panel.signup.people, [4])
        self.assertFalse(panel.is_finished())
        self.forum.create_thread.assert_not_awaited()

    async def test_partial_retry_after_event_timeout(self):
        panel = await self.panel()
        self.guild.create_scheduled_event.side_effect = TimeoutError()
        await panel.confirm.callback(self.it)
        self.source.remove_tags.assert_not_awaited()
        self.guild.fetch_scheduled_events.return_value = [NS(id=77, location=panel.plan.link, creator_id=99)]
        retry = await self.panel()
        await retry.confirm.callback(self.it)
        self.assertTrue(retry.store.get(123).done)
        self.forum.create_thread.assert_awaited_once()
        self.guild.create_scheduled_event.assert_awaited_once()

    async def test_lost_forum_response(self):
        panel = await self.panel()
        self.forum.create_thread.side_effect = TimeoutError()
        await panel.confirm.callback(self.it)
        self.starter.content = self.source.jump_url
        self.guild.active_threads = AsyncMock(return_value=[self.room])
        retry = await self.panel()
        self.assertEqual(retry.plan.room, 456)
        await retry.confirm.callback(self.it)
        self.assertTrue(retry.store.get(123).done)
        self.forum.create_thread.assert_awaited_once()
