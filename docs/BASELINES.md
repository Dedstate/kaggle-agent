# Run profile and test results

[Quick start](../README.md#quick-start) · [Session guide](ARCHITECTURE.md) · [Acceptance checks](ACCEPTANCE.md)

The target is a 256K context window on two Kaggle T4s. The CPU and browser checks below exercise the software stack. A run with both models on the target GPUs is still pending.

## What has been verified

| Environment | Result |
| --- | --- |
| CPU · Pi 1.2.0 and Oppi with a simulated OpenAI-compatible endpoint | All four tools ran. Pi resumed a session and replayed reasoning from a previous turn. |
| CPU · Runtime Store v3 without model weights | `doctor` ran the b13735 server binary and read Pi’s configuration over RPC. |
| Chromium · simulated Jupyter transport and model responses | The widget exchanged binary frames and acknowledgments, displayed file writes, reopened history, and interrupted a response. |
| Kaggle · 2 × T4 · 256K · F16 KV cache | Generation quality, VRAM use, and throughput have yet to be measured with this profile. |

## Pinned configuration

| Component | Setting | Reference |
| --- | --- | --- |
| Host | Kaggle, Linux x86-64, 2 × NVIDIA T4 with 16 GB each, CUDA 12.8 | [Device check](../agent/server.py) |
| Target model | Muse Glimmer 1.5 30B INT4 (Q4_K), 15,686,273,440 bytes | [Meta GGUF revision `916bf4e`](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF/tree/916bf4e6737f6e99751310a7d4c569f21da516aa) |
| Draft model | DFlash-2 INT4 (Q4_K), 1,883,980,192 bytes, block size 16, up to 15 draft tokens | [File names and SHA-256 hashes](../agent/stores.py) |
| Server | [llama.cpp b13735](https://github.com/ggml-org/llama.cpp/releases/tag/b13735), Flash Attention, one slot, 1:1 layer split | [Server command](../agent/server.py) |
| Context | 262,144 tokens, F16 keys and values for both models | [Inference settings](../agent/inference.py) |
| Generation | High reasoning effort, 32,768 tokens per response including reasoning | [Pi configuration](../agent/pi.py) |
| Batching and sampling | Batch 512, microbatch 256, temperature 1.0, `top_p` 0.95, `top_k` 64, `min_p` 0 | [Server flags](../agent/server.py) |
| Agent | Node.js 22.22.2, Pi 1.2.0, Oppi [`7524422`](https://github.com/huggingface/oppi/tree/75244224628a5881d79fd652ff1b0133a7308c80) | [Upstream lockfile](https://github.com/huggingface/oppi/blob/75244224628a5881d79fd652ff1b0133a7308c80/lock/package-lock.json) |

## Reproduce a run

Use the same Launcher revision to prepare both stores and run the session. Record the Git commit, notebook SHA-256, both store manifests, NVIDIA driver version, input project, and exact prompt. Sampling can produce different answers even when the configuration is identical.

**When to rebuild the runtime.** The root `package.json` and `package-lock.json` match Oppi’s `lock/` directory byte for byte. The terminal uses a [separate lockfile](../agent/ui/package-lock.json). Rebuild the Runtime Store if either lockfile changes.

**Upgrading from 1.x.** Build Runtime Store v3. You can reuse Model Store v2 if it contains the two GGUF files listed above. Run [the CPU preflight check](ACCEPTANCE.md#kaggle-acceptance) before switching to GPUs.

## Earlier measurements

Earlier runs used different models, context sizes, or Pi versions. Each result applies only to the configuration in its row.

| Run | Setup | Observation |
| --- | --- | --- |
| [B1 and B2](https://github.com/Dedstate/kaggle-agent/blob/pre-original-oppi-1.1.1/BASELINES.md) | Heretic Q5_K_M, 16K, Pi 1.12.0, one Kaggle session | B1 passed 5 of 7 checks with two telemetry items open. B2 passed all 4 checks. |
| [1.0.0 on CPU](https://github.com/Dedstate/kaggle-agent/blob/pre-original-oppi-1.1.1/ACCEPTANCE.md) | Official GGUF pair, prompt `317 + 29` | The model answered `346` and accepted 28 of 45 draft tokens. |
| [1.1.0 on CPU](https://github.com/Dedstate/kaggle-agent/blob/pre-original-oppi-1.1.1/ACCEPTANCE.md) | 16K F16 and 24K Q8_0, low reasoning effort | Both runs returned `346` and accepted 28 of 45 draft tokens. |

The [archived notebooks](https://github.com/Dedstate/kaggle-agent/tree/pre-original-oppi-1.1.1/notebooks) preserve the B0–B3 experiments and Workbench.
