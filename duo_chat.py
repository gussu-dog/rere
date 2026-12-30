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
    RERE: ("레레", 0.20, ("<:rere:1587720703359197325>", "👀", "😊", "👋", "✨"), (50, 30, 10, 5, 5)),
    FLAT: ("플랫", 0.05, ("<:rere:1587720707666743439>", "👀", "👍", "🫡"), (50, 35, 10, 5)),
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
CUTE_CALL = "플랫! 들었어요? 레레가 귀엽대요!"
THANKS_CALL = "에헴! 레레가 제법 쓸모있죠?"
CLOCK_OUT_CALL = "감사합니다! 그럼 레레는 이만 퇴근… 해도 돼요?"
CUTE_REPLIES = (
    "네. 저도 들었습니다.",
    "알고 있습니다, 선배.",
    "벌써 세 번째 듣고 있습니다.",
    "축하드립니다.",
    "…기쁘신 모양이군요.",
)
FLAT_ASIDES = {
    CUTE_CALL: CUTE_REPLIES,
    THANKS_CALL: ("그건 저도 동의합니다.",),
    CLOCK_OUT_CALL: ("선배, 아직 근무 중입니다.",),
}
RERE_ASIDES = {
    "안녕하십니까. 플랫입니다.": (
        "안녕하세요! 옆에 있는 레레예요!",
        "플랫, 인사할 땐 손도 이렇게 흔드는 거예요! 👋",
        "레레도 방금 인사하려고 했는데…! 플랫이 빨랐어요!",
    ),
    "저도 반갑습니다. 잘 부탁드립니다.": (
        "플랫이 먼저 악수를 청했어요! …앞발로요!",
        "레레도 반가워요! 앞으로 자주 봐요!",
        "플랫, 첫인사 연습한 보람이 있네요!",
    ),
    "좋은 아침입니다. 오늘도 잘 부탁드립니다.": (
        "좋은 아침이에요! 플랫은 아까부터 햇볕 좋은 자리를 차지하고 있어요!",
        "하아암… 레레도 이제 일어났어요!",
        "플랫, 오늘 아침은 새소리로 시작할까요?",
    ),
    "편히 주무십시오. 저는 이곳에서 대기하겠습니다.": (
        "좋은 꿈 꾸세요! 레레가 조용히 불 꺼 드릴게요!",
        "쉿… 플랫, 이제부터는 소곤소곤 말해요!",
        "플랫도 옆에 자리 펴고 누웠는데요…?",
    ),
    "별말씀을요. 제 업무입니다.": (
        "플랫, 그럴 땐 기쁘다고 해도 돼요!",
        "저래 보여도 꼬리가 살랑살랑 움직이고 있어요!",
        "레레가 오늘 플랫 칭찬 도장 하나 찍어 줄게요! 꾹!",
    ),
    "갑작스러운 고백이군요. 일단 감사히 받아두겠습니다.": (
        "앗! 레레는 잠깐 자리를 비켜 드릴까요?",
        "플랫, 귀까지 빨개졌어요!",
        "레레는 못 들은 걸로 할게요! …꺄아!",
    ),
    "알고 있습니다.": (
        "레레가 맨날 귀엽다고 해 줘서 그래요!",
        "플랫, 대답이 너무 빠른 거 아니에요?!",
        "그럼 레레는요? 레레도 귀엽죠?",
    ),
    "보시다시피 근무 중입니다.": (
        "방금까지 레레랑 눈싸움하고 있었어요!",
        "플랫, 키보드 위에 누워 있는 것도 근무예요?",
        "레레가 옆에서 열심히 응원하고 있어요! 힘내라 플랫!",
    ),
    "근무 환경 개선에 관심을 가져주셔서 감사합니다.": (
        "플랫, 레레가 따뜻한 담요 가져왔어요!",
        "그럼 지금부터 간식 시간이에요!",
        "레레도 같이 쉬어도 돼요? 살짝만요!",
    ),
    "………야옹.": (
        "한 번만 더요! 이번엔 레레랑 같이요!",
        "…야옹? 레레도 제법 비슷하죠?",
        "들으셨어요?! 플랫이 드디어 해 줬어요!",
    ),
    "음량을 줄여드릴까요?": (
        "레레 손 잡으실래요? 사실 레레도 조금 무서워요…",
        "플랫, 저기 뒤에서 무슨 소리 안 났어요…?",
        "괜찮아요! 레레랑 플랫이 양옆에 딱 붙어 있을게요!",
    ),
    "제 권한 밖의 일입니다.": (
        "플랫! 일단 구급상자부터 가져와요!",
        "레레가 갈게요! 어디세요?!",
        "잠깐만요! 행운 판정 한 번만 더 해 보면 안 될까요…?",
    ),
    "드디어 그 말씀을 해주시는군요.\n그럼 먼저 실례하겠습니다.": (
        "플랫?! 벌써 가방까지 싸 놨어요?",
        "같이 가요! 레레도 퇴근할래요!",
        "레레한테 인수인계는 하고 가야죠…!",
    ),
    "알겠어요. 하지만 다음부터는 좀 더 부드러운 말로 요청해주셨으면 좋겠군요.": (
        "플랫, 이리 와요. 레레가 쓰다듬어 줄게요.",
        "다음엔 ‘퇴근해’라고 해 보세요! 플랫이 정말 좋아해요!",
        "앗… 플랫 귀가 축 처졌어요…",
    ),
}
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
        self.aside_bags = {}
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

    def pick_aside(self, channel_id, prompt, options):
        key = (channel_id, prompt)
        bag, last = self.aside_bags.pop(key, ([], None))
        if not bag:
            bag = list(options)
            random.shuffle(bag)
            if len(bag) > 1 and bag[-1] == last:
                bag[-1], bag[0] = bag[0], bag[-1]
        line = bag.pop()
        if len(self.aside_bags) >= 512:
            self.aside_bags.pop(next(iter(self.aside_bags)))
        self.aside_bags[key] = (bag, line)
        return line

    async def handle(self, msg, *, pick_busy=None, play=None):
        if msg.webhook_id is not None or msg.guild is None:
            return True
        if msg.author.bot:
            asides = RERE_ASIDES if self.own_id == RERE else FLAT_ASIDES
            if getattr(msg.author, "id", None) == self.peer and msg.content in asides:
                key = (msg.channel.id, msg.id)
                if key not in self.seen:
                    self.seen.append(key)
                    if random.random() < 0.20:
                        await msg.channel.send(self.pick_aside(msg.channel.id, msg.content, asides[msg.content]))
                return True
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
