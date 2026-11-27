"""Token usage of an agent run, as stored on its case event (`usage`).

Pass a fresh `RunUsage()` into `agent.run(..., usage=...)`: PydanticAI adds every model request
to it as the run goes, so the tokens a FAILED run consumed are known too (what the work cost
includes the runs that did not succeed).
"""

from __future__ import annotations

from pydantic_ai.usage import RunUsage


def usage_dict(usage: RunUsage) -> dict[str, int]:
    return {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "requests": usage.requests,
    }
