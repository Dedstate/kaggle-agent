# Measure chat startup on Kaggle

**Use `first_answer_at` as the primary result.** It measures seconds from the first line of the third code cell to the first nonempty Pi answer text at the Python bridge. It includes device checks, store discovery, workspace setup, server startup, widget connection, Pi startup, prefill and any preceding reasoning. Pi streams chunks that can contain multiple tokens. Browser paint and the earlier bootstrap cell (`code_load`) are separate. Manual runs include typing time.

## Choose a verification mode

| `WEIGHT_CHECK` | What happens before llama-server opens either GGUF |
| --- | --- |
| `"full"` (default) | Read and verify both pinned SHA-256 digests in sequence. |
| `"parallel"` | Read both files simultaneously, one independent SHA-256 per file. This can compete for Kaggle Input bandwidth. |
| `"trusted"` | Skip both full-file reads. The Launcher checks the pinned manifest entries, filenames, sizes and compatible GGUF metadata. **This cannot detect same-size tensor corruption.** |

Use `"trusted"` only for your own immutable Model Store output version after verifying both files with `doctor` in a separate CPU session. Record and pin that version in Kaggle. The Launcher cannot tell if you reattached a different version under the same path. Switch back to `"full"` whenever the input changes or its provenance is uncertain. Model preparation and doctor still use full SHA-256. Runtime archive checks apply in every mode.

## Run a paired test

1. Use private notebooks with Secrets disabled, the same Model v2, the same original Runtime v3, no project or restore, Internet off and two T4s. Keep both input version IDs. Download the [control](https://github.com/Dedstate/kaggle-agent/releases/download/2.2.0/Kaggle_Control.ipynb) and [Launcher](https://github.com/Dedstate/kaggle-agent/releases/download/2.2.0/Kaggle_Launcher.ipynb). The control runs [89fbcbe](https://github.com/Dedstate/kaggle-agent/commit/89fbcbe0c1af762aea5d537c34a980229976d4d0) with the same timing probes, verbosity and automatic prompt. To rebuild it from a full clone of this release, run `python scripts/build_control.py releases/Kaggle_Control.ipynb`.
2. Allocate a fresh Kaggle VM per cold trial. Set `ACTION = "chat"`, `REF = "embedded"` and `BENCHMARK = "cold"`. Run the first three code cells. Do not preview or verify the files on that VM first. A fresh VM is a proxy for cold local cache. Kaggle's upstream cache is outside the notebook's control.
3. Keep the widget open. As soon as the empty Pi chat signals readiness the bridge sends one [fixed arithmetic prompt](../agent/profiling.py) through the normal Pi + Oppi channel. Wait for the answer and check for `346`. Normal chat with `BENCHMARK = None` never sends a prompt automatically.
4. Save the evidence below **before finishing or restarting**. Set `FINISH = True` and run the last cell. For the paired repeat keep the VM and inputs, set `BENCHMARK = "repeat"`, and rerun the first three cells. This starts fresh processes and extracts a new runtime with the previous filesystem cache potentially still present. A second prompt in an existing server would measure a different workload.
5. Rotate the order of the configurations across at least three fresh VMs per configuration. Compare medians and ranges separately for cold and repeat runs. Keep failed attempts, OOMs, unexpected tool calls and missing DFlash activation visible. Check answer quality and long-context stability separately before adopting a different default.

| Trial | Notebook | Runtime | Weight check | Load mode | Warmup |
| --- | --- | --- | --- | --- | --- |
| Original | Control | original | full | auto | True |
| Scheduling and extraction | Launcher | original | full | auto | True |
| Parallel SHA | Launcher | original | parallel | auto | True |
| Trusted input | Launcher | original | trusted | auto | True |
| Smaller archive | Launcher | rebuilt | trusted | auto | True |
| Map weights | Launcher | rebuilt | trusted | mmap | True |
| Read weights | Launcher | rebuilt | trusted | none | True |
| Defer warmup | Launcher | rebuilt | trusted | auto | False |

Use the same check in the last five rows. Use `full` for all five if the input is untrusted. Keep the control on its original Runtime. The new Launcher reads both v3 variants, while the old Launcher expects the original two lock entries. Rebuilding the Model Store is unnecessary.

## Save each run

Run this in a new cell after the first turn. Download the resulting directory before releasing the VM. Logs can contain private paths or prompt data.

```python
import json, shutil, uuid
from pathlib import Path
from agent.stores import find_stores

result = session.timings()
print(result)
run = session.output / ("startup-" + result["cache_label"] + "-" + uuid.uuid4().hex[:8])
run.mkdir()
(run / "timings.json").write_text(json.dumps(result, indent=2))
shutil.copy2(session.output / "llama.log", run)
for manifest in find_stores(Path("/kaggle/input")):
    shutil.copy2(manifest, run)
print(run)
```

- Check `turn_status`, `first_delta_at` (includes reasoning), `first_reasoning_at`, `first_answer_at`, `prompt_to_answer` and `turn_end_at`. Missing events stay unknown. Compare prompts with the same `prefill_tokens` and record `first_prefill`, `decode_tps`, `draft_generated` and `draft_accepted` when reported.
- Durations overlap. Compare `weights_sha256` with `model_sha256` and `draft_sha256`. Compare `server_start_at` and `server_ready_at` with `runtime_unpack`, `workspace`, `pi_preflight`, `widget_sent_at`, `comm_open_at`, `chat_ready_at` and `prompt_at`. Only keys ending in `_at` share the chat-cell origin. `server_ready` measures server startup alone.
- [b13735](https://github.com/ggml-org/llama.cpp/blob/b13735/common/arg.cpp) uses `--load-mode mmap` and `--load-mode none`. Check the effective target and draft modes in `llama.log`. Compare each `*_tensor_to_context` window, which includes tensor loading and setup, with `server_peak_rss_mib` (Linux VmHWM), `min_available_mib` (host memory) and each `gpu*_peak_mib` (device-wide usage). One-second samples through the first turn can miss short spikes. Keep the driver, starting usage, sample count and any sampling error.
- Benchmark mode enables verbosity 4. Check `buffers_mib`, target and draft `*_reserve` (first scheduler reserve in seconds), both CUDA devices, F16 KV and 262144 context in the log. Shared buffers can appear more than once. `model_load` includes target setup through draft load start. `warmup_to_draft` includes the gap from the [warmup marker](https://github.com/ggml-org/llama.cpp/blob/b13735/common/common.cpp) through that same boundary. It is an upper bound on warmup within the logged interval. `dflash_init` includes draft loading and slot setup. `dflash_to_slots` starts at the DFlash implementation marker. Neither isolates a single kernel.
- `WARMUP = False` adds `--no-warmup`. Check whether savings at server readiness persist through the first answer or move to the first request. The default stays on pending two-T4 evidence.

## Local validation

On a Linux AMD EPYC 9V45 host with two CPU cores of quota, 8 GiB RAM, Python 3.12.14 and Node 22.22.2, three cycles ran the rows below in order. Each call to `stores.unpack_runtime` used a fresh directory, real verified b13735 CUDA and Node archives, and a real Pi archive. The OS cache was left alone. Server version and Pi RPC checks ran separately after each sample.

| Loader and Runtime | Unpack samples (s) | Median (s) |
| --- | --- | --- |
| 89fbcbe, original v3 | 8.633, 9.163, 8.559 | 8.633 |
| Updated, original v3 | 5.564, 5.653, 5.184 | 5.564 |
| Updated, rebuilt v3 | 4.344, 4.778, 4.162 | 4.344 |

The local `pi.tgz` went from 31,213,237 bytes and 17,000 entries to 17,507,638 bytes and 8,008 entries. The widget already bundles xterm and addon-fit. The runtime skips their separate install, source maps and TypeScript declarations. The root npm lock, Pi code, Oppi extension and widget are unchanged. Chromium and the tool loop passed with the reduced tree and scripted model replies. These measurements exclude weight I/O, Kaggle storage, GPU initialization and generation. No two-T4 speedup has been established.
