"""Short paired replies. Keep this file identical in both independent deployments."""
import asyncio
import random
import re
from collections import deque

import discord
import aiohttp

RERE = 1354795288120004684
FLAT = 1585737653830025312
MENTION_REACTIONS = {
    RERE: ("레레", 0.20, ("👀", "😊", "👋", "✨"), (60, 20, 10, 10)),
    FLAT: ("플랫", 0.05, ("👀", "👍", "🫡"), (70, 20, 10)),
}
RERE_CALL = re.compile(r"^레레야?(?=$|[\s,，.!?！？~…])")
DIRECT_CALL = re.compile(r"^(?:/|(?:레레야?|플랫아|플랫)(?=$|[\s,，.!?！？~…:])|<@!?(?:%d|%d)>)" % (RERE, FLAT))


async def react_to_name(msg, own_id):
    name, chance, emojis, weights = MENTION_REACTIONS[own_id]
    if name not in msg.content or DIRECT_CALL.match(msg.content.lstrip()):
        return
    if msg.type not in (discord.MessageType.default, discord.MessageType.reply) or random.random() >= chance:
        return
    try:
        await msg.add_reaction(random.choices(emojis, weights=weights)[0])
    except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError):
        pass  # A missing permission or deleted message needs no chat notification.


LAUGH = "플랫한테 웃는 법을 가르쳐 주고 있었어요! 아직 멀었어요!"
BUSY_LINES = (
    "여러분을 관찰하고 있었어요!",
    "주사위에 있는 점을 세고 있었어요! 어라, 어디까지 셌더라…?",
    "해물크림파스타 만드는 법을 공부하고 있었어요!",
    LAUGH,
    "오늘은 누가 레레를 제일 먼저 부르나 기다리고 있었어요!",
    "방금 주사위를 굴렸는데요… 책상 밑으로 들어갔어요!",
    "간식 고르고 있었어요! 레레 대신 드셔 주실래요?",
    "플랫 흉내를 내고 있었어요! …보시다시피 근무 중입니다.",
)
WAIT = 2.0
DIALOGUES = {
    "sorry": ("앗, 죄송해요!! T^T", "레레 선배의 잘못이 아닙니다."),
    "flat": ("플랫! 뭐 하고 있어요?", "근무 중입니다."),
    "rere": ("레레 선배, 찾으십니다.", "네! 레레 대기하고 있어요!"),
    "music": ("플랫! 부탁해요!", "알겠습니다."),
    "both": ("네~!", "네."),
    "busy": (LAUGH, "그만 가르쳐 주셔도 됩니다."),
}


MISSING_PEER = {
    "flat": "플랫이 대답이 없네요…! 잠깐 자리를 비웠나 봐요!",
    "rere": "레레 선배께서 응답이 없으시군요. 제가 대신 대기하겠습니다.",
    "music": "앗, 플랫이 부재중이네요! 그럼 레레가 불러드릴게요! 빰빠밤~♪",
}
SOLO = {
    "sorry": "레레 선배는 현재 부재중입니다. 무슨 일이십니까?",
    "flat": "저를 찾으셨습니까? 근무 중입니다.",
    "rere": "저요? 레레 대기하고 있어요!",
    "music": "제가 대신 재생하겠습니다.",
    "both": "네, 플랫입니다.",
    "busy": "레레 선배는 잠시 자리를 비우신 듯합니다.",
}


def identify(text):
    text = text.strip()
    if re.fullmatch(r"(?:레레야?[\s,，.!?！？~…]+플랫아|플랫아[\s,，.!?！？~…]+레레야?)[.!?！？~…]*", text):
        return "both"
    if re.fullmatch(r"(?:플랫아|플랫)[\s,，.!?！？~…]+레레(?:는)?\s*뭐\s*(?:해|하고\s*있어)[.!?！？~…]*", text):
        return "rere"
    prefix = RERE_CALL.match(text)
    if not prefix:
        return None
    tail = text[prefix.end():]
    key = "".join(tail.strip(" \t\r\n,，.!?！？~…").split())
    if not key and tail.count("!") + tail.count("！") >= 3:
        return "sorry"
    if key == "뭐해":
        return "busy"
    if key in ("플랫뭐해", "플랫은뭐해", "플랫뭐하고있어", "플랫은뭐하고있어"):
        return "flat"
    if re.fullmatch(r"(?:노래|음악|브금)(?:좀)?틀어줘", key):
        return "music"
    return None

class Dialogue:
    def __init__(self, own_id):
        self.own_id = own_id
        self.peer = RERE if own_id == FLAT else FLAT
        self.pending = {}
        self.early = {}
        self.seen = deque(maxlen=512)
        self.expected = {}
        self.consumed = deque(maxlen=512)

    def match_plain(self, msg):
        # A plain line can satisfy only one matching request in its own channel.
        if msg.id in self.consumed:
            return
        for key, lines in self.expected.items():
            future = self.pending[key]
            if (msg.channel.id == key[0] and msg.id > key[1]
                    and not future.done() and msg.content in lines):
                self.consumed.append(msg.id)
                future.set_result(msg.content)
                return

    def observe(self, msg):
        if getattr(msg.author, "id", None) != self.peer or msg.webhook_id is not None:
            return
        ref = getattr(msg, "reference", None)
        if not ref and self.expected:
            self.match_plain(msg)
            return
        if ref:
            key = (msg.channel.id, ref.message_id)
            waiting = self.pending.get(key)
            if waiting and not waiting.done():
                waiting.set_result(msg.content)
            elif key not in self.seen:
                if len(self.early) >= 64:
                    self.early.pop(next(iter(self.early)))
                self.early[key] = msg.content[:160]

    async def wait(self, msg, future):
        try:
            return await asyncio.wait_for(asyncio.shield(future), WAIT)
        except asyncio.TimeoutError:
            # Check for a missed gateway event before giving a solo reply.
            try:
                async for reply in msg.channel.history(limit=25, after=msg, oldest_first=True):
                    self.observe(reply)
                    if future.done():
                        break
            except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError):
                pass
        return future.result() if future.done() else None

    async def handle(self, msg, *, pick_busy=None, play=None):
        if msg.webhook_id is not None or msg.guild is None:
            return True
        if msg.author.bot:
            self.observe(msg)
            return True
        kind = identify(msg.content)
        if not kind:
            return False
        key = (msg.channel.id, msg.id)
        if key in self.seen:
            return True
        self.seen.append(key)
        first, second = DIALOGUES[kind]
        leads = self.own_id == (FLAT if kind == "rere" else RERE)
        future = asyncio.get_running_loop().create_future()
        self.pending[key] = future
        if kind != "music" and (not leads or kind in MISSING_PEER):
            self.expected[key] = BUSY_LINES if kind == "busy" else (second if leads else first,)
        if key in self.early:
            future.set_result(self.early.pop(key))
        async def send(text):
            if kind == "music":
                await msg.reply(text, mention_author=False)
            else:
                await msg.channel.send(text)

        try:
            if leads:
                line = pick_busy() if kind == "busy" else first
                await send(line)
                if kind in MISSING_PEER and await self.wait(msg, future) is None:
                    await msg.channel.send(MISSING_PEER[kind])
            else:
                answer = await self.wait(msg, future)
                if answer is not None and answer != first:
                    return True
                if kind == "sorry" and answer == first and random.random() >= 0.30:
                    return True
                await send(SOLO[kind] if answer is None else second)
                if kind == "music":
                    await play(msg, "play")
        finally:
            self.expected.pop(key, None)
            self.pending.pop(key, None)
        return True
