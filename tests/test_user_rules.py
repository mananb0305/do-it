"""The user's own rules: how a sentence is understood, and what each understood rule covers."""
import pytest

from do_it.safety.user_rules import BUDGET, ENV, HEADING, Known, UserRules, compile_rules, covered, understand

KNOWN = [Known("Firefox", frozenset({"firefox", "orgmozillafirefox"})), Known("Kate", frozenset({"kate", "orgkdekate"})),
         Known("KDE Connect SMS", frozenset({"kdeconnectsms", "orgkdekdeconnectsms"}))]


@pytest.mark.parametrize("text, apps, files, folders, caption", [
    # the user's two examples
    ("Never open my WhatsApp", ("WhatsApp",), (), (), "Blocks the app: WhatsApp"),
    ("do not open any env file from any notepad or anything", (), ENV, (), "Blocks files matching: .env, .env.*, *.env"),
    ("Don't open any .env file", (), ENV, (), "Blocks files matching: .env, .env.*, *.env"),
    ("Don’t open .env", (), ENV, (), "Blocks files matching: .env, .env.*, *.env"),
    ("Don't open .env.local", (), (".env.local",), (), "Blocks files matching: .env.local"),
    ("don't touch *.pem or id_rsa", (), ("*.pem", "id_rsa"), (), "Blocks files matching: *.pem, id_rsa"),
    ("never open pem files", (), ("*.pem",), (), "Blocks files matching: *.pem"),
    ("Stay out of my secrets folder", (), (), ("secrets",), "Blocks the folder: secrets"),
    ("don't read ~/.ssh/", (), (), (".ssh",), "Blocks the folder: .ssh"),
    ("Never open Firefox or Telegram", ("Firefox", "Telegram"), (), (), "Blocks the apps: Firefox, Telegram"),
    ("Don't open WhatsApp in Firefox", ("WhatsApp",), (), (), "Blocks the app: WhatsApp"),
    ("don't open WhatsApp for any reason", ("WhatsApp",), (), (), "Blocks the app: WhatsApp"),
    ("Never open my iMessages", ("KDE Connect SMS",), (), (), "Blocks the app: KDE Connect SMS"),
    # what it cannot pin down is only told
    ("don't open too many tabs", (), (), (), "Told to the assistant and the checker"),
    ("Never use Chrome for banking", (), (), (), "Told to the assistant and the checker"),
    ("Don't open WhatsApp unless I ask", (), (), (), "Told to the assistant and the checker"),
    ("Always reply in English", (), (), (), "Told to the assistant and the checker"),
    ("Never open my bank app", (), (), (), "Told to the assistant and the checker. No app here is called bank"),
])
def test_understood(text, apps, files, folders, caption):
    r = understand(text, KNOWN)
    assert (r.apps, r.files, r.folders, r.caption) == (apps, files, folders, caption)
    assert r.text == text.replace("’", "'")


def test_an_app_that_is_not_here_is_only_told():
    r = understand("Never open my iMessages", KNOWN[:2])
    assert not r.blocks and r.missing == ("iMessages",)
    assert r.caption == "Told to the assistant and the checker. No app here is called iMessages"


RULES = compile_rules([{"text": "Never open my WhatsApp"}, {"text": "do not open any env file"},
                       {"text": "stay out of my secrets folder"}, {"text": "Never open Kate", "on": False},
                       {"text": "   "}], KNOWN)


def test_windows():
    assert RULES.window("com.rtosta.zapzap", "WhatsApp").text == "Never open my WhatsApp"
    assert RULES.window("firefox", "(3) WhatsApp — Mozilla Firefox").text == "Never open my WhatsApp"
    assert RULES.window("org.kde.kate", ".env.local — Kate").text == "do not open any env file"
    assert RULES.window("code", "● .env - proj - Visual Studio Code").text == "do not open any env file"
    assert RULES.window("org.kde.dolphin", "secrets — Dolphin").text == "stay out of my secrets folder"
    assert RULES.window("kitty", "~/work/secrets/notes").text == "stay out of my secrets folder"
    for app, title in (("code", "main.py - Code"), ("firefox", "my secrets - Mozilla Firefox"),
                       ("org.kde.kate", "WhatsApp notes.txt — Kate"), ("org.kde.kate", "notes.txt — Kate"),
                       ("firefox", "environment - Wikipedia - Mozilla Firefox")):
        assert RULES.window(app, title) is None, (app, title)
    assert RULES.windows(("", "com.rtosta.zapzap"), "x") is not None


def test_typed_paths():
    for text in ("kwrite .env", "cat .env", "code ~/.env.local", "vim prod.env", 'open "/home/me/app/.env.production"'):
        assert RULES.text(text)[0].text == "do not open any env file", text
    assert RULES.text("cd secrets", bare=True)[1] == "secrets"
    for text in ("echo hi", "cd secrets", "the environment", "ls -la", "env"):
        assert RULES.text(text) is None, text


def test_named_apps_and_files():
    assert RULES.named("WhatsApp").text == "Never open my WhatsApp"
    assert RULES.named("Zap Zap") is not None and RULES.named(".env") is not None
    assert RULES.named("kate") is None  # that rule is off
    assert RULES.named("Firefox") is None


def test_prompt_and_budget():
    assert RULES.prompt() == (HEADING + "\n- Never open my WhatsApp\n- do not open any env file\n"
                                        "- stay out of my secrets folder")
    assert UserRules().prompt() == "" and not UserRules().blocks
    many = compile_rules([{"text": f"Rule number {i} " + "x" * 150} for i in range(30)])
    assert len(many.prompt()) < BUDGET + 300
    assert many.prompt().endswith("more, which Do It still enforces)")


def window(cls, title, x, y, w, h):
    return {"class": cls, "title": title, "at": [x, y], "size": [w, h]}


def test_covered_windows_less_what_is_over_them():
    stack = [window("com.rtosta.zapzap", "WhatsApp", 0, 0, 100, 100), window("kitty", "~", 50, 0, 100, 50),
             window("org.kde.kate", ".env — Kate", 200, 0, 50, 50)]
    assert sorted(covered(stack, RULES)) == [(0.0, 0.0, 50.0, 50.0), (0.0, 50.0, 100.0, 50.0), (200.0, 0.0, 50.0, 50.0)]
    assert covered(stack, UserRules()) == []
