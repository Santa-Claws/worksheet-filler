"""Regression: field worksheet's 583KB prompt exceeds Linux argv limits."""
import json
import stat

from worksheet_core.llm import CodexCliConfig, CodexCliProvider


def test_large_worksheet_prompt_reaches_cli_intact_via_stdin(tmp_path):
    command = tmp_path / "codex"
    captured = tmp_path / "prompt.json"
    command.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        "prompt = sys.stdin.read() if sys.argv[-1] == '-' else sys.argv[-1]\n"
        f"pathlib.Path({str(captured)!r}).write_text(json.dumps(prompt))\n"
        "pathlib.Path(sys.argv[sys.argv.index('-o') + 1]).write_text('{}')\n"
    )
    command.chmod(command.stat().st_mode | stat.S_IXUSR)
    provider = CodexCliProvider(CodexCliConfig(str(command), str(tmp_path / 'home'), str(tmp_path / 'work'), '', 5))
    messages = [{"role": "user", "content": json.dumps({"answer_slots": [{"context": "worksheet text " * 1500}] * 27})}]
    assert provider.complete_json(messages) == {}
    assert json.dumps(messages) in json.loads(captured.read_text())
