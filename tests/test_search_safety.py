import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord.ext import commands

import forum_search as forums
import image_gallery as gallery


class SearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        self.guild = MagicMock(spec=discord.Guild)
        self.guild.id = 1
        self.guild.text_channels = []
        self.guild.forums = []
        self.guild.get_member.return_value = None
        self.channel = MagicMock(spec=discord.ForumChannel)
        self.channel.id = 2
        self.channel.guild = self.guild
        self.channel.name = "공개 게시판"
        self.channel.permissions_for.return_value = discord.Permissions(view_channel=True, read_message_history=True)
        self.channel.category = None
        self.channel.overwrites = {}
        self.channel.available_tags = []
        self.guild.get_channel.return_value = self.channel
        self.interaction = NS(
            guild=self.guild, user=MagicMock(spec=discord.Member), response=NS(defer=AsyncMock(), send_message=AsyncMock()),
            channel=NS(send=AsyncMock()), edit_original_response=AsyncMock(), delete_original_response=AsyncMock(),
        )

    def test_explicit_denials_and_allows(self):
        image = NS(parent_id=2)
        for field in ("read_message_history", "view_channel"):
            for allowed in (False, True):
                with self.subTest(field=field, allowed=allowed):
                    self.channel.overwrites = {object(): discord.PermissionOverwrite(**{field: allowed})}
                    self.assertEqual(gallery._everyone_can_see(self.guild, image), allowed)
                    self.assertEqual(forums.may_show_results(self.interaction, 2, private=False), allowed)
        self.channel.category = NS(overwrites={object(): discord.PermissionOverwrite(view_channel=False)})
        self.assertFalse(gallery._everyone_can_see(self.guild, image))
        self.channel.permissions_for.return_value = discord.Permissions.none()
        self.assertFalse(forums.may_show_results(self.interaction, 2, private=True))

    async def test_restricted_forum_is_never_posted_publicly(self):
        forums.install(self.bot, self.path)
        search = self.bot.tree.get_command("검색").callback
        self.channel.overwrites = {object(): discord.PermissionOverwrite(view_channel=False)}
        with patch.object(forums, "search_forum", AsyncMock(return_value=([object()], 1, 0))), \
                patch.object(forums, "SearchResultsView") as view:
            view.return_value.load_page_avatars = AsyncMock()
            view.return_value.render.return_value = ("검색 결과", [])
            await search(self.interaction, self.channel, query="찾기")
            self.interaction.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
            self.interaction.channel.send.assert_not_awaited()
            self.assertEqual(self.interaction.edit_original_response.await_args.kwargs["content"], "검색 결과")
            self.channel.overwrites = {}
            await search(self.interaction, self.channel, query="찾기")
            self.interaction.channel.send.assert_awaited_once()

    def message(self, number):
        return NS(
            id=number, guild=self.guild, channel=self.channel, author=NS(
                id=9, name="author", display_name="author", display_avatar=NS(url="https://example.com/avatar")
            ), content=f"기록{number}", embeds=[], jump_url=f"https://example.com/{number}",
            created_at=datetime.now(timezone.utc), attachments=[],
        )

    async def test_forum_catches_up_after_live_message_and_edit(self):
        store = forums.ForumIndexStore(self.path / "forum.db")
        thread = NS(
            id=100, parent=self.channel, owner_id=9, guild=self.guild, name="글", archived=False,
            applied_tags=[], created_at=None, jump_url="https://example.com/100", last_message_id=100,
        )
        post = forums.post_metadata(thread)
        post.messages = [forums.search_message(self.message(100))]
        store.replace_post(2, post)
        store.finish_index(2, 1, 1, 0)
        thread.last_message_id = 111
        store.upsert_message(2, forums.post_metadata(thread), forums.search_message(self.message(111)))
        store.upsert_post_metadata(2, forums.post_metadata(thread))
        self.assertEqual(store.thread_metadata(2)[100][2], 100)

        async def history(*, after, **kwargs):
            self.assertEqual(after.id, 100)
            for i in range(101, 112):
                yield self.message(i)
        thread.history = history
        with patch.object(forums, "list_forum_threads", AsyncMock(return_value=[thread])):
            await forums.reconcile_forum(self.channel, store)
        self.assertEqual(store.thread_metadata(2)[100][2], 111)
        self.assertEqual(len(forums.search_saved_index(store, 2, "기록108", None)[0]), 1)

    def test_history_insert_failure_does_not_advance_cursor(self):
        store = forums.ForumIndexStore(self.path / "forum.db")
        post = forums.ForumPost(100, "글", "url", 9, "author", "", 0, False, [], 100, [])
        store.replace_post(2, post)
        post.last_message_id = 111
        post.messages = [forums.search_message(self.message(111))]
        post.messages[0].message_id = None
        with self.assertRaises(sqlite3.IntegrityError):
            store.append_history(2, post)
        self.assertEqual(store.thread_metadata(2)[100][2], 100)

    async def test_live_gallery_update_cannot_skip_offline_attachment(self):
        gallery.install(self.bot, self.path)
        store = gallery.ImageIndexStore(self.path / "image-gallery.sqlite3")
        store.save_batch(1, 3, 2, "글", [], 100)
        store.finish_guild_scan(1, 1, 0)
        thread = MagicMock(spec=discord.Thread)
        thread.parent = self.channel
        thread.id, thread.last_message_id = 3, 111
        thread.type = discord.ChannelType.public_thread
        msg = self.message(111)
        msg.channel = thread
        await self.bot.extra_events["on_message"][0](msg)
        self.assertEqual(store.source_cursor(1, 3), 100)

        async def history(*, after, **kwargs):
            self.assertEqual(after.id, 100)
            missed = self.message(108)
            missed.attachments = [NS(id=8, url="https://example.com/img.png", filename="img.png", content_type="image/png")]
            yield missed
            yield msg
        thread.history = history
        with patch.object(gallery, "_image_sources", AsyncMock(return_value=([(thread, self.channel)], 0))):
            await self.bot.tree.get_command("이미지모아보기").callback(self.interaction, NS(id=99, display_name="other"))
        self.assertEqual(store.source_cursor(1, 3), 111)
        self.assertEqual([i.message_id for i in store.query_images(1, 9)], [108])
