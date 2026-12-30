from datetime import datetime

import pytest
from fakes import settings

from app.agent.persona import PROMPT_DIR, CallContext, build_session_config
from app.tools.registry import ToolRegistry


def test_greeting_discloses_ai_and_nothing_is_left_unfilled(tmp_path):
    config = build_session_config(
        settings(tmp_path, agent_name="Asha", org_name="Test Homes"), ToolRegistry().specs()
    )
    assert "you are Asha, the AI assistant of Test Homes" in config.greeting_instruction
    texts = (config.live_instructions, config.backend_instructions, config.greeting_instruction)
    assert not any("$" in text for text in texts)
    assert len(config.tools) == 3


def test_extra_greeting_is_appended(tmp_path):
    config = build_session_config(settings(tmp_path), [], "Extra line.")
    assert config.greeting_instruction.endswith(" Extra line.")


def test_unfilled_placeholder_fails_loudly(tmp_path):
    for name in ("live_v1.md", "backend_v1.md", "greeting_v1.md"):
        (tmp_path / name).write_text((PROMPT_DIR / name).read_text("utf-8"), "utf-8")
    (tmp_path / "live_v1.md").write_text("Hello $unknown", "utf-8")
    with pytest.raises(KeyError):
        build_session_config(settings(tmp_path), [], prompt_dir=tmp_path)


def test_a_call_with_context_uses_the_booking_prompts(tmp_path):
    context = CallContext(
        "Asha", "Skyline Homes", datetime(2026, 12, 27, 17, 5), {"name": "Ravi $agent_name"}
    )
    config = build_session_config(settings(tmp_path), [], context=context)
    assert "You are Asha, the AI phone assistant for Skyline Homes" in config.live_instructions
    for text in (config.live_instructions, config.backend_instructions):
        assert "Sunday 27 December 2026, 17:05" in text
        assert '{"name": "Ravi $agent_name"}' in text  # caller data is never expanded
    assert "book_visit" in config.backend_instructions
    assert "Asha, the AI assistant of Skyline Homes" in config.greeting_instruction


def test_nothing_known_is_said_plainly(tmp_path):
    context = CallContext("Asha", "Skyline Homes", datetime(2026, 12, 27, 17, 5))
    assert (
        "instructions): nothing"
        in build_session_config(settings(tmp_path), [], context=context).live_instructions
    )


def test_an_outbound_call_uses_the_outbound_greeting_and_section(tmp_path):
    context = CallContext(
        "Asha",
        "Skyline Homes",
        datetime(2026, 12, 27, 17, 5),
        {"name": "Chirag", "city": "Noida", "budget_max_inr": 7_700_000},
        outbound=True,
        enquiry_message="Interested in 2 BHK near metro",
        available_cities=("Gurugram", "Noida"),
    )
    config = build_session_config(settings(tmp_path), [], "Extra line.", context=context)
    assert config.greeting_instruction.startswith("You called this person")
    assert "Asha, the AI assistant of Skyline Homes" in config.greeting_instruction
    assert config.greeting_instruction.endswith(" Extra line.")
    assert "You are Asha, the AI phone assistant" in config.live_instructions
    section = config.live_instructions.split("# This call: you rang them")[1]
    assert "Skyline Homes enquiry form" in section and "$" not in section
    # Outbound prompts must withhold private details until get_caller_context is called.
    for prompt in (
        config.live_instructions,
        config.backend_instructions,
        config.single_model_instructions,
    ):
        for private in ("Chirag", "seventy-seven lakh", "7700000", "near metro"):
            assert private not in prompt
        assert "get_caller_context" in prompt
        assert "Gurugram, Noida" in prompt
    inbound = CallContext("Asha", "Skyline Homes", datetime(2026, 12, 27, 17, 5))
    plain = build_session_config(settings(tmp_path), [], context=inbound)
    assert "you rang them" not in plain.live_instructions


def test_single_model_prompt_has_no_delegation_split_and_inbound_formats_context(tmp_path):
    context = CallContext(
        "Nira",
        "Demo Realty",
        datetime(2026, 12, 28, 15, 0),
        {"name": "Meera", "budget_max_inr": 9_000_000},
        visits=[
            {
                "property": "Daydream Residency",
                "time": "Monday 28 December, 4 PM",
                "reference": "V-1",
            }
        ],
        last_summary="Asked about 2 BHK in Noida. Next step: share options.",
        available_cities=("Gurugram", "Noida"),
    )
    config = build_session_config(settings(tmp_path), [], context=context)
    single = config.single_model_instructions
    assert "You are Nira, the AI phone assistant for Demo Realty" in single
    assert "Delegate to the backend" not in single
    assert "You support a voice assistant" not in single
    assert '"budget_max": "ninety lakh"' in single
    assert "9000000" not in single
    # Someone else may be using this phone: visits and history wait for get_caller_context.
    for prompt in (single, config.live_instructions, config.backend_instructions):
        for private in ("Daydream Residency", "V-1", "Asked about 2 BHK"):
            assert private not in prompt.replace("Daydream Residency hai Sector", "")
        assert "Earlier visits or calls are on record" in prompt
    assert "did not say in this call" in single and "not interested" in single
    assert "Gurugram, Noida" in single
    assert "get_caller_context" in single


def test_recording_disabled_removes_recorded_mentions_from_v2_prompts(tmp_path):
    context = CallContext("Nira", "Demo Realty", datetime(2026, 12, 28, 15, 0))
    config = build_session_config(settings(tmp_path, record_calls=False), [], context=context)
    assert "recorded" not in config.live_instructions.lower()
    assert "recorded" not in config.single_model_instructions.lower()
    assert "recorded" not in config.greeting_instruction.lower()


def test_followup_greeting_never_duplicates_recording_notice(tmp_path):
    context = CallContext(
        "Nira",
        "Demo Realty",
        datetime(2026, 12, 28, 15, 0),
        {"name": "Kabir"},
        outbound=True,
        purpose="Check interest",
    )
    with_rec = build_session_config(
        settings(tmp_path, record_calls=True),
        [],
        "Also mention, in a few natural words, that this call is recorded.",
        context=context,
    )
    assert with_rec.greeting_instruction.lower().count("recorded") == 1
    without_rec = build_session_config(
        settings(tmp_path, record_calls=False), [], "", context=context
    )
    assert "recorded" not in without_rec.greeting_instruction.lower()


@pytest.mark.parametrize(
    ("changes", "covered"),
    [
        ({"voice_provider": "gemini_live"}, True),
        ({"voice_provider": "gemini_live", "wait_sounds": False}, False),
        ({"voice_provider": "gemini_live", "gemini_live_voice": "Kore"}, False),
        ({"voice_provider": "gpt_live"}, False),
    ],
)
def test_the_agent_is_silent_about_a_wait_only_if_a_clip_covers_it(tmp_path, changes, covered):
    config = build_session_config(settings(tmp_path, **changes), [])
    for prompt in (config.live_instructions, config.single_model_instructions):
        assert ("the system covers any wait" in prompt) is covered
        assert ("say in a very few words" in prompt) is not covered
