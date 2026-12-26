"""Use a short-lived Discord reaction to invite the real Flat to reply."""
from __future__ import annotations

import asyncio
import hashlib
import secrets
import logging

import aiohttp
import discord

FLAT_ID = 1585737653830025312


def roster_button(owners):
    """Unordered, per-panel attendance tags. No character or role mapping."""
    ids = set(owners)
    if not 1 <= len(ids) <= 8 or not all(ids):
        return None
    salt = secrets.token_hex(6)
    tags = sorted(hashlib.blake2s(f"{salt}:{uid}".encode(), digest_size=5).hexdigest() for uid in ids)
    return "flat1:" + salt + "".join(tags)


RERE_ID = 1354795288120004684
CHEER = "💪"
FORTUNE = "🔮"
CHOICE = "🐈"
RETRY_PROMPT = "같은 선택지로 다시 고를 수 있어요."
CHOICE_LINE = "레레 선배 대신 제가 말씀드리겠습니다. 선택지 전부 아닌 것 같다는 느낌이군요. 다시 고르시려면 ‘다시하기’를 눌러주십시오."
WAIT_SECONDS = 2.0
_ERRORS = (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError)
log = logging.getLogger(__name__)


def is_flat_reply(reply, request, lines):
    return (
        reply.author.id == FLAT_ID and reply.author.bot and reply.webhook_id is None
        and reply.guild is not None and reply.guild.id == request.guild.id
        and reply.channel.id == request.channel.id
        and reply.reference is not None and reply.reference.message_id == request.id
        and reply.content in lines
    )


async def request_flat(bot, message, emoji, lines):
    """Install the observer before signalling, including for very fast replies."""
    if not message.guild or not bot.user or bot.user.id != RERE_ID:
        return False

    def matches(reply):
        return is_flat_reply(reply, message, lines)

    answered = asyncio.Event()

    async def observe(reply):
        if matches(reply):
            answered.set()

    bot.add_listener(observe, "on_message")
    signalled = False
    try:
        await message.add_reaction(emoji)
        signalled = True
        try:
            await asyncio.wait_for(answered.wait(), WAIT_SECONDS)
        except asyncio.TimeoutError:
            # Recover a delivered reply even if a gateway event went missing.
            async for reply in message.channel.history(limit=25, after=message, oldest_first=False):
                if matches(reply):
                    answered.set()
                    break
    except _ERRORS as exc:
        log.info("Flat signal unavailable (%s)", type(exc).__name__)
    finally:
        if signalled:
            try:
                await message.remove_reaction(emoji, bot.user)
            except _ERRORS:
                pass
        bot.remove_listener(observe, "on_message")
    return answered.is_set()
