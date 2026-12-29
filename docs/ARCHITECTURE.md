# The notebook, the terminal, and the Pi session

[Quick start](../README.md#quick-start) · [Architecture diagram](../README.md#architecture) · [Run profile](BASELINES.md) · [Acceptance checks](ACCEPTANCE.md)

Chat and the terminal are two views of the same Pi session. You can ask for a change in chat, inspect it in the terminal, and come back without losing the conversation. Starting a new chat gives you a fresh conversation in the same project directory.

## What each Launcher action does

| `ACTION` | What you supply | What you get |
| --- | --- | --- |
| `"runtime"` | Internet access for the pinned downloads and npm packages | Runtime Store with Node.js, CUDA libraries, llama.cpp, Pi, and `runtime-v3.json` |
| `"model"` | Internet access for two GGUF files from the same Meta revision | Model Store with the target model, the DFlash-2 draft model, and `model-v2.json` |
| `"doctor"` | Runtime Store and, optionally, Model Store | The server version, a Pi configuration check over RPC, and verification of any attached model files |
| `"chat"` | Both stores, two T4s, and an optional project or saved session | A workspace, a local inference server, and an interactive Pi session |

The [Launcher](../agent/launcher.py) unpacks the runtime into a temporary directory and reads the weights directly from the attached Model Store. The [store loader](../agent/stores.py) always checks the Runtime archives and defaults to complete SHA-256 verification of both weights. [Trusted mode](STARTUP.md#choose-a-verification-mode) explicitly skips weight integrity checks. The Launcher supplies the built widget. Pi preflight can run while llama-server loads, and the widget opens after both succeed. The [GGUF validator](../agent/gguf.py) checks the architecture, vocabulary, dimensions, and DFlash-2 settings. Startup stops if the draft model is missing or incompatible.

## Open a project

Set these options in the first code cell with `ACTION = "chat"`. Replace the example paths with the paths Kaggle shows under **Input**.

| Goal | `PROJECT` | `RESTORE` |
| --- | --- | --- |
| Start empty or resume the workspace already on disk | `None` | `None` |
| Copy a text project into a fresh workspace | `"/kaggle/input/my-project/src"` | `None` |
| Restore files and Pi history in a fresh session | `None` | `"/kaggle/input/my-backup/session.zip"` |

Imports skip symbolic links, binary files, and files over 512 KiB. A project can contain up to 1,024 imported files totaling 64 MiB. The import summary shows counts by reason and up to ten skipped paths. Edits apply to the working copy.

After an interrupted start, rerun with the same project or archive path. The local workspace takes precedence, even if the input at that path has changed. A different input path stops the launch. Clear both settings to resume and export the existing workspace before switching projects. Only the local workspace holds the source marker.

## Move between chat and the terminal

The widget uses Russian labels. The icons and shortcuts below work throughout a session.

| Control | Action |
| --- | --- |
| <kbd>Enter</kbd> · <kbd>Shift</kbd> + <kbd>Enter</kbd> | Send a message or insert a line break |
| <kbd>Esc</kbd> | Stop the current response |
| Paperclip | Include up to 12 KiB of UTF-8 text in the conversation |
| Terminal icon · <kbd>Alt</kbd> + <kbd>I</kbd> | Open Pi or return to chat |
| Split icon | Show both views at widths of at least 1,024 px |
| Plus sign · Clock | Start a conversation or search by title or ID. Use arrow keys and Enter to reopen one. |
| `/session` · `/tree` · `/compact` | Inspect the session, navigate its branches, or compact the context in Pi |

Chat shows up to 150 recent messages from the active branch. Expand the live reasoning block to see the model’s streamed reasoning and elapsed time. The chat preserves completed Markdown blocks as the answer grows. Tool cards show argument previews, the final result and changed lines for edits. Use the terminal for longer output. The footer shows Pi’s estimated token usage when available. Click it for session details.

If Jupyter disconnects, check the last prompt in the terminal after reconnecting before sending it again. A new Comm resumes Pi from local history. A running generation can be interrupted when the connection closes.

## Save and resume

1. Set `FINISH = True` in the last cell and run that cell alone. The Launcher closes Pi and llama.cpp, then writes a ZIP to `/kaggle/working/exports/`.
2. Download the ZIP and stop the Kaggle session. Background processes started by Bash can outlive a tool call.
3. In a fresh notebook session, attach the ZIP and both stores through **Add Input**. Set `RESTORE` to the ZIP path, leave `PROJECT = None`, and start `chat`.

> [!WARNING]
> Keep the ZIP private. It is unencrypted and can contain source code, prompts, model reasoning, and command output.

The [archive](../agent/state.py) holds up to 2,048 files totaling 128 MiB from `workspace/` and `sessions/`. It excludes hidden paths, common dependency directories, and some credential files. The Launcher verifies the archive manifest and file hashes before restoring the workspace.

## How a request reaches the model

1. [The server](../agent/server.py) listens on a free port on `127.0.0.1`. The Launcher waits for `/health` and checks the model ID through `/v1/models`.
2. [Pi](../agent/pi.py) loads [Oppi](../vendor/oppi/extension/oppi.ts) with `--extension`. Oppi supplies the system prompt and the `bash`, `read`, `edit`, and `write` tools. Pi calls the local OpenAI-compatible endpoint and handles replay of the server’s `reasoning_content` across turns.
3. [The terminal](../agent/tui.py) runs Pi in a pseudoterminal. Jupyter Comm carries binary frames with acknowledgments and a bounded queue. Clients without binary buffer support use Base64.
4. [The chat bridge](../agent/chat.ts) forwards prompts and cancellations to that Pi process. The [widget](../agent/ui/chat.js) renders the conversation from Pi’s active session branch.

The [archived 1.x design notes](https://github.com/Dedstate/kaggle-agent/blob/pre-original-oppi-1.1.1/docs/NEXT_RELEASE.md) describe the earlier notebook layout and toolset.
