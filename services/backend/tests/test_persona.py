import pytest
from fakes import settings

from app.agent.persona import PROMPT_DIR, build_session_config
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
