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
    context = CallContext("Asha", "Skyline Homes", datetime(2026, 12, 27, 17, 5), outbound=True)
    config = build_session_config(settings(tmp_path), [], "Extra line.", context=context)
    assert config.greeting_instruction.startswith("You called this person")
    assert "Asha, the AI assistant of Skyline Homes" in config.greeting_instruction
    assert config.greeting_instruction.endswith(" Extra line.")
    assert "You are Asha, the AI phone assistant" in config.live_instructions
    section = config.live_instructions.split("# This call: you rang them")[1]
    assert "Skyline Homes enquiry form" in section and "$" not in section
    inbound = CallContext("Asha", "Skyline Homes", datetime(2026, 12, 27, 17, 5))
    plain = build_session_config(settings(tmp_path), [], context=inbound)
    assert "you rang them" not in plain.live_instructions
