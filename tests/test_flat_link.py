import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import flat_link as link
import main as m
import duo_chat as duo


class DuoTests(unittest.IsolatedAsyncioTestCase):
    async def test_avatar_reaction_uses_each_bots_own_emoji(self):
        for bot, rate, emoji_id in ((duo.RERE, .20, 1587720703359197325), (duo.FLAT, .05, 1587720707666743439)):
            name, chance, emojis, weights = duo.MENTION_REACTIONS[bot]
            self.assertEqual(rate, chance)
            self.assertEqual(weights[0] / sum(weights), .50)
            self.assertGreater(weights[0], max(weights[1:]))
            msg = NS(content=f"우리 {name} 귀엽다", type=discord.MessageType.default, add_reaction=AsyncMock())
            with patch.object(duo.random, "random", side_effect=[rate, 0]), \
                    patch.object(duo.random, "choices", return_value=[emojis[0]]):
                await duo.react_to_name(msg, bot)
                msg.add_reaction.assert_not_awaited()
                await duo.react_to_name(msg, bot)
            msg.add_reaction.assert_awaited_once_with(f"<:rere:{emoji_id}>")

    async def test_rere_asides_rotate_only_for_real_flat(self):
        rere = duo.Dialogue(duo.RERE)
        channel = NS(id=11, send=AsyncMock())
        msg = NS(id=1, channel=channel, guild=NS(), author=NS(id=duo.FLAT, bot=True),
                 webhook_id=None, content="………야옹.")
        with patch.object(duo.random, "random", return_value=0.20):
            await rere.handle(msg)
        with patch.object(duo.random, "random", return_value=0.0):
            await rere.handle(msg)
            msg.id += 1
            msg.webhook_id = 123
            await rere.handle(msg)
            msg.webhook_id = None
            msg.author.id = 999
            await rere.handle(msg)
            channel.send.assert_not_awaited()
            msg.author.id = duo.FLAT
            for prompt, replies in duo.RERE_ASIDES.items():
                msg.content = prompt
                channel.send.reset_mock()
                for _ in range(2 * len(replies)):
                    msg.id += 1
                    await rere.handle(msg)
                    await rere.handle(msg)
                lines = [c.args[0] for c in channel.send.await_args_list]
                self.assertCountEqual(lines[:len(replies)], replies)
                self.assertCountEqual(lines[len(replies):], replies)
                self.assertTrue(all(a != b for a, b in zip(lines, lines[1:])))
                self.assertTrue(set(lines).isdisjoint(duo.FLAT_ASIDES))

    async def test_thanks_and_clock_out_asides(self):
        flat = duo.Dialogue(duo.FLAT)
        channel = NS(id=11, send=AsyncMock())
        for mid, (topic, line, reply) in enumerate((
            ("고마워", duo.THANKS_CALL, "그건 저도 동의합니다."),
            ("수고했어", duo.CLOCK_OUT_CALL, "선배, 아직 근무 중입니다."),
        )):
            self.assertIn(line, m.RERE_CHAT_REPLIES[topic])
            msg = NS(id=mid, channel=channel, guild=NS(), author=NS(id=duo.RERE, bot=True),
                     webhook_id=None, content=line)
            with patch.object(duo.random, "random", return_value=0.1):
                await flat.handle(msg)
            channel.send.assert_awaited_once_with(reply)
            channel.send.reset_mock()

    async def test_flat_occasionally_acknowledges_cute_call(self):
        flat = duo.Dialogue(duo.FLAT)
        channel = NS(id=11, send=AsyncMock())
        msg = NS(id=1, channel=channel, guild=NS(), author=NS(id=duo.RERE, bot=True),
                 webhook_id=None, content=duo.CUTE_CALL)
        with patch.object(duo.random, "random", side_effect=[0.20, 0.199]) as roll:
            await flat.handle(msg)
            await flat.handle(msg)
            channel.send.assert_not_awaited()
            msg.id = 2
            await flat.handle(msg)
            await flat.handle(msg)
            channel.send.assert_awaited_once()
            self.assertIn(channel.send.await_args.args[0], duo.CUTE_REPLIES)
            for msg.content in m.RERE_CHAT_REPLIES["귀여워"]:
                if msg.content != duo.CUTE_CALL:
                    msg.id += 1
                    await flat.handle(msg)
            self.assertEqual(roll.call_count, 2)

    async def test_plain_chat_matches_only_once_in_same_channel(self):
        flat = duo.Dialogue(duo.FLAT)
        channel = NS(id=11, send=AsyncMock())
        def request(mid):
            return NS(id=mid, guild=NS(), channel=channel, author=NS(bot=False),
                      webhook_id=None, content="레레야 뭐해?")
        def observe(mid, text, cid=11):
            flat.observe(NS(id=mid, channel=NS(id=cid), author=NS(id=duo.RERE),
                            webhook_id=None, reference=None, content=text))
        tasks = [asyncio.create_task(flat.handle(request(mid))) for mid in (10, 11)]
        await asyncio.sleep(0)
        observe(9, duo.LAUGH)
        observe(12, duo.LAUGH, cid=12)
        observe(13, "다른 대화")
        self.assertFalse(any(f.done() for f in flat.pending.values()))
        observe(14, duo.LAUGH)
        observe(14, duo.LAUGH)
        self.assertEqual(sum(f.done() for f in flat.pending.values()), 1)
        observe(15, duo.BUSY_LINES[0])
        await asyncio.gather(*tasks)
        channel.send.assert_awaited_once_with(duo.DIALOGUES["busy"][1])

    async def test_rere_name_reaction(self):
        msg = NS(content="이거 레레한테 시켜볼까?", author=NS(bot=False), guild=NS(),
                 webhook_id=None, type=discord.MessageType.reply, add_reaction=AsyncMock())
        with patch.object(duo.random, "random", side_effect=[0.20, 0.199]):
            await m.on_chat_rere_request(msg)
            msg.add_reaction.assert_not_awaited()
            await m.on_chat_rere_request(msg)
        msg.add_reaction.assert_awaited_once()
        self.assertIn(msg.add_reaction.await_args.args[0], ("<:rere:1587720703359197325>", "👀", "😊", "👋", "✨"))
        with patch.object(duo.random, "random", return_value=0):
            for msg.content in ("플랫아 레레 귀엽지?", "/검색 레레", "레레야 테스트", "오늘 플랫 봤어?"):
                await m.on_chat_rere_request(msg)
            msg.content = "레레 열일하네"
            msg.author = NS(bot=True, id=123)
            await m.on_chat_rere_request(msg)
        msg.add_reaction.assert_awaited_once()

    async def test_flat_can_stay_quiet(self):
        flat = duo.Dialogue(duo.FLAT)
        msg = NS(id=1, channel=NS(id=11), author=NS(bot=False), content="레레야!!!",
                 guild=NS(id=1), webhook_id=None, reply=AsyncMock())
        flat.observe(NS(author=NS(id=duo.RERE), channel=msg.channel, reference=NS(message_id=1),
                        webhook_id=None, content=duo.DIALOGUES["sorry"][0]))
        with patch.object(duo.random, "random", return_value=0.30):
            await flat.handle(msg)
        msg.reply.assert_not_awaited()

    async def test_online_pair(self):
        self.enterContext(patch.object(duo.random, "random", return_value=0.29))
        rere, flat = duo.Dialogue(duo.RERE), duo.Dialogue(duo.FLAT)
        channel = NS(id=11, send=AsyncMock())
        guild = NS(id=1)
        play = AsyncMock()
        for mid, (content, kind) in enumerate((
            ("레레야!!!", "sorry"), ("플랫아 레레는 뭐해?", "rere"),
            ("레레야 플랫은 뭐해?", "flat"), ("레레야 플랫아", "both"),
            ("레레야 브금 틀어 줘", "music"), ("레레야 뭐해?", "busy"),
            ("레레야 뭐해?", None),
        )):
            lines = []

            def message(own, peer):
                async def send(text):
                    self.assertNotEqual(kind, "music")
                    await asyncio.sleep(0)
                    lines.append(text)
                    peer.observe(NS(id=100+mid, author=NS(id=own.own_id), webhook_id=None,
                                    content=text, channel=channel, reference=None))

                async def reply(text, *, mention_author):
                    self.assertEqual(kind, "music")
                    self.assertFalse(mention_author)
                    lines.append(text)
                    peer.observe(NS(author=NS(id=own.own_id), webhook_id=None, content=text,
                                    channel=channel, reference=NS(message_id=mid)))
                return NS(author=NS(bot=False), id=mid, guild=guild, channel=NS(id=channel.id, send=send),
                          content=content, webhook_id=None, reply=reply)

            busy = duo.LAUGH if kind else "여러분을 관찰하고 있었어요!"
            await asyncio.gather(rere.handle(message(rere, flat), pick_busy=lambda: busy),
                                 flat.handle(message(flat, rere), play=play))
            self.assertEqual(lines, list(duo.DIALOGUES[kind]) if kind else [busy])
            channel.send.assert_not_awaited()
            self.assertFalse(rere.pending or flat.pending)
        play.assert_awaited_once()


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
