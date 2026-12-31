import pytest
from config import redact, render_env
from database import Databases, input_tokens, with_database
from score import CLICHES, FILLERS, MALE_SLIPS, check_text, combine


@pytest.mark.parametrize(
    "text",
    [
        "मैं अभी चेक करता हूँ।",
        "मैं देख रहा हूं",
        "मैं आपको बताऊँगा",
        "मैं भेज दूंगा।",
        "main check karta hoon",
        "main dekh raha hun",
        "main bataunga",
    ],
)
def test_male_slips(text):
    assert MALE_SLIPS.search(text)


@pytest.mark.parametrize(
    "text",
    [
        "मैं अभी चेक करती हूँ।",
        "मैं देख रही हूँ, बताऊँगी",
        "आपका घर अच्छा रहता है",
        "क्या आप कल आ सकते हैं?",
        "main dekhti hoon, bataungi",
        "Gurugram mein metro hai",
    ],
)
def test_no_male_slips(text):
    assert not MALE_SLIPS.search(text)


def test_fillers_in_both_scripts():
    text = "अच्छा, हाँ जी। एक सेकंड, देखती हूँ। hmm, ji boliye, achha"
    assert len(FILLERS.findall(text)) == 7
    assert not FILLERS.findall("अच्छाई और ahmedabad")


def test_cliches_only_on_hindi_calls():
    turns = [{"speaker": "agent", "text": "Absolutely! ग्रेट क्वेश्चन।"}]
    assert len(check_text(turns, "hinglish")["cliches"]) == 2
    assert check_text(turns, "en")["cliches"] == []
    assert not CLICHES.search("परफेक्टली ठीक")


def test_openings_skip_the_greeting_and_the_caller():
    turns = [
        {"speaker": "agent", "text": "नमस्ते, मैं नीरा।"},
        {"speaker": "caller", "text": "करता हूँ"},
        {"speaker": "agent", "text": "जी बिल्कुल, बताइए।"},
        {"speaker": "agent", "text": "जी, बिल्कुल। एक घर है।"},
        {"speaker": "agent", "text": "नोएडा में है।"},
    ]
    result = check_text(turns, "hi")
    assert result["male_slips"] == []
    assert result["top_opening"] == "जी बिल्कुल"
    assert result["opening_share"] == pytest.approx(2 / 3)
    assert result["fillers_per_turn"] == pytest.approx(2 / 4)


def answer(better, a=4, b=2):
    keys = ("natural", "emotion", "language", "listening", "continue")
    return {"A": dict.fromkeys(keys, a), "B": dict.fromkeys(keys, b), "better": better}


def test_pairwise_needs_both_orders_to_agree():
    arms = ("before", "after")
    agreed = combine(arms, [(True, answer("B")), (False, answer("A"))])
    assert agreed["winner"] == "after"
    by_position = combine(arms, [(True, answer("A")), (False, answer("A"))])
    assert by_position["winner"] == "tie"
    assert by_position["scores"]["before"]["natural"] == 3  # 4 as A, 2 as B


def test_render_env_and_redaction():
    text = (
        "    envVars:\n      - key: GEMINI_API_KEY\n        sync: false\n"
        '      - key: GEMINI_LIVE_SILENCE_MS\n        value: "800"\n'
        "      - key: PORT\n        value: '10000'\n"
    )
    assert render_env(text) == {"GEMINI_LIVE_SILENCE_MS": "800"}
    url = "postgresql+asyncpg://user:pw@127.0.0.1:5433/db"
    assert "pw@" not in redact(f"failed on {url}")
    assert "abc123" not in redact("wss://x?key=abc123")


def test_only_bench_databases_are_touched():
    url = "postgresql+asyncpg://o:p@127.0.0.1:5433/realestate"
    assert with_database(url, "nira_bench_1").endswith(":5433/nira_bench_1")
    with pytest.raises(ValueError):
        Databases(url).create("realestate").send(None)


def test_input_tokens():
    assert input_tokens(None) is None
    assert input_tokens({"input_tokens": 12}) == 12
    assert input_tokens({"backend": {"promptTokenCount": 5}, "seconds": 3}) == 5
