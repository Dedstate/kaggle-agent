# Build and test the Launcher

[Quick start](../README.md#quick-start) · [Run profile and results](BASELINES.md) · [Session guide](ARCHITECTURE.md)

Start on CPU to check the notebook, Pi, Oppi, and the browser interface. The [Kaggle checklist](#kaggle-acceptance) covers model loading and inference on two T4s.

## Standalone Launcher

The [source notebook](../notebooks/Kaggle_Launcher.ipynb) fetches code from GitHub at startup. Leave `REF = "main"` to follow the current branch or set it to a full commit SHA to pin a revision.

For offline sessions, download [Kaggle_Launcher.ipynb](https://github.com/Dedstate/kaggle-agent/releases/latest/download/Kaggle_Launcher.ipynb) and keep `REF = "embedded"`. You still need Internet access to prepare both stores.

To build the same notebook locally, run this command from the root of a clean checkout at the desired revision.

```sh
python scripts/release.py releases/Kaggle_Launcher.ipynb
```

The [build script](../scripts/release.py) bundles files from the working tree and records the bundle’s SHA-256 and the current Git commit. It prints a separate SHA-256 for the finished notebook. Local edits affect the bundle even when the commit stays the same.

## CPU checks

Use Linux x86-64, Python 3.12, and Node.js 22.22.2. Run the following commands from the repository root. You can leave the model weights on Kaggle.

```sh
python -m pip install 'ipython>=8,<10'
npm ci --ignore-scripts --no-audit --no-fund
npm ci --prefix agent/ui --ignore-scripts --no-audit --no-fund
npm ci --prefix scripts --ignore-scripts --no-audit --no-fund
node scripts/build.mjs --check
test -x node_modules/.bin/pi
python -m unittest discover -s tests -v
```

After editing the widget, run `node scripts/build.mjs` and commit the regenerated `agent/ui/widget.js`. The separate scripts lockfile pins esbuild for maintainers. Both notebook modes load the same checked-in widget offline.

Check the summary for skipped tests. The integration tests need the Pi executable. The suite verifies the upstream Oppi extension and both files from its `lock/` directory, runs Pi against a local model stub, and checks the pseudoterminal, ZIP round trip, and embedded notebook files.

### Browser smoke test

```sh
python -m pip install playwright
python -m playwright install chromium
PYTHONPATH=. python tests/browser_smoke.py
```

The [test](../tests/browser_smoke.py) opens the widget in Chromium. Look for `Browser smoke passed`, `binary_buffers` set to `True`, and `inflight_bytes` at zero. The [demo](../assets/demo.gif) uses the same setup with a scripted request to create and run `scores.py`. Frame timing is adjusted for readability.

## Kaggle acceptance

Use a private notebook with **Kaggle Secrets disabled**. Follow the [quick start](../README.md#quick-start) to prepare the stores.

- [ ] **Check the inputs on CPU.** Attach exactly one output containing `runtime-v3.json` and one containing `model-v2.json`. Run `doctor`. Confirm the llama-server version, `Pi 1.2.0 + Oppi READY`, and paths to both verified GGUF files.
- [ ] **Check the server on two T4s.** Select **2 × T4** and start `chat`. Record the Launcher revision, driver version, and available VRAM on each GPU. Compare `/kaggle/working/llama.log` with the [run profile](BASELINES.md#pinned-configuration). Confirm both models loaded, both GPUs are in use, and the server reports 256K context, F16 KV cache, and DFlash-2.
- [ ] **Measure the first turn.** Follow the [paired cold and repeat protocol](STARTUP.md). Run the same prompt on three fresh sessions per configuration. Record [startup phases](BASELINES.md#measuring-a-real-kaggle-session) from `session.timings()`, peak VRAM per GPU, prefill and decode rates, draft tokens proposed and accepted, and any OOM or fallback. Check long-context generation separately at the target 256K configuration.
- [ ] **Run a tool.** Ask the agent to create and run `scores.py` to print the mean of 84, 91, and 95. Expand the Bash output and check that the result is 90.
- [ ] **Switch views.** Open the terminal, then press <kbd>Alt</kbd> + <kbd>I</kbd> to return to chat. Confirm that the same conversation is visible.
- [ ] **Check session controls.** Interrupt a response, start a new chat, and reopen the previous conversation from history. After output stops, inspect `session.term.get_stats()` for frame acknowledgments and an empty send queue.
- [ ] **Exercise the Kaggle interface.** Verify live reasoning, an edit diff and a single conversation in split view. Interrupt startup after import, rerun with the same settings, and check local edits. Disconnect and reconnect the notebook client. Check the warning, session identity and absence of duplicate prompts.
- [ ] **Restore the project.** Set `FINISH = True`, run the last cell, download the ZIP, and stop the session. In a fresh session, [restore the ZIP](ARCHITECTURE.md#save-and-resume) and check for both `scores.py` and the conversation.

## Release workflow

[GitHub Actions](../.github/workflows/ci.yml) runs the CPU tests, builds the standalone notebook, and keeps the artifact for seven days. Publishing a release from a tag that includes this workflow also attaches the tested notebook to the release. The generated `releases/` directory stays out of Git.

If an attachment is missing, check out the release tag in a clean working tree, rebuild the notebook, and run `gh release upload "$TAG" releases/Kaggle_Launcher.ipynb` with `TAG` set to that tag.

### Archived releases

[Launcher 2.0.0](https://github.com/Dedstate/kaggle-agent/releases/tag/2.0.0) predates the current workflow. Its [standalone notebook](https://github.com/Dedstate/kaggle-agent/raw/refs/tags/2.0.0/releases/2.0.0/Kaggle_Launcher.ipynb) has Russian instructions. The chat footer in that version says 16K, while the session panel shows the configured 262,144 tokens. Current builds read the footer value from the active profile.

| Item | Value |
| --- | --- |
| Source commit before the notebook was added | `9790095e423635ebbc6ef3007359a064cda473c1` |
| Notebook SHA-256 | `ae1bb053b68b27a422f402f5648cbab4d4b718b306a13b289e5a92dc6e83b0be` |

The [1.x acceptance notes](https://github.com/Dedstate/kaggle-agent/blob/pre-original-oppi-1.1.1/ACCEPTANCE.md) cover the previous notebooks and tools.
