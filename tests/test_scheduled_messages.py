import asyncio
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord
import scheduled_messages as sm


class Times(unittest.TestCase):
    def test_korean_time(self):
        now = datetime(2026, 12, 31, 23, 55, tzinfo=sm.KST)
        for text, result in [
            ("10분 후", "2027-01-01 00:05"), ("1시간 10분 뒤", "2027-01-01 01:05"),
            ("내일 오후 3시", "2027-01-01 15:00"), ("모레 오전 12시 5분", "2027-01-02 00:05"),
            ("오후 12:30", "2027-01-01 12:30"), ("23:59", "2026-12-31 23:59"),
            ("2027-01-01 09:00", "2027-01-01 09:00"), ("2027.1.2 9:30", "2027-01-02 09:30"),
        ]:
            self.assertEqual(sm.stamp(sm.parse_time(text, now)), result)
        for text in ("0분 후", "어제", "오늘 10:00", "오후 13시", "25:10", "2027-02-29 09:00"):
            with self.assertRaises(ValueError):
                sm.parse_time(text, now)


class Scheduled(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.q = sm.Queue(Path(folder.name) / "q.db")
        self.q.setup()
        self.interaction = NS(user=NS(id=2), guild_id=1, edit_original_response=AsyncMock(),
                              response=NS(defer=AsyncMock(), send_modal=AsyncMock()), client=Mock())
        self.owner = NS(id=2, display_name="예약자", display_avatar=NS(url="avatar"), is_timed_out=lambda: False)
        self.me = NS(id=4, is_timed_out=lambda: False)
        self.channel = Mock(spec=discord.TextChannel)
        self.channel.guild = NS(me=self.me, fetch_member=AsyncMock(return_value=self.owner),
                                get_channel_or_thread=Mock(return_value=self.channel))
        self.channel.permissions_for.return_value = NS(view_channel=True, send_messages=True, manage_webhooks=True)
        self.client = self.interaction.client
        self.client.user = self.me
        self.client.get_guild.return_value = self.channel.guild
        self.hook = NS(name=sm.HOOK, token="example", user=self.me, send=AsyncMock())
        self.channel.webhooks = AsyncMock(return_value=[self.hook])
        self.channel.send = AsyncMock()

    def add(self, due=1):
        self.q.change(1, 2, 3, due, "안녕 @everyone")
        return self.q.page(1, 2, 0)[0]

    def test_isolation_and_stale_actions(self):
        row = self.add()
        self.assertFalse(self.q.page(1, 7, 0))
        self.assertFalse(self.q.page(9, 2, 0))
        self.assertFalse(self.q.cancel(1, 7, row))
        self.assertFalse(self.q.change(9, 2, 3, 2, "bad", row))
        self.assertTrue(self.q.change(1, 2, 3, 2, "수정", row))
        self.assertFalse(self.q.cancel(1, 2, row))
        self.assertFalse(self.q.claim(1))
        self.assertTrue(self.q.cancel(1, 2, self.q.page(1, 2, 0)[0]))
        self.assertFalse(self.q.claim(3))

    async def test_restart_and_atomic_claim(self):
        row = self.add()
        copy = sm.Queue(self.q.path)
        claimed = await asyncio.gather(*(asyncio.to_thread(q.claim, 2) for q in (self.q, copy)))
        self.assertEqual(sum(map(len, claimed)), 1)
        self.assertFalse(self.q.cancel(1, 2, row))
        copy.recover()
        self.assertFalse(copy.claim(3))
        self.assertEqual(copy.page(1, 2, 0)[0]["state"], "unknown")

    async def test_delivery(self):
        self.add()
        await sm.process_due(self.client, self.q)
        await sm.process_due(self.client, self.q)
        self.hook.send.assert_awaited_once()
        args = self.hook.send.await_args
        self.assertIn("예약 메시지", args.args[0])
        self.assertEqual(args.kwargs["username"], "예약자")
        self.assertEqual(args.kwargs["avatar_url"], "avatar")
        self.assertFalse(args.kwargs["allowed_mentions"].everyone)
        self.assertFalse(self.q.page(1, 2, 0))

    async def test_lost_permission(self):
        self.add()
        self.channel.permissions_for.return_value.send_messages = False
        await sm.process_due(self.client, self.q)
        self.hook.send.assert_not_awaited()
        self.channel.send.assert_not_awaited()
        self.assertEqual(self.q.page(1, 2, 0)[0]["state"], "failed")

    async def test_no_webhook(self):
        self.add()
        self.channel.permissions_for.return_value.manage_webhooks = False
        await sm.process_due(self.client, self.q)
        self.channel.send.assert_awaited_once()
        self.assertIn("예약 메시지 · 예약자", self.channel.send.await_args.args[0])

    async def test_thread_and_uncertain_delivery(self):
        self.add()
        thread = Mock(spec=discord.Thread)
        thread.parent = self.channel
        thread.guild = self.channel.guild
        thread.archived = thread.locked = False
        thread.is_private.return_value = False
        thread.permissions_for.return_value = NS(view_channel=True, send_messages_in_threads=True)
        thread.guild.get_channel_or_thread.return_value = thread
        self.hook.send.side_effect = asyncio.TimeoutError
        await sm.process_due(self.client, self.q)
        await sm.process_due(self.client, self.q)
        self.hook.send.assert_awaited_once()
        self.assertIs(self.hook.send.await_args.kwargs["thread"], thread)
        self.channel.send.assert_not_awaited()
        self.assertEqual(self.q.page(1, 2, 0)[0]["state"], "unknown")

    async def test_panel_and_modal(self):
        it = self.interaction
        await sm.Panel(self.q, 3).refresh(it)
        def panel():
            return it.edit_original_response.await_args.kwargs["view"]
        self.assertTrue(panel().edit.disabled)
        await panel().create.callback(it)
        editor = it.response.send_modal.await_args.args[0]
        editor.when._value = "10분 후"
        editor.body._value = "새 예약"
        await editor.on_submit(it)
        self.assertEqual(self.q.page(1, 2, 0)[0]["body"], "새 예약")
        self.assertEqual(len(panel().pick.options), 1)
        await panel().refresh(it, selected=self.q.page(1, 2, 0)[0]["id"])
        self.assertFalse(panel().edit.disabled)
        await panel().edit.callback(it)
        self.assertEqual(it.response.send_modal.await_args.args[0].body.default, "새 예약")
        await panel().cancel.callback(it)
        self.assertFalse(self.q.page(1, 2, 0))
        for i in range(6):
            self.add(i)
        await panel().refresh(it)
        self.assertFalse(panel().next_page.disabled)
        await panel().next_page.callback(it)
        self.assertEqual(len(panel().pick.options), 1)
