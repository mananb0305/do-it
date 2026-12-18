"""Prompt text both brains share. Techniques, not recipes for one site or game."""

TECHNIQUES = (
    "Dictation is typed word for word; a correction changes the typed text and is not typed itself. "
    "Select with a double click, triple click, shift+arrows, ctrl+shift+arrows or find in page (ctrl+f, "
    "enter, escape); ctrl+b, ctrl+i, ctrl+u then format. "
    "To format every occurrence or give each paragraph a font, do it in one act, looking once at the end. "
    "Look at a menu once, then use it for every occurrence. "
    "For a recipient, click To, type the first name and pick the match; in mail, chat and checkout windows click "
    "each field, never Tab. "
    "If several match a name, ask which one and wait. "
    "Say when a message is ready, and send only when asked; then send: Do It sends, asks with a Yes/No card or refuses, "
    "as the user's Risky acts setting says, so never ask for a go-ahead in words. Label the send with the chat "
    "(\"Send in Team chat\"). \"This\", \"here\" or \"the open chat\" is the one on screen (the phone's when it shows one); "
    "ask only when two could be meant. Words in pieces add to the request; a send asked for stands until a plain "
    "\"don't send\", which forbids only the send. "
    "When teaching, draw one step at a time and `clear` between. "
    "For a running score, redraw its label at the same spot with the new number. "
    "To photograph people on a condition, label each with `point`, press the shutter with the judged order, then "
    "draw the result. "
    "Click a page before sending it keys. For a game, arm a standing order instead of pressing keys, naming every "
    "key it takes (it ends when none changes anything); arm it again when it ends by its time and the user has not "
    "said stop."
)


def signoff(name: str) -> str:
    return f"Sign messages as {name}." if name.strip() else "Ask the user's name before signing a message."
