"""Read the other bot's Discord presence without a monitoring channel."""
import logging
import time

import discord
from discord.ext import tasks

from duo_chat import RERE, FLAT

GUILD = 673078674450415616
OWNER = 279666073513754635
INTERVAL = 10 * 60
MESSAGES = {
    RERE: (
        "플랫이 계속 오프라인이에요…! 플랫 서버를 한번 확인해 주실래요?",
        "플랫이 돌아왔어요! 레레가 확인했어요!",
    ),
    FLAT: (
        "레레 선배가 계속 오프라인으로 표시됩니다. 서버 상태를 확인해 주십시오.",
        "레레 선배의 접속을 확인했습니다.",
    ),
}
log = logging.getLogger(__name__)


class Monitor:
    def __init__(self, bot, own_id):
        self.bot = bot
        self.own_id = own_id
        self.peer_id = FLAT if own_id == RERE else RERE
        self.misses = 0
        self.alerted = False
        self.socket = None
        self.last_tick = None

    def configure(self, intents):
        flags = self.bot.application_flags
        intents.presences = bool(flags.gateway_presence or flags.gateway_presence_limited)
        if not intents.presences:
            log.warning("Peer monitoring disabled: enable Presence Intent and restart.")

    def start(self):
        if self.bot.intents.presences and not self.poll.is_running():
            self.poll.start()

    @tasks.loop(seconds=INTERVAL)
    async def poll(self):
        try:
            await self.check()
        except Exception as exc:
            # A failed query or DM is not proof that the peer is offline.
            self.misses = 0
            log.warning("Peer check or DM failed (%s)", type(exc).__name__)

    async def check(self):
        bot = self.bot
        ws = bot.ws
        guild = bot.get_guild(GUILD)
        now = time.monotonic()
        elapsed = now - self.last_tick if self.last_tick is not None else None
        self.last_tick = now
        if ws is not self.socket or elapsed is None or elapsed > INTERVAL * 1.5:
            self.socket = ws
            self.misses = 0
            return  # allow three full intervals after startup or reconnect
        if elapsed < INTERVAL * 0.9:
            return  # ignore catch-up ticks after a suspended event loop
        if (not bot.is_ready() or not ws or not ws.open or not guild or guild.unavailable
                or bot.user.id != self.own_id or bot.application.owner.id != OWNER):
            self.misses = 0
            return
        members = await guild.query_members(user_ids=[self.peer_id], presences=True, cache=False)
        peer = next((member for member in members if member.id == self.peer_id), None)
        if peer is None or bot.ws is not ws or not ws.open:
            self.misses = 0
            return
        if peer.status == discord.Status.offline:
            self.misses += 1
            if self.misses >= 3 and not self.alerted:
                await bot.application.owner.send(MESSAGES[self.own_id][0])
                self.alerted = True
        else:
            self.misses = 0
            if self.alerted:
                await bot.application.owner.send(MESSAGES[self.own_id][1])
                self.alerted = False
