# Command line, MCP and models

The desktop app is one way to use Do It. The same brain runs from a terminal (`do-it run`), serves other agents over MCP (`do-it mcp`), and takes any model.

## Command line

`make install` puts the `do-it` command in `.venv`. To install by hand instead:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"            # add ,voice for the microphone: ".[dev,voice]"
```

On Linux, see [the setup](linux.md#what-works-where) first. Then check your setup. `doctor` shows what Do It can reach, which API keys it can see (names only, never values) and which models answer, then lists what to fix in plain words:
```bash
do-it doctor
```

Dry run on your real screen. It prints the commands and the OS events they would cause, and injects nothing:

```bash
export OPENROUTER_API_KEY=...       # and OPENAI_API_KEY for the decision model
do-it run --dry-run --text "search for Jev in the browser" \
  --provider openrouter:anthropic/claude-haiku-5.5 --decider openai:gpt-6-luna
```

When the dry run looks right, go live. Do It asks you to confirm first. Press **Esc twice** within one second to stop everything; a click or key press of yours ends the run (moving the mouse does not).

```bash
do-it run --live --text "search for Jev in the browser" \
  --provider openrouter:anthropic/claude-haiku-5.5 --decider openai:gpt-6-luna
```

Talk instead of typing:

```bash
do-it run --voice --provider gemini:gemini-3.1-flash-lite           # microphone
do-it run --voice-file hello.wav --provider gemini:gemini-3.1-flash-lite
do-it replay runs/                                                  # timing table of the last run
```

| Command | What it does |
|---|---|
| `do-it app` | the desktop app, or `--talk-start`, `--talk-stop`, `--toggle-panel`, `--stop`, `--confirm`, `--quit` for the running one |
| `do-it run` | the agent loop in a terminal: `--text`, `--voice`, `--voice-file`, `--provider`, `--decider`, `--live` |
| `do-it doctor` | permissions, keys (names only) and providers, with the fix for each; `--ping` sends a tiny request to each |
| `do-it mcp` | MCP server over stdio, or `--http 127.0.0.1:8766`; `--live` lets the client click and type |
| `do-it serve` | the brain behind a local WebSocket (`ws://127.0.0.1:8765`) |
| `do-it profile` | what Do It knows about this desk, exactly as the models get it (`--json` for the structure) |
| `do-it replay` | a recorded run with its timing table |
| `do-it bench` | capture and provider latency |

## Use it from other agents (MCP)

`do-it mcp` serves MCP over stdio. For HTTP, set `DO_IT_MCP_TOKEN` to a random secret generated with `openssl rand -hex 32`, start `do-it mcp --http 127.0.0.1:8766`, and send `Authorization: Bearer <token>` on every request to `http://127.0.0.1:8766/mcp`. Put your provider keys in the environment the server starts in. If a client cannot find `do-it`, use the full path from `command -v do-it`.

Claude Code:

```bash
claude mcp add do-it -- do-it mcp
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.do-it]
command = "do-it"
args = ["mcp"]
```

Cursor (`.cursor/mcp.json`):

```json
{ "mcpServers": { "do-it": { "command": "do-it", "args": ["mcp"] } } }
```

Tools:

| Tool | What it does |
|---|---|
| `do_it_observe` | Latest screen frame plus label, mode and tasks |
| `do_it_run_task` | Start a task (`text`, `mode`, optional `provider` and `decider`); returns a task id |
| `do_it_task_status`, `do_it_tasks` | Follow one task or list them |
| `do_it_act` | Send command lines, validated and passed through the safety gate |
| `do_it_decide` | Ask the decision model typed questions about the current frame |
| `do_it_stop` | Stop the planner and cancel pending commands |
| `do_it_set_mode` | Switch between `dry-run`, `background` and `drive` while idle |

`do-it mcp` captures the screen itself. Without `--live` every command is a dry run; with it (Linux), the client clicks and types through the same safeguard, and Esc twice ends driving until you reconnect the server.

## Use any model

| Provider string | Uses |
|---|---|
| `openai:<model>` | OpenAI Responses API, streamed |
| `anthropic:<model>` | Anthropic Messages API, streamed |
| `gemini:<model>` | Google Gemini, streamed |
| `gemini-live:<model>` | Gemini Live API (audio and frames in) |
| `gemini-computer-use:<model>` | Gemini Computer Use, actions converted to commands |
| `openrouter:<model id>` | any model on OpenRouter, e.g. `openrouter:anthropic/claude-haiku-5.5` |
| `ollama:<model>`, `lmstudio:<model>`, `vllm:<model>`, `openai-compatible:<model>` | local or self-hosted servers |

Decision models (`--decider`): `openai:gpt-6-luna` (OpenAI Decisions API), `structured:<provider string>` (JSON answers from any provider above), `jev` (TypeSafe), `local` (offline heuristics, used when no key is set).

Keys are read from environment variables (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, ...) at call time and never written to disk. Use another variable name with `--key-env anthropic=MY_CLAUDE_KEY`. See `.env.example`.


## Gemini Live

Live mode keeps one realtime multimodal model connected: it hears you continuously, sees the screen as it changes (about one frame per second while you talk, fewer when idle) and acts through tool calls while you are still speaking. In the app, pick **Gemini Live** as the brain in Settings. It is separate from the `--live` flag, which only turns off dry-run.

- **Tools.** `act` runs command lines, `find` resolves a described target from the accessibility tree first and falls back to a grounding model, `check` asks the decision model whether something is done, `say` answers you, and `task` hands longer multi-step work to the regular planner.
- **Same safety.** Every action goes through the same safeguard as the rest of Do It, and Esc twice stops it.
- **Tool results.** Each call is answered once by its id: a call that a resumed session hands back gets its first answer again, so an act never runs twice. A backend with `act_frames` puts the frame an act settled on inside the act's result, masked like the video. Gemini has it off (`ACT_FRAMES` in `live/gemini.py`) until a real session shows the API accepts images in a function response. When the model says it is done but its last act changed nothing on screen and no `check` came after, Do It sends it one note per turn asking it to check first. Nothing is blocked.
- **Providers.** `live_provider` in the config: `gemini-live:<model>` (the default). `fake:fixture` runs offline for tests.

## Act grammar

One command per line; a line runs as soon as its newline arrives.

```
move X Y            click X Y [left|right|middle] [xN]     double X Y
drag X1 Y1 X2 Y2    scroll X Y DX DY                        type "text"
press KEY[+KEY]     hold KEY | release KEY                  wait MS
hold mouse [left|right|middle] | release mouse
inspect X Y W H     say "short spoken reply"                done "summary"
task add "..." | task activate ID | task done ID | note "..."
open "app"          focus "app or window title"
                    (start an installed app, or raise a window: one step, no typing)
point X Y ["label"]   circle X Y R   arrow X1 Y1 X2 Y2   highlight X Y W H
text "big text"       color NAME|#rrggbb                 clear
                      (draw on the overlay, never act)
```

Coordinates are screenshot pixels; the executor maps them to screen points.

The last line of an act may also hand Do It a standing order (`reflex ...`) that it runs by itself; see [standing orders](safety.md#standing-orders).
