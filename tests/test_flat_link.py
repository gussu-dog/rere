import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import flat_link as link
import main as m


class FlatLinkTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.id = 101
        self.channel.send = AsyncMock()
        self.channel.history.return_value.__aiter__.return_value = []
        self.msg = NS(id=11, guild=NS(id=1), channel=self.channel, author=NS(mention="<@22>"),
                      add_reaction=AsyncMock(), remove_reaction=AsyncMock())
        self.line = m.FLAT_CHEER_MESSAGES[0]
        self.reply = NS(author=NS(id=link.FLAT_ID, bot=True), webhook_id=None, guild=self.msg.guild,
                        channel=self.channel, reference=NS(message_id=11), content=self.line)
        self.enterContext(patch.object(m.bot._connection, "user", NS(id=link.RERE_ID)))
        self.enterContext(patch.object(link, "WAIT_SECONDS", 0.02))
        self.webhook = NS(send=AsyncMock())
        self.get_hook = self.enterContext(patch.object(m, "get_flat_webhook", AsyncMock(return_value=self.webhook)))

    async def test_real_reply_takes_priority(self):
        async def deliver(emoji):
            self.assertEqual(emoji, link.CHEER)
            await m.bot.extra_events["on_message"][-1](self.reply)
        self.msg.add_reaction.side_effect = deliver
        before = list(m.bot.extra_events["on_message"])
        await m.send_chat_response(self.msg, self.line, flat=True)
        self.get_hook.assert_not_awaited()
        self.msg.remove_reaction.assert_awaited_once()
        self.assertEqual(before, m.bot.extra_events["on_message"])

    async def test_wrong_sender_or_unrelated_reply_cannot_suppress_fallback(self):
        for override in (dict(author=NS(id=8, bot=True)), dict(webhook_id=34), dict(reference=None),
                         dict(guild=NS(id=2)), dict(channel=NS(id=103)), dict(content="다른 내용")):
            self.assertFalse(link.is_flat_reply(NS(**(vars(self.reply) | override)), self.msg, [self.line]))
        await m.send_chat_response(self.msg, self.line, flat=True)
        self.webhook.send.assert_awaited_once()
        self.assertEqual(self.webhook.send.await_args.args[0], "<@22> " + self.line)
        self.msg.remove_reaction.assert_awaited_once()

    async def test_missed_event_and_no_reaction_permission(self):
        self.channel.history.return_value.__aiter__.return_value = [self.reply]
        await m.send_chat_response(self.msg, self.line, flat=True)
        self.get_hook.assert_not_awaited()
        self.msg.add_reaction.side_effect = discord.Forbidden(NS(status=403, reason="Forbidden"), "Denied")
        await m.send_chat_response(self.msg, m.FLAT_FORTUNE_MESSAGES[0], flat=True)
        self.webhook.send.assert_awaited_once()

    async def test_retry_stays_with_requester(self):
        self.channel.send.return_value = self.msg
        self.msg.edit = AsyncMock()
        view = m.ChoiceRetryView(22, ["A", "B"])
        with patch.object(link, "request_flat", AsyncMock(return_value=True)):
            self.assertTrue(await m.try_live_choice(self.channel, view))
        self.msg.edit.assert_awaited_once_with(view=view)
        other = NS(user=NS(id=30))
        with patch.object(m, "send_response", AsyncMock()) as respond:
            await view.retry.callback(other)
            self.assertTrue(respond.await_args.kwargs["ephemeral"])
            self.assertFalse(view.is_finished())
