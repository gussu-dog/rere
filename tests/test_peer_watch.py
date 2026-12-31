import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, AsyncMock, patch

import discord
import peer_watch as watch


class PeerWatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 0
        self.enterContext(patch.object(watch, "time", NS(monotonic=lambda: self.now)))
        self.owner = NS(id=watch.OWNER, send=AsyncMock())
        self.peer = NS(id=watch.FLAT, status=discord.Status.offline)
        self.guild = NS(unavailable=False, query_members=AsyncMock(return_value=[self.peer]))
        self.bot = NS(ws=NS(open=True), is_ready=lambda: True, user=NS(id=watch.RERE),
                      application=NS(owner=self.owner), get_guild=Mock(return_value=self.guild))
        self.monitor = watch.Monitor(self.bot, watch.RERE)

    async def ticks(self, count):
        for _ in range(count):
            await self.monitor.poll()
            self.now += watch.INTERVAL

    async def test_both_directions(self):
        self.assertEqual(self.monitor.poll.seconds, 600)
        for own, peer in ((watch.RERE, watch.FLAT), (watch.FLAT, watch.RERE)):
            self.bot.user.id, self.peer.id = own, peer
            self.peer.status = discord.Status.offline
            self.monitor = watch.Monitor(self.bot, own)
            self.owner.send.reset_mock()
            await self.ticks(3)
            self.owner.send.assert_not_awaited()
            await self.ticks(1)
            self.owner.send.assert_awaited_once_with(watch.MESSAGES[own][0])
            await self.ticks(3)
            self.owner.send.assert_awaited_once_with(watch.MESSAGES[own][0])
            self.guild.query_members.assert_awaited_with(user_ids=[peer], presences=True, cache=False)
            self.peer.status = discord.Status.idle
            await self.ticks(2)
            self.assertEqual(self.owner.send.await_count, 2)
            self.owner.send.assert_awaited_with(watch.MESSAGES[own][1])

    async def test_no_retrospective_outage(self):
        await self.ticks(3)
        self.bot.ws.open = False
        await self.ticks(6)
        self.bot.ws = NS(open=True)
        await self.ticks(3)
        self.now += 3600
        await self.ticks(1)
        self.guild.query_members.side_effect = TimeoutError()
        await self.ticks(1)
        self.guild.query_members.side_effect = None
        await self.ticks(2)
        self.peer.status = discord.Status.online
        await self.ticks(1)
        self.owner.send.assert_not_awaited()

    async def test_missing_permission_or_wrong_recipient(self):
        self.bot.application_flags = discord.ApplicationFlags()
        intents = discord.Intents.none()
        self.monitor.configure(intents)
        self.assertFalse(intents.presences)
        self.bot.application_flags = discord.ApplicationFlags(gateway_presence_limited=True)
        self.monitor.configure(intents)
        self.assertTrue(intents.presences)
        self.assertFalse(intents.members)
        self.owner.id = 123
        await self.ticks(6)
        self.owner.send.assert_not_awaited()
