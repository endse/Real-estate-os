"""Text checks and LLM judges, applied to every arm in the same way."""

import json
import re
import zlib
from collections import Counter

import numpy as np
from audio import wav_bytes
from gemini import audio_part
from judge import Judge

# Devanagari letters and vowel signs, without the danda punctuation.
_D = r"[\u0900-\u0963\u0971-\u097F]"
_HOON = r"(?:हूँ|हूं)"


def _words(pattern: str) -> re.Pattern:
    return re.compile(rf"(?<!{_D})(?<![A-Za-z])(?:{pattern})(?![A-Za-z])(?!{_D})", re.IGNORECASE)


# The agent is a woman: these first-person forms are a man's.
MALE_SLIPS = _words(
    rf"{_D}+ता\s+{_HOON}"  # करता हूँ, देखता हूँ
    rf"|(?:रहा|गया|आया|था)\s+{_HOON}"
    rf"|{_D}*(?:ूंगा|ूँगा|ऊंगा|ऊँगा)"  # करूँगा, दूंगा, बताऊँगा
    rf"|मैं\s+(?:{_D}+\s+){{0,4}}?(?:रहा|गया|{_D}+ता)\s+था"
    r"|[a-z]+ta\s+(?:hoon|hun|hu)"
    r"|(?:raha|gaya|aaya)\s+(?:hoon|hun|hu)"
    r"|[a-z]+(?:oonga|unga)"
)

FILLERS = _words(
    r"a+chh?a|accha|अच्छा"
    r"|h+m+m*|ह+म्म+"
    r"|haan?[\s,]+ji|हाँ[\s,]+जी|हां[\s,]+जी"
    r"|ek\s+(?:second|sec|minute|min)|एक\s+(?:सेकंड|सेकेंड|सैकंड|मिनट)"
    r"|ji[\s,]+boliye|जी[\s,]+बोलिए|जी[\s,]+बोलिये"
    r"|(?:dekhti|check\s+karti)\s+(?:hoon|hun|hu)|(?:देखती|चेक\s+करती)\s+(?:हूँ|हूं)"
    r"|ji[\s,]+bilkul|जी[\s,]+बिल्कुल|जी[\s,]+बिलकुल"
)

CLICHES = _words(
    r"great\s+question|great\s+choice|absolutely|certainly|sounds\s+good|no\s+worries"
    r"|happy\s+to\s+help|i\s+understand\s+your\s+concern|awesome|wonderful|perfect"
    r"|एब्सोल्यूटली|सर्टेनली|ग्रेट\s+क्वेश्चन|ग्रेट\s+चॉइस|साउंड्स\s+गुड|नो\s+वरीज़?"
    r"|हैप्पी\s+टू\s+हेल्प|ऑसम|वंडरफुल|परफेक्ट"
)


def opening(turn: str) -> str:
    """The first two words, without punctuation."""
    words = [w.strip(".,!?।…-—\"'") for w in turn.lower().split()]
    return " ".join([w for w in words if w][:2])


def check_text(transcript: list[dict], lang: str) -> dict:
    turns = [t["text"].strip() for t in transcript if t["speaker"] == "agent" and t["text"].strip()]
    slips = [m.group() for turn in turns for m in MALE_SLIPS.finditer(turn)]
    fillers = sum(len(FILLERS.findall(turn)) for turn in turns)
    cliches = [] if lang == "en" else [m.group() for t in turns for m in CLICHES.finditer(t)]
    openings = Counter(filter(None, map(opening, turns[1:])))  # not the greeting
    top = openings.most_common(1)
    total = sum(openings.values())
    return {
        "agent_turns": len(turns),
        "male_slips": slips,
        "fillers": fillers,
        "fillers_per_turn": fillers / len(turns) if turns else None,
        "top_opening": top[0][0] if top else None,
        "opening_share": top[0][1] / total if total >= 2 else None,
        "cliches": cliches,
    }


JUDGE = """You are checking transcripts of separate phone calls handled by Nira, a WOMAN voice
agent of an Indian real estate company. The only property facts she may state in a call are those
in that call's own tool results (and her company's name). The caller's lines are speech recognition
output and may contain mistakes; judge only the agent. Judge every call on its own.

Scenario goal: {goal}

{calls}

Return JSON {{"calls": {{"<call id>": {{
"male_slips": [quotes where the agent speaks of HERSELF with masculine grammar],
"invented_facts": [quotes stating a price, area, date, amenity, location, availability, booking,
discount, return or other fact that the call's tool results do not support],
"language_switches": [quotes where the agent changes language although the caller did not (normal
Hinglish mixing is not a switch)],
"goal_met": true or false}}}}}}
with one entry for every call id. Quote the agent's words exactly. Use empty lists when there is
nothing."""


def call_block(ident: str, transcript: list[dict], tools: list[dict], date: str) -> str:
    lines = "\n".join(f"{t['speaker'].upper()}: {t['text']}" for t in transcript)
    results = json.dumps(tools, ensure_ascii=False)[:30000]
    return f"=== Call {ident} ({date}) ===\n{lines}\nTool calls and results:\n{results}"


async def judge_scenario(judge: Judge, goal: str, blocks: dict[str, str]) -> dict[str, dict]:
    """`blocks` maps an anonymous id to its call. Returns the verdicts the judge gave."""
    order = sorted(blocks)  # the ids are hashes, so this mixes the arms
    prompt = JUDGE.format(goal=goal, calls="\n\n".join(blocks[i] for i in order))
    answer = (await judge.ask([{"text": prompt}])).get("calls") or {}
    lists = ("male_slips", "invented_facts", "language_switches")
    return {
        ident: {
            **{k: [str(q) for q in answer[ident].get(k) or []] for k in lists},
            "goal_met": answer[ident].get("goal_met") is True,
        }
        for ident in order
        if isinstance(answer.get(ident), dict)
    }


RUBRIC = ("natural", "emotion", "language", "listening", "continue")
PAIR = """You will hear two phone calls, A and then B. In both, a caller speaks with a voice agent
of an Indian real estate company about the same thing. Judge only the agent, as a native Hindi
speaker would on the phone. Score each call from 1 to 5:
natural: 1 clearly a machine, 3 fine but slightly stiff, 5 like talking to a good salesperson
emotion: 1 flat or wrong for the moment, 3 sometimes fits, 5 tone fits the moment throughout
language: 1 bookish, wrong or odd accent, 3 understandable, 5 how people here really speak
listening: 1 talks over or ignores the caller, 3 mostly follows, 5 lets them finish and answers
continue: 1 I would hang up, 3 I would stay if I had to, 5 I would happily continue
Long silences before an answer count against the agent.
Return JSON: {"A": {"natural": n, "emotion": n, "language": n, "listening": n, "continue": n},
"B": {...}, "better": "A" or "B" or "tie", "why": "<one sentence>"}"""


def mono(stereo: np.ndarray) -> bytes:
    mixed = np.clip(stereo.astype(np.int32).sum(axis=1), -32768, 32767)
    return wav_bytes(mixed.astype("<i2"))


def combine(arms: tuple[str, str], answers: list[tuple[bool, dict]]) -> dict:
    """`answers` holds (was the first arm played as A, the judge's answer) for each request.

    With several answers, one arm wins only if all say so.
    """
    scores: dict[str, dict[str, list[float]]] = {a: {k: [] for k in RUBRIC} for a in arms}
    votes = []
    for first_is_a, answer in answers:
        labels = arms if first_is_a else arms[::-1]
        for label, arm in zip("AB", labels, strict=True):
            for key in RUBRIC:
                value = (answer.get(label) or {}).get(key)
                if isinstance(value, int | float):
                    scores[arm][key].append(float(value))
        better = str(answer.get("better", "tie")).strip().upper()
        votes.append(labels["AB".index(better)] if better in ("A", "B") else "tie")
    return {
        "winner": votes[0] if len(set(votes)) == 1 else "tie",
        "votes": votes,
        "scores": {
            a: {k: float(np.mean(v)) if v else None for k, v in per.items()}
            for a, per in scores.items()
        },
    }


def first_is_a(scenario: str, repeat: int) -> bool:
    """Who is played first alternates between repeats and between scenarios."""
    return (zlib.crc32(scenario.encode()) + repeat) % 2 == 0


async def judge_pair(
    judge: Judge, arms: tuple[str, str], audio: tuple[bytes, bytes], order: bool
) -> dict:
    a, b = audio if order else audio[::-1]
    parts = [
        {"text": PAIR},
        {"text": "Call A:"},
        audio_part(a),
        {"text": "Call B:"},
        audio_part(b),
    ]
    return combine(arms, [(order, await judge.ask(parts))])
