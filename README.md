<div align="center">

# Kaggle Agent

Run Pi and Oppi with Muse Glimmer 1.5 30B on two NVIDIA T4s in Kaggle.<br>
Chat and the terminal share one session. Inference runs locally through llama.cpp.

[![CPU checks](https://github.com/Dedstate/kaggle-agent/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Dedstate/kaggle-agent/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/Dedstate/kaggle-agent?label=release)](https://github.com/Dedstate/kaggle-agent/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-357a51)](LICENSE)
[![Kaggle hardware: two T4 GPUs](https://img.shields.io/badge/Kaggle-2%C3%97%20T4-1479b8)](docs/BASELINES.md)

**[Download the Launcher](https://github.com/Dedstate/kaggle-agent/releases/latest/download/Kaggle_Launcher.ipynb)** · [Quick start](#quick-start) · [Session guide](docs/ARCHITECTURE.md) · [Build and test](docs/ACCEPTANCE.md)

</div>

## Binary Comm TUI

Watch Oppi write and run `scores.py`, then follow the conversation into the Pi terminal.

![Oppi writes scores.py and runs it. The shell prints 90.0, and the same conversation opens in Pi.](assets/demo.gif)

*Recorded in Chromium with the Russian-language widget, a local Pi process, and [simulated model responses and Jupyter transport](tests/browser_smoke.py).*

## Quick start

> [!IMPORTANT]
> Use a private Kaggle notebook with **Kaggle Secrets disabled**. Bash runs with the permissions of the notebook container. Only open projects and inputs you trust.

1. **Import the [standalone Launcher](https://github.com/Dedstate/kaggle-agent/releases/latest/download/Kaggle_Launcher.ipynb) into Kaggle.** Keep `REF = "embedded"` for offline use after setup. The [source notebook](notebooks/Kaggle_Launcher.ipynb) fetches `main` from GitHub and needs Internet access.
2. **Prepare the two stores on CPU.** Make two copies of the notebook with Internet enabled. Set `ACTION = "runtime"` in one and `ACTION = "model"` in the other. Choose **Save & Run All** in each to create two reusable outputs.
3. **Check the setup on CPU.** In your working notebook, attach both outputs with **Add Input**. Set `ACTION = "doctor"` and run the first three code cells. Look for `Pi 1.2.0 + Oppi READY` and the paths to both verified GGUF files.
4. **Start a chat.** Select **2 × T4**, set `ACTION = "chat"`, and run the first three code cells again.

   > Write a Python script called `scores.py` that prints the mean of 84, 91, and 95. Run it and show me the output.

5. **Save your work.** Set `FINISH = True` in the last cell and run only that cell. Download the private ZIP from `/kaggle/working/exports/` before stopping the Kaggle session.

See the [session guide](docs/ARCHITECTURE.md) for project imports, keyboard shortcuts, and restoring a saved conversation.

**Faster startup with an already verified store.** Chat uses full SHA-256 by default. For the exact private, immutable Model Store version you verified with doctor, set `WEIGHT_CHECK = "trusted"` to skip the extra 17.57 GB pass. Size and GGUF metadata checks cannot verify integrity. Switch back to `"full"` when inputs change. The new Launcher accepts existing Model v2 and Runtime v3 outputs. Rebuild only the Runtime to get its smaller Pi archive and bundled offline `fd` and `rg`. Existing Runtime v3 inputs still work, but may be missing those commands.

After the first reply, run `session.timings()`. See [the two-T4 measurement protocol](docs/STARTUP.md) for the automated first-answer test, parallel hashing, mmap, warmup and the [local Runtime measurements](docs/STARTUP.md#local-validation).

## Target configuration

| Component | Setting |
| --- | --- |
| Hardware | Kaggle · 2 × NVIDIA T4 · 16 GB per GPU · CUDA 12.8 |
| Models | Muse Glimmer 1.5 30B INT4 (Q4_K) + DFlash-2 |
| Inference | llama.cpp b13735 · one slot · 1:1 layer split |
| Context | 262,144 tokens (256K) · F16 KV cache for both models |
| Generation | High reasoning effort · up to 32,768 tokens per response, including reasoning |
| Agent | Oppi `7524422` · Pi 1.2.0 from Oppi’s lockfile · Node.js 22.22.2 |

CPU checks cover the Launcher, agent tools, and browser interface. GPU memory use and throughput at 256K on two T4s remain unverified. See the [pinned versions and test results](docs/BASELINES.md).

## Architecture

```mermaid
flowchart LR
    L[Launcher] --> M[Model Store]
    L --> R[Runtime Store]
    M --> S["llama.cpp + DFlash-2"]
    R --> S
    R --> P["Pi + Oppi"]
    S <-->|localhost| P
    P <-->|Jupyter Comm| T[Binary Comm TUI]
```

| Decision | Why it matters |
| --- | --- |
| Keep weights and runtime in separate Kaggle outputs | You can rebuild the runtime without downloading 17.57 GB of weights again. |
| Load the upstream Oppi extension unchanged | Oppi supplies the system prompt and four tools. Pi manages the agent loop, compaction, history, sessions, and reasoning replay. |
| Show a running indicator until a tool finishes | Oppi emits no `tool_execution_update` events. The chat displays the command output when it receives the final `toolResult`. |

## Repository layout

| Path | Contents |
| --- | --- |
| [notebooks/](notebooks/) · [scripts/](scripts/) | Launcher notebook and standalone build script |
| [agent/](agent/) · [agent/ui/](agent/ui/) | Store preparation, process management, Jupyter transport, and chat widget |
| [vendor/oppi/](vendor/oppi/) · [package-lock.json](package-lock.json) | Upstream Oppi extension and pinned Pi dependencies |
| [tests/](tests/) | CPU integration tests and Chromium smoke test |
| [docs/](docs/) · [assets/](assets/) | Session guide, acceptance checks, run profiles, and demo |

## Acknowledgments

[Hugging Face Oppi](https://github.com/huggingface/oppi) provides the prompt and tools for [Pi](https://github.com/earendil-works/pi). [llama.cpp](https://github.com/ggml-org/llama.cpp) runs [Meta’s Muse Glimmer models](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF), and [xterm.js](https://github.com/xtermjs/xterm.js) renders the terminal.

The project uses the [MIT license](LICENSE). The bundled Oppi extension retains its [Apache 2.0 license](vendor/oppi/LICENSE). See the model card for the terms that apply to the weights.
