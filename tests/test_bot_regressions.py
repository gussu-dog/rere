import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import main as m
import mafia_game as mafia


class HitLocationTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_locations(self):
        areas = ["오른다리"] * 3 + ["왼다리"] * 3 + ["배"] * 4 + ["가슴"] * 5 + ["오른팔"] * 2 + ["왼팔"] * 2 + ["머리"]
        with patch.object(m, "send_response") as send:
            for roll, area in enumerate(areas, 1):
                sides = 12 if roll == 20 else 10
                for subroll in range(1, sides + 1):
                    paired = (area == "가슴" and subroll == 1) or (area == "머리" and subroll in (3, 4, 6, 7))
                    with patch.object(m.random, "randint", side_effect=[roll, subroll, 2]) as dice:
                        await m.hit_location.callback(NS())
                    expected = [(1, 20), (1, sides)] + ([(1, 2)] if paired else [])
                    self.assertEqual([c.args for c in dice.call_args_list], expected)
                    result = send.await_args.args[1]
                    self.assertIn(f"**{area} (", result)
                    self.assertEqual("1d2 [2]" in result, paired)

    async def test_specific_hits(self):
        for rolls, label in [([17, 3], "오른팔 (손목)"), ([8, 5], "배 (오른쪽 옆구리)"),
                             ([13, 10], "가슴 (등)"), ([20, 4, 2], "머리 (왼쪽 눈)"),
                             ([20, 6, 1], "머리 (오른쪽 귀)"), ([20, 10], "머리 (목)"),
                             ([20, 11], "머리 (뒤통수)"), ([20, 12], "머리 (목덜미)")]:
            with patch.object(m.random, "randint", side_effect=rolls), patch.object(m, "send_response") as send:
                await m.hit_location.callback(NS())
            self.assertIn(f"**{label}**", send.await_args.args[1])


class InsanityTests(unittest.IsolatedAsyncioTestCase):
    async def test_realtime_rolls_kind_then_turns(self):
        mode = m.app_commands.Choice(name="실시간", value="실시간")
        with patch.object(m.random, "randint", side_effect=[7, 3]) as dice, patch.object(m, "send_response") as send:
            await m.insanity_check.callback(NS(), mode)
        self.assertEqual([c.args for c in dice.call_args_list], [(1, 10), (1, 10)])
        result = send.await_args.args[1]
        self.assertIn("[7] → **필사적인 도주**", result)
        self.assertIn("[3] → **3턴**", result)

    async def test_summary_rolls_hours_for_every_outcome(self):
        mode = m.app_commands.Choice(name="요약", value="요약")
        labels = ("기억상실", "도난", "부상", "폭력", "사상/신념", "중요한 사람들", "시설 감금", "필사적인 도주", "공포증", "집착증")
        for number, label in enumerate(labels, 1):
            hours = 11 - number
            with patch.object(m.random, "randint", side_effect=[number, hours]) as dice, patch.object(m, "send_response") as send:
                await m.insanity_check.callback(NS(user=NS(id=3)), mode)
            self.assertEqual([c.args for c in dice.call_args_list], [(1, 10), (1, 10)])
            self.assertIn(f"[{number}] → **{label}**", send.await_args.args[1])
            self.assertIn(f"**{hours}시간**", send.await_args.args[1])
            self.assertEqual(send.await_args.kwargs["view"] is not None, number >= 9)
            self.assertNotIn("턴", send.await_args.args[1])

    async def test_all_details_and_reroll(self):
        for mode in ("실시간", "요약"):
            for kind in range(1, 11):
                with patch.object(m.random, "randint", side_effect=[kind, 6]):
                    result = m.insanity.Result(mode)
                self.assertIn(result.name, result.render())
                if not result.options:
                    continue
                size = 100 if kind >= 9 else 6
                self.assertEqual(len(result.options), size)
                self.assertEqual(len({option.partition(" · ")[0] for option in result.options}), size)
                for i, description in enumerate(result.options):
                    result.detail = i
                    text = result.render()
                    self.assertIn(f"1d{size} [{i+1}]", text)
                    for part in description.split(" · "):
                        self.assertIn(part, text)
                if kind < 9:
                    continue
                view = m.insanity.RerollView(3, result)
                it = NS(user=NS(id=4), response=NS(send_message=AsyncMock(), defer=AsyncMock()),
                        edit_original_response=AsyncMock())
                self.assertFalse(await view.interaction_check(it))
                it.user.id = 3
                self.assertTrue(await view.interaction_check(it))
                await view.reroll.callback(it)
                self.assertNotEqual(result.detail, size - 1)
                self.assertEqual((result.kind, result.duration, result.mode), (kind, 6, mode))
                it.edit_original_response.assert_awaited_once_with(content=result.render(), view=view)


class RereChatTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(m, "_last_chat_reply", {}))

    async def test_preference_chat_replies(self):
        msg = NS(author=NS(bot=False), webhook_id=None, guild=NS(), channel=NS(id=11, send=AsyncMock()))
        for msg.content in ("레레야 벌레 좋아?", "레레 벌레를 좋아해?", "레레야, 바퀴벌레 좋아해요?"):
            await m.on_chat_rere_request(msg)
        lines = [call.args[0] for call in msg.channel.send.await_args_list]
        self.assertEqual(len(lines), 3)
        self.assertTrue(all(line in m.preferences.REPLIES["bug"] for line in lines))
        self.assertTrue(all(a != b for a, b in zip(lines, lines[1:])))

    async def test_positive_preferences_avoid_last_five_responses(self):
        msg = NS(author=NS(bot=False), webhook_id=None, guild=NS(), channel=NS(id=11, send=AsyncMock()))
        with patch.object(m.preferences, "preference_topic", return_value="like"), \
                patch.object(m.random, "choice", side_effect=lambda options: options[0]):
            for verb, replies in (("좋아", m.preferences.REPLIES), ("싫어", m.preferences.DISLIKE_REPLIES)):
                msg.content = f"레레야 딸기 {verb}해?"
                lines = []
                for _ in range(12):
                    await m.on_chat_rere_request(msg)
                    line = msg.channel.send.await_args.args[0]
                    self.assertIn(line, replies["like"])
                    self.assertNotIn(line, lines[-5:])
                    lines.append(line)

    async def test_dislike_questions(self):
        self.assertEqual(m.preferences.REPLIES.keys(), m.preferences.DISLIKE_REPLIES.keys())
        msg = NS(author=NS(bot=False), webhook_id=None, guild=NS(), channel=NS(id=11, send=AsyncMock()))
        for msg.content, topic in (("레레야 벌레 싫어?", "bug"), ("레레 거짓말을 싫어해요?", "lie"),
                                   ("레레야 딸기 싫어해?", m.preferences.preference_topic("딸기"))):
            await m.on_chat_rere_request(msg)
            msg.channel.send.assert_awaited_once()
            self.assertIn(msg.channel.send.await_args.args[0], m.preferences.DISLIKE_REPLIES[topic])
            msg.channel.send.reset_mock()

    def test_fixed_preferences(self):
        def topic(question):
            result = m.preferences.parse_preference(question)
            opposite = m.preferences.parse_preference(question.replace("좋아", "싫어"))
            if result is None:
                self.assertIsNone(opposite)
                return None
            self.assertEqual(opposite, (result[0], "싫어"))
            return result[0]

        for question, expected in (
            ("일하는 거 좋아?", "work"), ("야근을 좋아해?", "work"), ("플랫이 좋아?", "flat"),
            ("플랫을 괴롭히는 거 좋아?", "hurt_flat"), ("나 좋아해?", "friend"),
            ("쓰레기 좋아?", "trash"), ("혼자 있는 걸 좋아?", "alone"),
            ("고장나는 거 좋아?", "break"), ("이별 좋아?", "parting"),
            ("시발 좋아?", "skip"), ("뭐 좋아해?", None), ("사과 안 좋아해?", None),
            ("사과, 포도 중에 누가 좋아? 골라줘", None),
        ):
            self.assertEqual(topic(question), expected, question)
        for subject, particle in (("사과", "를"), ("고양이", "를"), ("민트 초콜릿", "을"), ("디안", "을")):
            expected = topic(subject + " 좋아?")
            self.assertIn(expected, ("like", "curious", "dislike"))
            self.assertEqual(topic(subject.replace(" ", "") + particle + " 좋아해?"), expected)

    async def test_cute_variants_and_no_repeat(self):
        msg = NS(author=NS(bot=False), webhook_id=None, guild=NS(), channel=NS(id=11, send=AsyncMock()))
        for phrase in ("레레 귀여워", "레레야 너무 귀여워!", "레레 진짜 귀엽다", "레레야 완전 귀엽네"):
            msg.content = phrase
            await m.on_chat_rere_request(msg)
        lines = [call.args[0] for call in msg.channel.send.await_args_list]
        self.assertEqual(len(lines), 4)
        self.assertTrue(all(line in m.RERE_CHAT_REPLIES["귀여워"] for line in lines))
        self.assertTrue(all(a != b for a, b in zip(lines, lines[1:])))
        msg.content = "레레야 안 귀여워"
        await m.on_chat_rere_request(msg)
        self.assertEqual(msg.channel.send.await_count, 4)

    async def test_short_call(self):
        send = AsyncMock()
        msg = NS(author=NS(bot=False), webhook_id=None, guild=NS(), channel=NS(id=11, send=send))
        for name in ("레레", "레레야"):
            msg.content = name
            await m.on_chat_rere_request(msg)
            send.assert_awaited_once()
            send.reset_mock()
            msg.content = name + "! 사랑해"
            await m.on_chat_rere_request(msg)
            send.assert_awaited_once()
            self.assertIn(send.await_args.args[0], m.RERE_CHAT_REPLIES["사랑해"])
            send.reset_mock()
            for request in (" 운세 봐줘", " 응원해줘", " 1d100", " 사과, 포도 골라줘"):
                msg.content = name + request
                with patch.object(m, "send_chat_response") as respond:
                    await m.on_chat_rere_request(msg)
                    respond.assert_awaited_once()
            for suffix, kind in (("!!!", "sorry"), (" 뭐해?", "busy"), (" 노래 틀어줘", "music"), (" 플랫아", "both")):
                self.assertEqual(m.duo_chat.identify(name + suffix), kind)
        for text in ("레레가", "레레한테", "레레야말로", "오늘 레레"):
            self.assertIsNone(m.duo_chat.RERE_CALL.match(text))
            self.assertIsNone(m.duo_chat.DIRECT_CALL.match(text))

    async def test_extra_reactions_keep_sheet_emojis(self):
        for name, key, extra in (("딜리아", "Delia", ["why_not", "_Other_Delia"]),
                                 ("아덴", "Arden", ["kirakira", "y_somden"]),
                                 ("얀", "Jan", ["_jan_"])):
            emojis = [NS(name=n, is_usable=lambda: True) for n in ["P_" + key, "C_N_" + key, *extra]]
            msg = NS(content=name, guild=NS(emojis=emojis), type=m.discord.MessageType.default, add_reaction=AsyncMock())
            keys = {("original", name): key, ("pulp", name): "C_" + key}
            with patch.object(m.registry, "emote_keys", keys), patch.object(m.random, "random", return_value=0), \
                    patch.object(m.random, "choice", side_effect=lambda options: options[-1]) as pick:
                await m.react_to_character(msg)
                self.assertEqual(pick.call_args_list[0].args[0], [[e, *emojis[2:]] for e in emojis[:2]])
                msg.add_reaction.assert_awaited_once_with(emojis[-1])

    async def test_ravan_names_use_one_pair_of_chat_emojis(self):
        emojis = [NS(name=name, is_usable=lambda: True) for name in ("waguwagu", "_Ravan_GiveMeIt")]
        msg = NS(guild=NS(emojis=emojis), type=m.discord.MessageType.default, add_reaction=AsyncMock())
        keys = {(m.SORTED_TABLE_SPREADSHEET_ID, "가마기"): None}
        with patch.object(m.registry, "emote_keys", keys), patch.object(m.random, "random", return_value=0) as roll:
            for msg.content in ("가마기", "라반!", "까마귀", "까마기", "가마기 라반 까마귀 까마기"):
                with patch.object(m.random, "choice", side_effect=lambda options: options[-1]) as pick:
                    await m.react_to_character(msg)
                    self.assertEqual(pick.call_args_list[0].args[0], [emojis])
                msg.add_reaction.assert_awaited_once_with(emojis[1])
                msg.add_reaction.reset_mock()
            msg.content = "까마귀가 라반이야"
            await m.react_to_character(msg)
            msg.add_reaction.assert_awaited_once()
            msg.add_reaction.reset_mock()
            msg.content = "까마귀과 라반장"
            await m.react_to_character(msg)
            msg.add_reaction.assert_not_awaited()
            self.assertEqual(roll.call_count, 6)

    async def test_chat_only_emoji_and_alias(self):
        emoji = NS(name="C_J_Via", is_usable=lambda: True)
        msg = NS(content="오늘 비아 어때?", guild=NS(emojis=[emoji]), type=m.discord.MessageType.default,
                 add_reaction=AsyncMock())
        with patch.object(m.registry, "emote_keys", {("pulp", "비아(심층)"): "C_Via"}), patch.object(m.random, "random", return_value=0):
            await m.react_to_character(msg)
        msg.add_reaction.assert_awaited_once_with(emoji)

    async def test_rare_delia_nickname(self):
        keys = {(m.PRECONFIGURED_SPREADSHEETS[0][0], "딜리아"): "Delia",
                (m.SORTED_TABLE_SPREADSHEET_ID, "딜리아"): "C_Delia"}
        emojis = [NS(name=n, is_usable=lambda: True) for n in ("P_Delia", "C_P_Delia")]
        msg = NS(guild=NS(emojis=emojis), type=m.discord.MessageType.default, add_reaction=AsyncMock())
        with patch.object(m.registry, "emote_keys", keys), patch.object(m.random, "choice", side_effect=lambda items: items[-1]):
            for msg.content, value, reacts in (("뽀뽀귀신이", 0.029, True), ("뽀뽀귀신", 0.03, False),
                                               ("펄프 뽀뽀귀신", 0, False), ("위초딜랴 뽀뽀귀신", 0.09, True),
                                               ("위초딜리아 뽀뽀귀신", 0.10, False)):
                with patch.object(m.random, "random", return_value=value) as roll:
                    await m.react_to_character(msg)
                    self.assertLessEqual(roll.call_count, 1)
                if reacts:
                    msg.add_reaction.assert_awaited_once_with(emojis[0])
                else:
                    msg.add_reaction.assert_not_awaited()
                msg.add_reaction.reset_mock()

    async def test_chat_nicknames_with_particles_and_sheet_prefixes(self):
        keys = {
            (m.SORTED_TABLE_SPREADSHEET_ID, "비아(심층)"): "C_Via",
            (m.TRACKING_SPREADSHEET_ID, "비아"): "T_VIA",
            (m.PRECONFIGURED_SPREADSHEETS[0][0], "딜리아"): "Delia",
        }
        emojis = [NS(name=n, is_usable=lambda: True) for n in ("C_J_Via", "T_P_VIA", "why_not")]
        msg = NS(guild=NS(emojis=emojis), type=m.discord.MessageType.default, add_reaction=AsyncMock())
        with patch.object(m.registry, "emote_keys", keys), patch.object(m.random, "random", return_value=0):
            for msg.content, emoji in zip(("펄프뱌가", "추적 뱌", "위초딜랴는"), emojis):
                await m.react_to_character(msg)
                msg.add_reaction.assert_awaited_once_with(emoji)
                msg.add_reaction.reset_mock()
            msg.content = "뱌뱌 딜랴님"
            await m.react_to_character(msg)
            msg.add_reaction.assert_not_awaited()

    async def test_sheet_prefix_filters_each_character_mention(self):
        keys = {
            (m.PRECONFIGURED_SPREADSHEETS[0][0], "얀"): "Jan",
            (m.SORTED_TABLE_SPREADSHEET_ID, "얀"): "C_Jan",
            (m.TRACKING_SPREADSHEET_ID, "얀"): "T_Jan",
        }
        emojis = [NS(name=n, is_usable=lambda: True) for n in ("P_Jan", "C_P_Jan", "T_P_Jan")]
        msg = NS(guild=NS(emojis=emojis), type=m.discord.MessageType.default, add_reaction=AsyncMock())
        for msg.content, indices in (("위초얀이", [0]), ("펄프 얀", [1]), ("(추적)얀은", [2]),
                                     ("[펄프] 얀과 추적얀", [1, 2]), ("얀", [0, 1, 2])):
            with patch.object(m.registry, "emote_keys", keys), patch.object(m.random, "random", return_value=0) as roll, \
                    patch.object(m.random, "choice", side_effect=lambda items: items[0]) as pick:
                await m.react_to_character(msg)
                roll.assert_called_once()
                self.assertEqual(pick.call_args_list[0].args[0], [[emojis[i]] for i in indices], msg.content)
        self.assertTrue(m.standalone_name("오늘 펄프 해", "해", "펄프"))
        self.assertFalse(m.standalone_name("추적 비아가", "비아", "펄프"))
        self.assertFalse(m.standalone_name("가펄프얀", "얀", "펄프"))

    def test_standalone_character_names(self):
        for text in ("얀", "얀!", "오늘 얀 진짜", "얀, 로라", "‘얀’", "얀이랑 얀"):
            self.assertTrue(m.standalone_name(text, "얀"), text)
        for text in ("얀이", "오늘 얀은", "얀한테", "얀이랑", "얀을!", "얀이는", "얀에게서"):
            self.assertTrue(m.standalone_name(text, "얀"), text)
        for text in ("얀가", "하얀색", "얀이름", "얀_로라", "얀ㅋㅋㅋ", "얀이ㅋㅋ"):
            self.assertFalse(m.standalone_name(text, "얀"), text)
        self.assertTrue(m.standalone_name("딜리아가 왔다", "딜리아"))
        self.assertFalse(m.standalone_name("딜리아이", "딜리아"))
        self.assertFalse(m.standalone_name("딜리아ㅋㅋㅋ", "딜리아"))

    def test_sun_name_avoids_common_verb_endings(self):
        for text in ("어렵긴 해", "하긴 해", "그렇긴 해.", "너 뭐 해?", "내일 해야 해!", "이건 내가 해", "해도 돼?", "해요", "해가며"):
            self.assertFalse(m.standalone_name(text, "해"), text)
        for text in ("해", "해!", "해 뭐 해?", "얀, 해", "로라 / 해", "‘해’", "하긴 해.\n해!", "오늘 해가", "얀이 해한테", "해는?"):
            self.assertTrue(m.standalone_name(text, "해"), text)
        self.assertTrue(m.standalone_name("오늘 얀", "얀"))

    async def test_one_roll_for_duplicate_names(self):
        keys = {("pulp", "얀"): "P_Yan", ("other", "얀"): "C_Yan", ("other", "로라"): "Laura"}
        emojis = [NS(name=name, is_usable=lambda: True) for name in ("P_P_Yan", "P_N_Yan", "C_P_Yan")]
        msg = NS(author=NS(bot=False), guild=NS(emojis=emojis), webhook_id=None, add_reaction=AsyncMock(),
                 type=m.discord.MessageType.default, content="얀, 얀! 로라")
        with patch.object(m.registry, "emote_keys", keys), patch.object(m.random, "random", side_effect=[0.1, 0.099]) as roll:
            await m.on_chat_rere_request(msg)
            msg.add_reaction.assert_not_awaited()
            with patch.object(m.random, "choice", side_effect=lambda items: items[-1]) as pick:
                await m.on_chat_rere_request(msg)
                self.assertEqual(pick.call_args_list[0].args[0], [emojis[:2], emojis[2:]])
            msg.add_reaction.assert_awaited_once_with(emojis[2])
            self.assertEqual(roll.call_count, 2)

    async def test_flat_conversation(self):
        channel = MagicMock(id=100, send=AsyncMock())
        channel.history.return_value.__aiter__.return_value = []
        msg = NS(id=500, author=NS(bot=False), webhook_id=None, guild=NS(), channel=channel, reply=AsyncMock())
        with patch.object(m.duo_chat, "WAIT", 0.001):
            for phrase, kind in (("레레야 플랫은 뭐해?", "flat"), ("레레야 노래 틀어줘", "music"),
                                 ("레레야 플랫아", "both"), ("플랫아 레레야!", "both"),
                                 ("플랫아 레레는 뭐해?", "rere")):
                msg.content = phrase
                msg.id += 1
                await m.on_chat_rere_request(msg)
                line = m.duo_chat.SOLO[kind] if kind == "rere" else m.duo_chat.DIALOGUES[kind][0]
                if kind == "music":
                    msg.reply.assert_awaited_once_with(line, mention_author=False)
                    channel.send.assert_awaited_once_with(m.duo_chat.MISSING_PEER[kind])
                else:
                    msg.reply.assert_not_awaited()
                    expected = [line] + ([m.duo_chat.MISSING_PEER[kind]] if kind == "flat" else [])
                    self.assertEqual([c.args[0] for c in channel.send.await_args_list], expected)
                msg.reply.reset_mock()
                channel.send.reset_mock()

    async def test_shouted_name(self):
        send = AsyncMock()
        msg = NS(id=600, author=NS(bot=False), webhook_id=None, guild=NS(), channel=NS(id=100, send=send), reply=send)
        for suffix, apologizes in (("!!", False), ("!!!", True), ("!！！", True), ("!!!!!!!!!", True), ("!!! 사랑해", False)):
            msg.id += 1
            msg.content = "레레야" + suffix
            await m.on_chat_rere_request(msg)
            self.assertEqual(send.await_args.args[0] == "앗, 죄송해요!! T^T", apologizes)
            send.reset_mock()

    async def test_play_suggestions(self):
        send = AsyncMock()
        msg = NS(author=NS(bot=False), webhook_id=None, guild=NS(), channel=NS(id=11, send=send))
        previous = None
        for phrase in ("심심해", "나 심심해", "나 진짜 너무 심심하다", "놀자", "나랑 놀아 줘", "같이 놀자"):
            msg.content = f"레레야 {phrase}!"
            with patch.object(m.random, "choice", side_effect=lambda lines: lines[-1]) as choose:
                await m.on_chat_rere_request(msg)
                choose.assert_called_once()
                send.assert_awaited_once()
                line = send.await_args.args[0]
                self.assertIn(line, m.RERE_CHAT_REPLIES["심심해"])
                self.assertNotEqual(line, previous)
                previous = line
            send.reset_mock()
        msg.content = "레레야 안 심심해"
        await m.on_chat_rere_request(msg)
        send.assert_not_awaited()

    async def test_short_replies(self):
        send = AsyncMock()
        msg = NS(author=NS(bot=False), webhook_id=None, guild=NS(), channel=NS(id=11, send=send))
        for phrase in ("사랑해", "바보", "배고파", "잘 자", "안녕", "고마워", "보고 싶었어", "졸려", "수고했어"):
            msg.content = f"레레야, {phrase}!"
            await m.on_chat_rere_request(msg)
            send.assert_awaited_once()
            self.assertIn(send.await_args.args[0], m.RERE_CHAT_REPLIES[phrase.replace(" ", "")])
            send.reset_mock()
        msg.id = 700
        msg.channel.id = 100
        msg.reply = AsyncMock()
        msg.content = "레레야 뭐 해?"
        with patch.object(m.random, "choice", side_effect=lambda lines: lines[-1]) as choose:
            await m.on_chat_rere_request(msg)
            choose.assert_called_once_with(m.RERE_CHAT_REPLIES["뭐해"])
            msg.reply.assert_not_awaited()
            send.assert_awaited_once_with(m.RERE_CHAT_REPLIES["뭐해"][-1])
        send.reset_mock()
        msg.content = "레레야 안녕, 잘자 중에 골라줘"
        with patch.object(m, "send_chat_response", new_callable=AsyncMock) as reply:
            await m.on_chat_rere_request(msg)
            reply.assert_awaited_once()
            send.assert_not_awaited()


class RegistryTests(unittest.IsolatedAsyncioTestCase):
    async def test_pulp_via_rename(self):
        r = self.registry
        sid = m.SORTED_TABLE_SPREADSHEET_ID
        old, new = f"{sid}|비아(심층)", f"{sid}|비아"
        r._configured_sheets = [m.RegisteredSpreadsheet(sid, "펄프", ["비아"])]
        r._catalog_retry_at = float("inf")
        await r._write_character_selections({"1": [old, "other|비아"], "2": [new, old]})
        self.assertEqual(await r.get_user_character_selection(1), [new, "other|비아"])
        self.assertEqual(await r.get_user_character_selection(2), [new])
        self.assertEqual(await r.resolve_character_reference(old), (sid, "비아"))
        self.assertEqual(r.character_emote_key(sid, "비아", []), "C_Via")
        self.assertEqual(r.character_emote_key(sid, "비아", [{"values": [["custom"]]}]), "custom")
        r._configured_sheets[0].tabs.append("비아(심층)")
        self.assertEqual(await r.get_user_character_selection(1), [old, "other|비아"])

    async def test_sheet_specific_emote_defaults(self):
        r = self.registry
        pulp = m.SORTED_TABLE_SPREADSHEET_ID
        self.assertEqual(r.character_emote_key(pulp, "얀", []), "C_Jan")
        self.assertEqual(r.character_emote_key(pulp, "얀", [{"values": [["Override"]]}]), "Override")
        self.assertEqual(r.character_emote_key(pulp, "비아(심층)", [{"values": [["e"]]}]), "C_Via")
        self.assertEqual(r.character_emote_key(m.PRECONFIGURED_SPREADSHEETS[3][0], "아이린", [{"values": [["40"]]}]), "Irene")
        self.assertEqual(r.character_emote_key(m.TRACKING_SPREADSHEET_ID, "딜리아", []), "T_Delia")
        r._get_skill_data = AsyncMock(return_value=NS(emote_key="C_Jan"))
        self.assertEqual(await r.get_character_emote_name("얀", True), "C_P_Jan")
        self.assertEqual(await r.get_character_emote_name("얀", False), "C_N_Jan")

    async def test_preload_only_a1(self):
        registry = self.registry
        registry._configured_sheets = [m.RegisteredSpreadsheet("sheet", "test", ["얀", "로라"])]
        registry._get_json = AsyncMock(return_value={"valueRanges": [{"values": [["C_Yan"]]}, {}]})
        await registry.preload_emote_keys()
        await registry.preload_emote_keys()
        registry._get_json.assert_awaited_once()
        self.assertEqual(registry._get_json.await_args.args[1][:-1], [("ranges", "'얀'!A1"), ("ranges", "'로라'!A1")])
        self.assertEqual(registry.emote_keys, {("sheet", "얀"): "C_Yan", ("sheet", "로라"): None})

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        with patch.dict(m.os.environ, BOT_DATA_DIR=directory.name):
            self.registry = m.SheetRegistry()
        self.registry.api_key = "test"
        self.registry.get_character_tab_choices = AsyncMock(return_value=[("two|new", "new")])
        self.registry.schedule_character_avatar_refresh = MagicMock()

    async def test_new_file_preserves_existing_users(self):
        registry = self.registry
        await registry.add_user_character_selections(1, "two", ["two|new"])
        await registry.add_user_character_selections(2, "two", ["two|new"])
        await registry.clear_user_character_selections(1)
        self.assertEqual(await registry.get_user_character_selection(2), ["two|new"])

    async def test_read_failure_cannot_overwrite_registrations(self):
        registry = self.registry
        original = json.dumps({"1": ["one|old"]})
        registry.selections_path.write_text(original, encoding="utf-8")
        with patch.object(Path, "read_text", side_effect=OSError("unavailable")):
            with self.assertRaises(m.SheetError):
                await registry.add_user_character_selections(2, "two", ["two|new"])
        self.assertEqual(registry.selections_path.read_text(encoding="utf-8"), original)
        for bad in (b"{", b"[]", b'{"1": 42}', b'{"1": [false]}', b"\xff"):
            with self.subTest(bad=bad):
                registry.selections_path.write_bytes(bad)
                with self.assertRaises(m.SheetError):
                    await registry.add_user_character_selections(2, "two", ["two|new"])
                self.assertEqual(registry.selections_path.read_bytes(), bad)
        registry.schedule_character_avatar_refresh.assert_not_called()

    async def test_partial_catalog_retries_only_missing_sheets(self):
        registry = self.registry
        sheets = [m.RegisteredSpreadsheet(key, name, []) for key, name in m.PRECONFIGURED_SPREADSHEETS]
        registry._read_spreadsheet_metadata = AsyncMock(side_effect=[
            sheets[0], OSError("simulated"), *sheets[2:], sheets[1]
        ])
        first = await registry.get_available_sheets()
        self.assertEqual(first, [sheets[0], *sheets[2:]])
        self.assertEqual(await registry.get_available_sheets(), first)
        registry._catalog_retry_at = 0
        self.assertEqual(await registry.get_available_sheets(), sheets)
        self.assertEqual(registry._read_spreadsheet_metadata.await_count, len(sheets) + 1)
        self.assertEqual(registry._read_spreadsheet_metadata.await_args.args, (sheets[1].spreadsheet_id,))

    async def test_pulp_skill_ranges_and_consumers(self):
        registry = self.registry
        registry.resolve_character_reference = AsyncMock(return_value=(m.SORTED_TABLE_SPREADSHEET_ID, "얀"))
        def row(left, right):
            cells = [""] * 26
            cells[1], cells[5], cells[10] = left
            cells[14], cells[18], cells[23] = right
            return cells

        rows = [
            row(("재력", 0, 32), ("크툴루 신화", 0, 31)),
            row(("자료 조사", 20, 55), ("오컬트", 5, 29)),
            row(("근접전:도검", 20, 20), ("인류학", 1, 60)),
            row(("사격:라/산", 25, 25), ("비밀 지식 (선택)", 1, 1)),
            row(("", "", ""), ("회계", 5, 35)),
            row(("관찰력", 25, 77), ("", "", ""))[:11],
        ]
        extra = [row(("초능력", 0, 0), ("예지", 0, 12))]
        registry._get_json = AsyncMock(return_value={"valueRanges": [
            {}, {"values": [["민첩", "", "", 90]]}, {}, {"values": rows}, {"values": extra}, {}
        ]})
        data = await registry._get_skill_data("얀")
        params = registry._get_json.await_args.args[1]
        self.assertIn(("ranges", "'얀'!B30:AA75"), params)
        self.assertIn(("ranges", "'얀'!B77:AA81"), params)
        self.assertEqual(data.invested_points, {
            "재력": 32, "크툴루 신화": 31, "자료 조사": 35, "오컬트": 24,
            "인류학": 59, "관찰력": 52, "회계": 30, "예지": 12,
        })
        self.assertEqual(await registry.get_skill_value("얀", "인류학"), 60)
        skills = await registry.get_skills("얀")
        self.assertEqual(skills[0], "민첩")
        self.assertNotIn("초능력", skills)
        self.assertNotIn("비밀 지식 (선택)", skills)
        for query, name in (("크툴루신화", "크툴루 신화"), ("자료조사", "자료 조사"), ("오 컬트", "오컬트")):
            with patch.object(m, "registry", registry):
                choices = await m.skill_autocomplete(NS(namespace=NS(character="얀")), query)
            self.assertEqual([item.value for item in choices], [name])
        for role in ("기자", "해커"):
            player = mafia.Player(1, "얀", role, skill_values=data.values)
            self.assertEqual(mafia.Game(1, 1).success_rate(player), 83)
        with patch.object(m, "registry", registry), patch.object(m.random, "random", return_value=0.9), \
                patch.object(m.random, "randrange", return_value=1), patch.object(m, "weighted_choice", return_value="오컬트") as pick, \
                patch.object(m, "send_response", AsyncMock()):
            await m.observe.callback(NS(response=NS(defer=AsyncMock())), "얀")
        self.assertEqual(set(dict(pick.call_args.args[0])), set(data.invested_points))

    def test_standard_mythos_and_anthropology(self):
        ranges = [{}, {}, {}, {}, {"values": [
            ["크툴루 신화", "", "", "", "", "", "15"], ["인류학"] + [""] * 8 + ["40"],
        ]}]
        self.assertEqual(m.SheetRegistry._parse_skill_values(ranges), {"크툴루 신화": 15, "인류학": 40})
        self.assertEqual(m.SheetRegistry._parse_invested_points(ranges), {"크툴루 신화": 15})

    async def test_avatar_download_uses_seekable_temporary_file(self):
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as archive:
            archive.writestr("xl/workbook.xml", "<workbook/>")
        async def chunks(size):
            yield payload.getvalue()[:30]
            yield payload.getvalue()[30:]
        response = MagicMock()
        response.content.iter_chunked = chunks
        session = MagicMock()
        session.get.return_value.__aenter__.return_value = response
        self.registry._get_session = AsyncMock(return_value=session)
        with patch.object(m, "extract_spreadsheet_avatar_images", wraps=m.extract_spreadsheet_avatar_images) as extract:
            await self.registry._refresh_character_avatars("one", {"얀"})
        extract.assert_called_once()
        self.assertTrue(extract.call_args.args[0].closed)
        response.read.assert_not_called()

    def test_chat_choice_punctuation(self):
        for query in ("골라줘 사랑, 우정!", "사랑 vs. 우정 선택해줘", "사랑이랑 우정 중에 뭐가 좋아? 골라줘"):
            self.assertEqual(m.parse_chat_choice_request(query), ["사랑", "우정"])


class CombatStartupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.addCleanup(m.combat_sessions.clear)
        self.interaction = NS(
            channel_id=44, guild_id=1, user=NS(id=1),
            response=NS(send_message=AsyncMock(return_value=None), defer=AsyncMock(), is_done=lambda: True),
            original_response=AsyncMock(), delete_original_response=AsyncMock(), followup=NS(send=AsyncMock()),
        )

    async def test_retry_after_failed_lobby_send_or_fetch(self):
        interaction = self.interaction
        interaction.response.send_message.side_effect = OSError()
        self.assertFalse(await m.start_combat(interaction))
        self.assertNotIn(44, m.combat_sessions)
        interaction.response.send_message.side_effect = None
        interaction.original_response.side_effect = OSError()
        self.assertFalse(await m.start_combat(interaction))
        self.assertNotIn(44, m.combat_sessions)
        interaction.delete_original_response.assert_awaited_once()
        interaction.original_response.side_effect = None
        self.assertTrue(await m.start_combat(interaction))
        self.assertFalse(await m.start_combat(interaction))

    async def test_retry_after_first_panel_failure(self):
        players = [m.CombatParticipant(i, name, name, name) for i, name in enumerate(("얀", "로라"), 1)]
        session = m.CombatSession(1, 44, 1, players, message=NS(edit=AsyncMock()))
        m.combat_sessions[44] = session
        with (
            patch.object(m.registry, "refresh_character_avatars", AsyncMock()),
            patch.object(m.registry, "get_combat_magic_points", AsyncMock(return_value=10)),
            patch.object(m.registry, "get_skill_value", AsyncMock(return_value=60)),
            patch.object(m, "combat_skill_value", AsyncMock(side_effect=lambda p, skill: 60 + p.user_id)),
            patch.object(m, "combat_weapons", AsyncMock(return_value=[])),
            patch.object(m, "repost_combat_turn", AsyncMock(side_effect=OSError())) as panel,
        ):
            await m.CombatLobbyView(session).start_button.callback(self.interaction)
        panel.assert_awaited_once()
        self.assertNotIn(44, m.combat_sessions)
        self.assertTrue(await m.start_combat(self.interaction))
