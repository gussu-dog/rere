"""Fallback when discord.py cannot resume a gateway connection itself."""
import asyncio
import os
import sys
import time

import aiohttp
import discord


def transient(error):
    if isinstance(error, discord.HTTPException):
        return error.status in (408, 429) or 500 <= error.status < 600
    if isinstance(error, discord.ConnectionClosed):
        return error.code not in (4004, 4010, 4011, 4012, 4013, 4014)
    if isinstance(error, AttributeError):
        # discord.py may try to resume before the first websocket exists.
        return (getattr(error, "name", None) == "sequence" and
                getattr(error, "obj", False) is None)
    return isinstance(error, (ConnectionError, TimeoutError, aiohttp.ClientError, discord.GatewayNotFound))


async def run(bot, token) -> int | None:
    delay = int(os.environ.pop("RERE_RETRY_DELAY", "10"))
    logged_in = False
    while True:
        started = time.monotonic()
        try:
            if not logged_in:
                await bot.login(token)
                logged_in = True
            await bot.connect(reconnect=True)
            return None  # intentional shutdown
        except Exception as exc:
            if not transient(exc):
                raise
            if time.monotonic() - started >= 300:
                delay = 10
            print(f"Discord connection failed ({type(exc).__name__}). Retrying in {delay}s.", flush=True)
            # A closed HTTP session cannot be reused. Leave the async context
            # before replacing the process so all clients and tasks are closed.
            if not logged_in or bot.is_closed():
                return delay
            await asyncio.sleep(delay)
            if bot.is_closed():
                return None
            delay = min(300, delay * 2)


def restart(delay):
    time.sleep(delay)
    os.environ["RERE_RETRY_DELAY"] = str(min(300, delay * 2))
    os.execv(sys.executable, [sys.executable, *sys.argv])
