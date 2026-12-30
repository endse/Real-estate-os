import asyncio
import json

import numpy as np
import pytest
from audio import FRAME_BYTES, Clips, align, split, wav_bytes
from gemini import DailyLimit, Gemini, quota
from judge import Judge
from make_audio import lines, plausible
from score import first_is_a

LOUD = np.full(160, 4000, dtype="<i2").tobytes()
QUIET = bytes(FRAME_BYTES)


def test_split_cuts_only_at_long_silences():
    first = LOUD * 20 + QUIET * 30 + LOUD * 10  # a 0.6 s breath stays inside the line
    second = LOUD * 25
    pcm = QUIET * 10 + first + QUIET * 100 + second + QUIET * 80
    assert split(pcm) == [first, second]
    assert split(QUIET * 100) == []


def test_align_uses_line_lengths_when_the_pauses_are_alike():
    breath, between = QUIET * 25, QUIET * 30  # 0.5 s inside a line, 0.6 s between lines
    long, short = LOUD * 60 + breath + LOUD * 60, LOUD * 40
    pcm = long + between + short + between + LOUD * 120
    texts = ["x" * 60, "x" * 18, "x" * 56]
    assert split(pcm) == [pcm]
    assert align(pcm, texts) == [long, short, LOUD * 120]
    assert align(LOUD * 50, texts) == []


def test_a_bad_cut_is_noticed():
    texts = ["a line of forty letters, more or less...."] * 3
    good = [LOUD * 100] * 3
    assert plausible(texts, good)
    assert not plausible(texts, good[:2])
    assert not plausible(texts, [LOUD * 100, LOUD * 100, LOUD * 6])


def test_clips_are_found_by_voice_and_words(tmp_path):
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "01.wav").write_bytes(wav_bytes(np.frombuffer(LOUD, dtype="<i2")))
    entry = {"file": "s/01.wav", "voice": "Kore", "text": "नमस्ते"}
    (tmp_path / "manifest.json").write_text(json.dumps([entry]), encoding="utf-8")
    clips = Clips(tmp_path)
    assert clips.say("नमस्ते", "Kore") == LOUD
    with pytest.raises(LookupError):
        clips.say("नमस्ते", "Puck")


def test_every_scripted_line_has_one_clip_name():
    files = [line["file"] for line in lines()]
    assert len(files) == len(set(files))
    assert len({line["voice"] for line in lines()}) == 5


def test_order_alternates_between_repeats():
    assert [first_is_a("budget_pause", r) for r in (1, 2, 3)][::2] == [
        first_is_a("budget_pause", 1)
    ] * 2
    assert first_is_a("budget_pause", 1) != first_is_a("budget_pause", 2)


def test_quota_names_the_limit_and_the_wait():
    body = {
        "error": {
            "details": [
                {"violations": [{"quotaId": "RequestsPerDayFree", "quotaValue": "10"}]},
                {"retryDelay": "23s"},
            ]
        }
    }
    assert quota(body) == ("RequestsPerDayFree=10", 23.0)


def test_a_daily_limit_is_not_retried(monkeypatch):
    gemini = Gemini("test-key")
    body = {"error": {"details": [{"violations": [{"quotaId": "PerDayX", "quotaValue": "1"}]}]}}

    class Reply:
        status_code = 429

        def json(self):
            return body

    async def post(*args, **kwargs):
        return Reply()

    monkeypatch.setattr(gemini._client, "post", post)

    async def twice():
        for _ in range(2):
            with pytest.raises(DailyLimit):
                await gemini.json("m", [{"text": "x"}])
        await gemini.close()

    asyncio.run(twice())
    assert gemini.used["m"] == 1


def test_judge_answers_are_cached(tmp_path):
    asked = []

    class Fake:
        async def json(self, model, parts):
            asked.append(model)
            return {"ok": 1}

    judge = Judge(Fake(), "m", tmp_path)

    async def twice():
        return [await judge.ask([{"text": "q"}]) for _ in range(2)]

    assert asyncio.run(twice()) == [{"ok": 1}] * 2
    assert asked == ["m"]
