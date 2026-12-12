"""Replay a frozen failed pytest command. The CLI uses no network or shell."""

from __future__ import annotations

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from mini_harness.context import CacheStableStrategy
from mini_harness.context.artifacts import ArtifactStore
from mini_harness.loop import AgentHarness, MockLLMClient, ScriptedTurn
from mini_harness.tools import ToolRegistry, register_builtin_tools
from mini_harness.types import ToolCallRequest

PROMPT = (
    "List all failing pytest tests by function name. For each, quote a short, specific "
    "fragment of the underlying error that explains the failure. Use only evidence "
    "from this run. Be concise."
)


def replay(log: str, arm: str, model):
    """Supply a budgeted client to measure actual model behavior on a trusted fixture."""
    if arm not in ("A", "B", "C"):
        raise ValueError(arm)

    def frozen(**kwargs):
        # Never execute a command, including any retries requested by the model.
        raise RuntimeError("exit status 1\n" + log.strip()[:50_000])

    class ReplayTools(ToolRegistry):
        def register(self, spec, handler, *args, **kwargs):
            if spec.name == "bash":
                super().register(spec, frozen)
            elif spec.name in ("read_file", "grep"):
                super().register(spec, handler, *args, **kwargs)

    class PrefixStore(ArtifactStore):
        def externalize(self, session_id, call_id, content, *, head_tail=False):
            return super().externalize(session_id, call_id, content, head_tail=False)

    class PreviewOnly(CacheStableStrategy):
        def display_failure(self, pointer, content):
            return pointer.format_pointer()

    first = MockLLMClient([ScriptedTurn(tool_calls=[
        ToolCallRequest(id="run", name="bash", input={"command": "pytest"})
    ])])

    class Relay:
        max_tokens = getattr(model, "max_tokens", 2048)

        def complete(self, request):
            if request.turn_index == 1:
                return first.complete(request)
            return model.complete(request)

    with TemporaryDirectory() as directory:
        root = Path(directory)
        tools = ReplayTools()
        register_builtin_tools(tools, root)
        strategy = CacheStableStrategy if arm == "C" else PreviewOnly
        context = strategy(root / ".artifacts")
        if arm == "A":
            context.artifact_store = PrefixStore(root / ".artifacts")
        return AgentHarness(llm=Relay(), tools=tools, context_strategy=context,
                            max_turns=6, workdir=root).run(PROMPT, session_id="p0")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("log", type=Path, help="local pytest stdout")
    log = parser.parse_args().log.read_text()
    for arm in "ABC":
        mock = MockLLMClient([ScriptedTurn(text="stop")])
        replay(log, arm, mock)
        result = mock.recorded_requests[0].messages[-1]["content"][0]
        print(arm, "chars", len(result["content"]), "full", log.strip()[:50_000] in result["content"])
