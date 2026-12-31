"""One greeting in the home server at midnight in Korea."""
import asyncio
from datetime import date, datetime, time, timedelta
from pathlib import Path

import discord
from korean_lunar_calendar import KoreanLunarCalendar

from scheduled_messages import KST


GUILD_ID = 673078674450415616
CHANNEL_ID = 673078674450415620
SOLAR = {
    (1, 1): (
        "여러분, **{year}년**이 밝았어요! 새해 복 많이 받으세요! 올해도 레레랑 잔뜩 놀아요!",
        "짠! **{year}년** 첫인사는 레레가 드릴게요! 올해도 잘 부탁드려요!",
        "**{year}년**이에요! 레레의 새해 소원은 여러분과 오래오래 함께하는 거예요! 여러분은요?",
    ),
    (2, 14): (
        "**해피 밸런타인데이!** 레레는 오늘 좋아하는 분들께 꼭 이 말을 하고 싶었어요! 늘 같이 놀아 주셔서 고마워요!",
        "오늘은 **밸런타인데이**예요! 초콜릿이 입안에서 사르르 녹는다던데… 사르르가 어떤 느낌이에요? 🍫",
        "**해피 밸런타인데이!** 레레가 초콜릿을 만든다면 주사위 모양으로 만들 거예요! 어느 쪽으로 굴려도 1이 나오게요!",
    ),
    (5, 5): (
        "오늘은 **어린이날**이에요! 어릴 때 제일 좋아하던 놀이는 뭐였어요? 레레한테도 알려 주세요!",
        "**어린이날**이에요! 오늘 하루는 다들 어린이 하기로 해요! 플랫도요!",
        "와아, **어린이날**이에요! 레레는 선물로 커다란 주사위를 갖고 싶어요! 두 손으로 굴릴 만큼 커다란 거요!",
    ),
    (10, 31): (
        "**해피 할로윈!** 레레는 사탕보다 장난이 더 궁금해요! 사탕을 안 주면 어떤 장난을 치는 거예요? 🍬",
        "우우우… 레레는 유령이에요…! 앗, 이름을 말해 버렸어요! **해피 할로윈!** 👻",
        "**해피 할로윈!** 레레가 호박에 무서운 얼굴을 새겨 봤는데요… 자꾸 웃는 얼굴이 돼요! 🎃",
    ),
    (12, 25): (
        "**메리 크리스마스!** 여러분의 양말에 꼭 받고 싶었던 선물이 들어 있으면 좋겠어요! 🎄",
        "쉿! 방금 방울 소리 들으셨어요? 레레는 산타 할아버지께 인사하러 갈게요! **메리 크리스마스!**",
        "**메리 크리스마스!** 레레가 트리에 별을 달았어요! 플랫이 밑에서 받쳐 줬답니다! ⭐",
    ),
}
LUNAR = {
    "01-01": (
        "여러분, 오늘은 **설날**이에요! 레레가 세배드릴게요! 새해 복 많이 받으세요!",
        "**설날**이에요! 여러분은 올해 어떤 복을 받고 싶으세요? 레레는 주사위 운이요!",
        "여러분, **설날**이에요! 레레는 새해 인사를 두 번이나 할 수 있어서 좋아요! 새해 복 많이 받으세요!",
    ),
    "08-15": (
        "**즐거운 추석 보내세요!** 오늘 밤엔 레레랑 보름달 보면서 소원 빌어요!",
        "**추석**이에요! 레레가 송편을 빚으면 자꾸 주사위 모양이 될 것 같아요! 헤헤!",
        "레레가 **추석** 인사드리러 왔어요! 맛있는 거 많이 드시고 오가는 길도 조심하세요!",
    ),
}


def yearly_line(options: tuple[str, ...], year: int) -> str:
    # Keep the same choice across restarts without storing a greeting history.
    return options[(year - 2027) % len(options)].format(year=year)


def greeting(day: date) -> str:
    lines = []
    solar = SOLAR.get((day.month, day.day))
    if solar:
        lines.append(yearly_line(solar, day.year))
    calendar = KoreanLunarCalendar()
    if calendar.setSolarDate(day.year, day.month, day.day):
        # Leap months include an "Intercalation" suffix and must not match.
        lunar = LUNAR.get(calendar.LunarIsoFormat()[5:])
        if lunar:
            lines.append(yearly_line(lunar, day.year))
    return "\n".join(lines)


async def deliver(bot, marker: Path, day: date):
    text = greeting(day)
    if not text:
        return
    stamp = day.isoformat()
    if marker.exists() and marker.read_text(encoding="utf-8") == stamp:
        return
    guild = bot.get_guild(GUILD_ID)
    channel = guild and guild.get_channel(CHANNEL_ID)
    if channel is None:
        raise LookupError("General channel unavailable")
    marker.parent.mkdir(parents=True, exist_ok=True)
    temp = marker.with_suffix(".tmp")
    temp.write_text(stamp, encoding="utf-8")
    await channel.send(text, allowed_mentions=discord.AllowedMentions.none(),
                       nonce=int(day.strftime("%Y%m%d")) * 1000 + 777)
    try:
        temp.replace(marker)
    except OSError:
        # Already delivered. Retrying now would send another greeting.
        print("Holiday greeting sent but the date could not be saved.")


def install(bot, data_dir: Path):
    task = None
    marker = data_dir / "last-holiday.txt"

    async def worker():
        while not bot.is_closed():
            await bot.wait_until_ready()
            day = datetime.now(KST).date()
            try:
                await deliver(bot, marker, day)
            except Exception as exc:
                print(f"Holiday greeting failed ({type(exc).__name__}). Retrying in 5 minutes.")
                await asyncio.sleep(300)
                continue
            midnight = datetime.combine(day + timedelta(days=1), time.min, KST)
            await asyncio.sleep(max(0, (midnight - datetime.now(KST)).total_seconds()))

    async def start():
        nonlocal task
        if task is None or task.done():
            task = asyncio.create_task(worker())

    bot.add_listener(start, "on_ready")
