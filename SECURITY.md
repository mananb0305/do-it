# Security

Do It can see your screen and, in the desktop app or in `--live` mode, control your mouse and keyboard. Treat it like any tool with those powers.

## Reporting a vulnerability

Please report privately to the maintainers (open a private security advisory at https://github.com/mananb0305/do-it/security/advisories/new). Do not open a public issue for vulnerabilities. We aim to reply within 7 days.

## What the project guarantees

- **Dry-run by default.** Nothing is injected unless you pass `--live` and confirm at the prompt.
- **Kill switch.** Esc twice within 1 s stops the run and releases held keys. Real mouse or keyboard input pauses the agent. `--live` refuses to start if the listen-only input tap cannot be installed.
- **Confirmation for irreversible actions.** Sends, deletes, purchases and similar actions need a terminal confirmation in live mode. See the Safety section of the README.
- **No remote telemetry.** Timing logs are local JSONL files under `runs/`. Nothing is sent anywhere except the model and decision providers you configure.
- **No keys on disk.** Keys are read from environment variables at call time. Config files only name the variable. Logs record variable names, never values. Provider error messages are reduced to the error text.
- **Pinned dependencies.** Exact versions in `pyproject.toml`.

## What you should know

- Screenshots of your screen are sent to the model provider you choose, and to the decision provider for verification checks. Use a local server (`ollama:`, `lmstudio:`) if that is not acceptable.
- `runs/*.jsonl` contains the prompts, typed text and model output. Keep it private.
- List apps Do It must never act on in `protected_apps`.

## Known limits of the safeguard

These are left as they are, on purpose.

- Typing a sentence after a Tab in a mail window is refused with advice (click the field first), because the keyboard may be on a button.
- Labels in other languages are only understood in the windows the rules mark (mail, chat, checkout, feed); elsewhere the label the model writes is taken as it is.
- `alt+space` and `alt+f2` show a card on a desk whose binds do not include them, because other desktops use them to run a command.
- A secret split over `type` lines in words the rules do not know still passes; only digits, key shapes and password or code phrases are joined across pieces. A long number typed one key at a time stops at twelve digits, so those twelve are typed.
- Pieces of a number join up only in one field: Tab, Enter, a line break at the end of a text, a click or another window ends the run (so a sheet or a form can be filled). A card number split by Tab or a click over several boxes therefore passes this check.
- A drag that is held, moved and let go is judged by the second model from a picture of the place where it is let go, not by a rule; in test mode only a file manager is refused outright.
- Keys and text are bound to the window that was judged, not to its title: a page that changes inside the same window (another tab, another channel) is the same window.
