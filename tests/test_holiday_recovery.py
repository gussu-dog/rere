import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import discord
import holiday_greetings as holidays
import recovery


class HolidayTests(unittest.IsolatedAsyncioTestCase):
    def test_each_holiday_rotates_three_distinct_lines(self):
        for options in (*holidays.SOLAR.values(), *holidays.LUNAR.values()):
            lines = [holidays.yearly_line(options, year).replace(str(year), "{year}")
                     for year in range(2027, 2031)]
            self.assertEqual(len(set(lines[:3])), 3)
            self.assertEqual(lines[0], lines[3])
            self.assertNotEqual(lines[2], lines[3])

    def test_dates(self):
        for day, name in [
            ("2027-01-01", "2027년"), ("2027-02-14", "밸런타인데이"),
            ("2027-05-05", "어린이날"), ("2027-10-31", "할로윈"),
            ("2027-12-25", "크리스마스"), ("2026-02-17", "설날"),
            ("2027-02-07", "설날"), ("2026-09-25", "추석"), ("2027-09-15", "추석"),
        ]:
            self.assertIn(name, holidays.greeting(date.fromisoformat(day)))
        self.assertFalse(holidays.greeting(date(2027, 2, 17)))
        self.assertEqual(holidays.greeting(date(2010, 2, 14)).count("\n"), 1)

    async def test_retry_then_reconnect(self):
        bot = Mock()
        channel = bot.get_guild.return_value.get_channel.return_value
        channel.send = AsyncMock(side_effect=[TimeoutError(), Mock(), Mock()])
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "last.txt"
            day = date(2027, 1, 1)
            with self.assertRaises(TimeoutError):
                await holidays.deliver(bot, marker, day)
            self.assertFalse(marker.exists())
            await holidays.deliver(bot, marker, day)
            await holidays.deliver(bot, marker, day)
            self.assertEqual(channel.send.await_count, 2)
            first, retry = channel.send.await_args_list
            self.assertEqual(first.args, retry.args)
            self.assertEqual(first.kwargs["nonce"], retry.kwargs["nonce"])
            self.assertEqual(retry.kwargs["allowed_mentions"].to_dict()["parse"], [])
            await holidays.deliver(bot, marker, date(2027, 2, 7))
            self.assertEqual(channel.send.await_count, 3)
            bot.get_guild.assert_called_with(673078674450415616)
            bot.get_guild.return_value.get_channel.assert_called_with(673078674450415620)


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = Mock(login=AsyncMock(), connect=AsyncMock(), is_closed=Mock(return_value=False))
        self.sleep = self.enterContext(patch.object(recovery.asyncio, "sleep", new_callable=AsyncMock))

    async def test_missing_websocket(self):
        try:
            getattr(None, "sequence")
        except AttributeError as exc:
            self.bot.connect.side_effect = [exc, *[TimeoutError() for _ in range(6)], None]
        self.assertIsNone(await recovery.run(self.bot, "test"))
        self.bot.login.assert_awaited_once_with("test")
        self.assertEqual([c.args[0] for c in self.sleep.await_args_list], [10, 20, 40, 80, 160, 300, 300])

    async def test_bad_credentials_and_unrelated_errors(self):
        self.bot.login.side_effect = discord.LoginFailure("invalid")
        with self.assertRaises(discord.LoginFailure):
            await recovery.run(self.bot, "test")
        self.bot.login.side_effect = None
        self.bot.connect.side_effect = AttributeError("unknown")
        with self.assertRaises(AttributeError):
            await recovery.run(self.bot, "test")
        self.sleep.assert_not_awaited()

    async def test_login_network_failure_requests_clean_restart(self):
        self.bot.login.side_effect = TimeoutError()
        self.assertEqual(await recovery.run(self.bot, "test"), 10)
        self.bot.connect.assert_not_awaited()
        with patch.object(recovery.os, "execv") as execute, patch.object(recovery.time, "sleep"), \
                patch.dict(recovery.os.environ, {}):
            recovery.restart(10)
            execute.assert_called_once()
            self.assertEqual(recovery.os.environ["RERE_RETRY_DELAY"], "20")
