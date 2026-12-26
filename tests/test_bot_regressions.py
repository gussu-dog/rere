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


class RereChatTests(unittest.IsolatedAsyncioTestCase):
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
                msg.reply.assert_awaited_once_with(line, mention_author=False)
                if kind in ("music", "flat"):
                    channel.send.assert_awaited_once_with(m.duo_chat.MISSING_PEER[kind])
                else:
                    channel.send.assert_not_awaited()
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
        msg = NS(author=NS(bot=False), webhook_id=None, guild=NS(), channel=NS(send=send))
        for phrase in ("심심해", "나 심심해", "나 진짜 너무 심심하다", "놀자", "나랑 놀아 줘", "같이 놀자"):
            msg.content = f"레레야 {phrase}!"
            with patch.object(m.random, "choice", side_effect=lambda lines: lines[-1]) as choose:
                await m.on_chat_rere_request(msg)
                choose.assert_called_once_with(m.RERE_CHAT_REPLIES["심심해"])
                send.assert_awaited_once_with(m.RERE_CHAT_REPLIES["심심해"][-1])
            send.reset_mock()
        msg.content = "레레야 안 심심해"
        await m.on_chat_rere_request(msg)
        send.assert_not_awaited()

    async def test_short_replies(self):
        send = AsyncMock()
        msg = NS(author=NS(bot=False), webhook_id=None, guild=NS(), channel=NS(send=send))
        for phrase in ("사랑해", "바보", "배고파", "잘 자", "안녕", "고마워"):
            msg.content = f"레레야, {phrase}!"
            await m.on_chat_rere_request(msg)
            send.assert_awaited_once_with(m.RERE_CHAT_REPLIES[phrase.replace(" ", "")][0])
            send.reset_mock()
        msg.id = 700
        msg.channel.id = 100
        msg.reply = AsyncMock()
        msg.content = "레레야 뭐 해?"
        with patch.object(m.random, "choice", side_effect=lambda lines: lines[-1]) as choose:
            await m.on_chat_rere_request(msg)
            choose.assert_called_once_with(m.RERE_CHAT_REPLIES["뭐해"])
            msg.reply.assert_awaited_once_with(m.RERE_CHAT_REPLIES["뭐해"][-1], mention_author=False)
        send.reset_mock()
        msg.content = "레레야 안녕, 잘자 중에 골라줘"
        with patch.object(m, "send_chat_response", new_callable=AsyncMock) as reply:
            await m.on_chat_rere_request(msg)
            reply.assert_awaited_once()
            send.assert_not_awaited()


class RegistryTests(unittest.IsolatedAsyncioTestCase):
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
