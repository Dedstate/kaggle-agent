"""One validated inference profile shared by llama.cpp, Pi and Mini-Eval."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Inference:
    context: int = 16384
    reasoning: str = "low"
    reasoning_budget: int = 256
    cache_k: str = "f16"
    cache_v: str = "f16"
    max_tokens: int = 2048
    eval_tokens: int = 384

    def __post_init__(self):
        if any(
            type(n) is not int
            for n in (self.context, self.reasoning_budget, self.max_tokens, self.eval_tokens)
        ):
            raise ValueError("Token counts must be integers")
        if self.reasoning not in ("low", "medium", "high", "xhigh"):
            raise ValueError("Invalid Muse reasoning effort")
        if any(t not in ("f16", "q8_0", "q4_0") for t in (self.cache_k, self.cache_v)):
            raise ValueError("Unsupported KV cache type")
        if not (16384 <= self.context <= 1048576 and self.context % 256 == 0):
            raise ValueError("Use a context multiple of 256 from 16384 to 1048576")
        if not (
            0 <= self.reasoning_budget < self.eval_tokens <= self.max_tokens <= self.context // 4
        ):
            raise ValueError(
                "Expected 0 <= reasoning_budget < eval_tokens <= max_tokens <= context/4"
            )

    def compaction(self):
        # Pi 1.12 reserves another 4096 tokens when clamping provider output
        # (pi-ai/api/simple-options). Compact before reaching that margin.
        reserve = self.max_tokens + 4096
        return {
            "enabled": True,
            "reserveTokens": reserve,
            "keepRecentTokens": min(4096, (self.context - reserve) // 4),
        }
