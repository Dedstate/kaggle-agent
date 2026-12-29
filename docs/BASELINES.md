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

## 2.2.0 chat startup

See [startup measurements and the Kaggle protocol](STARTUP.md) for Runtime extraction results and the first-answer test. The next section describes the older 2.1.0 loader.

## 2.1.0 startup measurements

The median time to unpack a real Runtime v3 and hash two sparse files fell from **30.830 s to 14.778 s** on this CPU host. This measures part of startup. Kaggle Input throughput, actual GGUF metadata parsing and GPU inference are outside the comparison.

| Phase, seconds | [Before](https://github.com/Dedstate/kaggle-agent/commit/2bcdec386f6afb0acfc3d7851c06ab207a7892f3) | 2.1.0 |
| --- | ---: | ---: |
| Embedded bootstrap, including Python imports | 0.053 | 0.053 |
| Verified Runtime extraction alone | 12.493 | 8.813 |
| Pi configuration and preflight alone | 0.748 | 0.362 |
| Runtime extraction during paired benchmark | 13.214 | 10.059 |
| SHA-256 during paired benchmark | 16.127 | 14.777 |
| Paired wall time, excluding Pi | 30.830 | 14.778 |

All values are medians of three runs. The Linux host used an AMD EPYC 9V45, a two-CPU quota, 8 GiB RAM, Python 3.12.14 and the pinned Node 22.22.2. Each run used a fresh extraction directory. The OS page cache was left alone. Bootstrap used fresh Python processes and the embedded notebook cell, without a GitHub transfer. The built widget increases the notebook size. Its dependencies no longer have to be assembled at display time.

The paired test alternated revisions. Each run hashed fresh, zero-filled sparse files of 15,686,273,440 and 1,883,980,192 bytes. Both digests matched across all six runs. Total times were 34.571, 25.848, 30.830 s before and 15.858, 14.778, 13.489 s after. Sparse reads avoid physical weight transfers. The timings cannot predict the savings on Kaggle. Phases overlap and their medians do not add up to the median wall time.

To reproduce, set `RUNTIME` to an absolute path containing the prepared store. Use a sparse-capable local filesystem and the same store for both revisions.

```sh
git worktree add --detach ../ka-before 2bcdec3
for run in 1 2 3; do
  PYTHONPATH=../ka-before python scripts/bench_start.py "$RUNTIME" --serial
  PYTHONPATH=. python scripts/bench_start.py "$RUNTIME"
done
```

The Launcher discovers both manifests in one traversal. It hashes each complete GGUF at every start while unpacking the runtime. Two workers verify and extract the pinned archives from their in-memory bytes, holding up to about 801 MiB of compressed data together. The Node archive only needs its executable. The separate Pi archive retains the safe extraction filter. Preflight checks the installed package version and executable path, then launches Pi once for the RPC check. The original Oppi sources, both store formats, lockfiles and model flags are unchanged.

### Measuring a real Kaggle session

For the new Launcher follow [the paired comparison](STARTUP.md#run-a-paired-test). For 2.1.0 record the printed `code_load` and stage timings. After the first complete answer, run `session.timings()` in a new cell before finishing. Values are seconds except `prefill_tokens`. No synthetic generation runs at startup.

- `runtime_unpack` covers archive checks and extraction. `weights_sha256` covers both files. `gguf_metadata` is separate. `stores_wall` measures the overlapping work.
- `pi_preflight` covers the configuration check. `server_ready` ends once health and model identity pass.
- [b13735 log markers](https://github.com/ggml-org/llama.cpp/blob/b13735/tools/server/server-context.cpp) delimit `model_load` from target load to draft load. `dflash_init` starts at draft load and ends at the slot prompt-sharing decision after speculative setup. It requires the `draft-dflash2` implementation marker and includes draft loading and slot setup.
- `first_prefill` uses the first reported `prompt eval time` from llama.cpp. Missing boundaries stay `None`. Check the raw log for DFlash activation and draft acceptance. These timings alone cannot establish that the draft model was used successfully.

CPU checks passed with 32 tests and no skips. The standalone notebook ran `doctor` with the real Runtime v3 and no model attached. Chromium 156 ran the actual Pi PTY with scripted model responses and simulated Jupyter Comm. The extended checks cover reasoning, Markdown block identity, edit diffs, history, split and mobile views, prompt acknowledgments, disconnects, cleanup and cancellation.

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

**When to rebuild the runtime.** The root `package.json` and `package-lock.json` match Oppi’s `lock/` directory byte for byte. Rebuild Runtime when the Pi lock changes. The [UI lock](../agent/ui/package-lock.json) is for widget builds. The new Launcher also accepts the original v3 manifest with both locks. Rebuild Runtime v3 once to bundle pinned fd 10.5.2 and ripgrep 16.0.0 (both upstream static x86-64 binaries, digest-checked at preparation and startup).

**Upgrading from 1.x.** Build Runtime Store v3. You can reuse Model Store v2 if it contains the two GGUF files listed above. Run [the CPU preflight check](ACCEPTANCE.md#kaggle-acceptance) before switching to GPUs.

## Earlier measurements

Earlier runs used different models, context sizes, or Pi versions. Each result applies only to the configuration in its row.

| Run | Setup | Observation |
| --- | --- | --- |
| [B1 and B2](https://github.com/Dedstate/kaggle-agent/blob/pre-original-oppi-1.1.1/BASELINES.md) | Heretic Q5_K_M, 16K, Pi 1.12.0, one Kaggle session | B1 passed 5 of 7 checks with two telemetry items open. B2 passed all 4 checks. |
| [1.0.0 on CPU](https://github.com/Dedstate/kaggle-agent/blob/pre-original-oppi-1.1.1/ACCEPTANCE.md) | Official GGUF pair, prompt `317 + 29` | The model answered `346` and accepted 28 of 45 draft tokens. |
| [1.1.0 on CPU](https://github.com/Dedstate/kaggle-agent/blob/pre-original-oppi-1.1.1/ACCEPTANCE.md) | 16K F16 and 24K Q8_0, low reasoning effort | Both runs returned `346` and accepted 28 of 45 draft tokens. |

The [archived notebooks](https://github.com/Dedstate/kaggle-agent/tree/pre-original-oppi-1.1.1/notebooks) preserve the B0–B3 experiments and Workbench.
