"""레레의 잡담용 취향. 질문 내용은 저장하지 않는다."""

import hashlib
import re
import unicodedata


REPLIES = {
    "like": (
        "네! 레레는 좋아해요!",
        "그럼요! 레레 마음에 쏙 들어요!",
        "레레도 그거 좋아해요! 헤헤!",
        "네~! 생각만 해도 기분이 좋아져요!",
    ),
    "curious": (
        "음… 레레는 아직 잘 몰라요! 어떤 점이 좋아요?",
        "아직 잘 모르겠어요! 레레한테도 알려 주실래요?",
        "글쎄요? 레레도 좀 더 알아보고 싶어요!",
    ),
    "dislike": (
        "으음… 레레는 아직 그 매력을 잘 모르겠어요!",
        "레레 취향이랑은 조금 다른 것 같아요!",
        "레레는 다른 게 조금 더 좋아요. 헤헤…",
    ),
    "work": (
        "네! 레레는 일하는 게 즐거워요!",
        "그럼요! 레레가 도와드릴 일도 있나요?",
        "네! 일을 다 끝내고 나면 정말 뿌듯해요!",
    ),
    "bug": (
        "네! 꼬물꼬물 움직이는 게 정말 신기해요!",
        "좋아해요! 어디로 가나 따라가 본 적도 있어요!",
        "네! 가만히 들여다보면 시간 가는 줄도 모른다니까요!",
    ),
    "flat": (
        "물론이죠! 레레의 소중한 후배인걸요!",
        "네! 레레는 플랫이랑 같이 일할 때가 제일 신나요!",
    ),
    "self": ("네! 레레는 레레가 좋아요!", "그럼요! 오늘도 열심히 일한 레레가 참 기특해요!"),
    "friend": ("당연하죠! 레레는 여러분을 좋아해요!", "네! 이렇게 레레한테 말 걸어 주시면 정말 기뻐요!"),
    "trash": ("잘 분리하면 다시 쓸 수 있대요! 신기하죠?", "레레랑 같이 분리수거해요!"),
    "poop": ("음… 비료로 쓰면 식물이 잘 자란대요!", "레레는 그 얘기보다 꽃밭 얘기가 더 좋아요!"),
    "lie": ("거짓말을 하면 서로 믿기 어려워지잖아요…", "레레는 솔직하게 얘기해 주는 게 좋아요!"),
    "fight": ("다들 사이좋게 지냈으면 좋겠어요…", "레레는 누가 다치는 게 싫어요. 우리 화해해요!"),
    "hurt_flat": ("안 돼요! 레레의 소중한 후배라구요!", "플랫을 괴롭히면 레레가 가만히 안 있을 거예요!"),
    "hurt": ("안 돼요! 그러면 친구가 속상하잖아요…", "레레는 다들 웃고 있으면 좋겠어요!"),
    "promise": ("레레는 약속을 꼭 지키고 싶어요!", "기다리는 친구가 있잖아요… 꼭 지켜 주세요!"),
    "break": ("안 돼요! 레레 아직 할 일이 많아요!!", "고장 나면 여러분을 도와드릴 수 없잖아요…!"),
    "ruin": ("열심히 준비한 건데… 너무 아까워요!", "레레는 소중히 다뤄 주셨으면 좋겠어요!"),
    "helpless": ("레레도 도움이 되고 싶어요…", "다른 방법을 찾아볼게요! 레레도 도와드리고 싶어요!"),
    "parting": ("레레는 헤어지는 게 조금 슬퍼요…", "다음에 또 만날 수 있으면 좋겠어요!"),
    "forgotten": ("레레를 잊지 말아 주세요…", "가끔이라도 레레를 불러 주시면 좋겠어요!"),
    "alone": ("혼자도 괜찮지만 여러분과 함께하는 게 더 좋아요!", "혼자 있으면 언제쯤 다들 오실까 궁금해져요!"),
    "skip": ("레레는 대답하지 않을래요!", "으음… 다음 질문이요!", "레레는 못 들은 걸로 할게요!"),
}

DISLIKE_REPLIES = {
    "like": ("아뇨! 레레는 좋아하는걸요!", "싫어하다니요! 레레가 얼마나 좋아하는데요!"),
    "curious": ("싫은 건 아니에요! 아직 잘 모를 뿐이에요!", "으음… 조금 더 알아보고 대답해도 될까요?"),
    "dislike": ("네… 레레는 별로 안 좋아해요!", "조금요… 레레 취향은 아닌 것 같아요!"),
    "work": ("아뇨! 레레는 일하는 게 즐거워요!", "전혀요! 레레가 도와드릴 일 있나요?"),
    "bug": ("아뇨! 꼬물거리는 게 얼마나 귀여운데요!", "그럴 리가요! 레레는 움직이는 게 신기해서 한참 구경해요!"),
    "flat": ("아뇨! 레레의 소중한 후배인걸요!", "레레가 플랫을요?! 레레는 플랫이 정말 좋아요!"),
    "self": ("아뇨! 레레는 레레가 좋아요!", "그럴 리가요! 오늘도 레레는 참 기특한걸요!"),
    "friend": ("아뇨! 레레는 여러분이 정말 좋아요!", "그럴 리가요! 이렇게 얘기하는 게 얼마나 즐거운데요!"),
    "trash": ("싫지만은 않아요! 다시 쓸 수 있는 것도 많거든요!", "레레는 분리수거하는 게 꽤 재밌어요!"),
    "poop": ("으음… 그래도 비료로 쓰면 꽃이 잘 자란대요!", "싫다기보단… 조금 난처한 질문이네요!"),
    "lie": ("네… 레레는 솔직한 게 좋아요!", "네! 거짓말을 하면 서로 믿기 어려워지잖아요…"),
    "fight": ("네… 다들 사이좋게 지내면 좋겠어요!", "네! 싸우다가 누가 다치면 어떡해요!"),
    "hurt_flat": ("네! 플랫을 괴롭히면 레레가 속상해요!", "당연하죠! 레레의 소중한 후배인걸요!"),
    "hurt": ("네… 친구가 속상해하는 건 싫어요!", "네! 레레는 다들 웃고 있으면 좋겠어요!"),
    "promise": ("네! 기다리던 친구가 실망할 거예요…", "네! 레레는 약속을 꼭 지키고 싶어요!"),
    "break": ("네! 레레 아직 할 일이 많아요!!", "네! 고장 나면 여러분을 도와드릴 수 없잖아요…!"),
    "ruin": ("네! 열심히 준비한 건데 너무 아까워요!", "네… 만든 사람이 속상해할 거예요!"),
    "helpless": ("네… 레레도 도움이 되고 싶어요!", "네! 그래서 다른 방법도 열심히 찾아봐요!"),
    "parting": ("네… 헤어지는 건 조금 슬퍼요!", "조금요… 그래도 다시 만날 날을 기다릴게요!"),
    "forgotten": ("네… 레레를 잊지 말아 주세요!", "네… 가끔이라도 레레를 불러 주실 거죠?"),
    "alone": ("아뇨! 그래도 같이 있으면 더 좋아요!", "싫진 않아요! 다들 언제 오실까 궁금하긴 해요!"),
    "skip": REPLIES["skip"],
}

_SPECIAL = {
    "flat": ("플랫", "플랫이"),
    "self": ("레레", "너자신"),
    "friend": ("나", "저", "우리", "절", "날", "우릴", "사람", "친구", "친구들"),
    "work": ("일", "업무", "야근", "출근", "일하기", "일하는거", "야근하는거", "출근하는거"),
    "bug": ("벌레", "곤충", "바퀴벌레", "애벌레", "개미", "지렁이", "거미", "모기", "나비", "무당벌레"),
    "trash": ("쓰레기", "분리수거"),
    "poop": ("똥", "응가", "대변"),
    "lie": ("거짓말", "거짓말하기", "거짓말하는거"),
    "fight": ("싸움", "싸우는거", "싸우기", "폭력"),
    "parting": ("이별", "작별", "헤어지는거", "헤어짐"),
    "alone": ("혼자", "혼자있기", "혼자있는거"),
}
_TOPICS = {word: topic for topic, words in _SPECIAL.items() for word in words}


def parse_preference(question: str) -> tuple[str, str] | None:
    text = "".join(unicodedata.normalize("NFC", question).casefold().split()).strip(",，.!?！？~…")
    match = re.fullmatch(r"(.+?)(좋아|싫어)(?:해(?:요)?|요|하니|하나요)?", text)
    if not match or any(word in text for word in ("골라줘", "선택해줘")):
        return None
    subject = match[1]
    if subject in ("뭐", "뭐가", "뭘", "어떤게", "누가", "누굴") or re.search(
        r"(?:^|\s)(?:안|더|뭐가|누가)\s*(?:좋아|싫어)", question
    ):
        return None
    return preference_topic(subject), match[2]


def preference_topic(subject: str) -> str:
    if len(subject) > 1 and subject[-1] in "을를이가은는" and subject not in _TOPICS and not subject.endswith(
        ("고양이", "떡볶이", "달팽이", "원숭이", "어린이", "놀이", "가을", "노을", "마을")
    ):
        last = ord(subject[-2]) - ord("가")
        if 0 <= last <= 11171 and subject[-1] in ("을이은" if last % 28 else "를가는"):
            subject = subject[:-1]
    if subject.endswith(("것", "는걸")):
        subject = subject[:-1] + "거"
    if any(word in subject for word in ("괴롭히", "괴롭힘", "때리", "왕따", "아파하는", "슬퍼하는")):
        return "hurt_flat" if "플랫" in subject else "hurt"
    if any(word in subject for word in ("시발", "씨발", "병신", "개새끼", "섹스", "살인", "자살", "학대")):
        return "skip"
    if "약속" in subject and any(word in subject for word in ("안지키", "어기", "깨는")):
        return "promise"
    if "고장" in subject:
        return "break"
    if "망치는" in subject or "망치기" in subject:
        return "ruin"
    if "도움이안되" in subject or "도움이되지못" in subject:
        return "helpless"
    if "잊히" in subject or "버려지" in subject:
        return "forgotten"
    if subject in _TOPICS:
        return _TOPICS[subject]
    # Python's hash() changes on restart. A stable bucket needs no per-subject storage.
    bucket = int.from_bytes(hashlib.blake2s(subject.encode(), digest_size=4).digest(), "big") % 100
    return "like" if bucket < 85 else "curious" if bucket < 95 else "dislike"
