import random

import pytest

from app.agent.persona import PROMPT_DIR
from app.voice.sounds import SoundPicker, _load, language_of
from app.voice.speech_check import CLICHE, MALE, REPEATED, SpeechCheck


@pytest.mark.parametrize(
    "said",
    [
        "Main abhi check krta hun.",
        "Main aapko options dikhata hoon.",
        "Main dekh raha hoon.",
        "Main aapko kal bataunga.",
        "मैं आपको बेहतरीन ऑप्शंस दिखाता हूँ।",
        "मैं देख रहा हूं।",
        "मैं बता सकता हूँ।",
        "मैं कल फोन करूँगा।",
    ],
)
def test_male_forms_about_herself_are_slips(said):
    assert MALE in SpeechCheck().check_sentence(said, "hi")


@pytest.mark.parametrize(
    "said",
    [
        "Main dekh rahi hoon, aapko bata sakti hoon.",
        "Main kal bataungi.",
        "मैं देख रही हूँ और बता सकती हूँ।",
        "Aap kab dekhna chahte hain?",  # the caller, politely
        "Builder ne bola tha ki possession ready hai.",
        "Yeh flat seventy-two lakh ka hai, park ke saamne padta hai.",
        "मैं नीरा हूँ, आपकी मदद करूँगी।",
        "Team aapko call karegi.",
    ],
)
def test_female_forms_and_other_people_are_not(said):
    assert SpeechCheck().check_sentence(said, "hi") == []


def test_cliches_count_only_on_a_hindi_call():
    for said in (
        "Great! Kaunsa area?",
        "Theek hai, have a great day!",
        "Main aapki sahayata karti.",
    ):
        assert CLICHE in SpeechCheck().check_sentence(said, "hi")
    assert SpeechCheck().check_sentence("Great, which area?", "en") == []
    # Part of a name or a plain statement.
    assert SpeechCheck().check_sentence("Location ekdum great hai.", "hi") == []


def test_the_same_opening_three_times_running_is_a_slip():
    check = SpeechCheck()
    said = ["Achha, kaunsa area?", "Achha, budget?", "Achha, kab tak?"]
    assert [check.check_opening(s) for s in said] == [None, None, REPEATED]
    assert check.check_opening("Achha, theek.") is None  # counted afresh
    assert check.check_opening("...") is None


def test_the_callers_language():
    assert language_of("मुझे फ्लैट चाहिए") == "hi"
    assert language_of("mujhe 2 BHK chahiye") == "hi"
    assert language_of("I am looking for a flat in Pune") == "en"
    assert language_of("Noida") is None
    assert language_of("Is it close to the main road and the metro") == "en"


def test_every_kind_of_clip_exists_and_none_is_played_twice_running():
    clips = _load()
    assert set(clips) == {(k, lang) for k in ("wait", "listen") for lang in ("hi", "en")}
    assert all(len(pcm) % 320 == 0 and len(pcm) <= 2 * 16000 for c in clips.values() for pcm in c)
    picker = SoundPicker(rng=random.Random(1))
    picked = [picker.pick("wait", "hi") for _ in range(50)]
    assert all(a != b for a, b in zip(picked, picked[1:], strict=False))
    assert SoundPicker({}).pick("wait", "hi") is None


def test_no_prompt_hands_the_model_filler_words_to_repeat():
    for path in PROMPT_DIR.glob("*.md"):
        text = path.read_text("utf-8").casefold()
        for filler in ("dekhti hoon", "achha", "mm-hmm", "haan ji", "one sec", "hmm, boliye"):
            assert filler not in text, f"{path.name}: {filler}"
