"""Password managers, authentication prompts (polkit agents, pinentry, the keyring's prompter) are protected by default,
like Konsole: nothing is typed into them and nothing clicks on them. Other terminals stay drivable."""
import pytest
from test_linux import DESKTOP, _desk, _guarded_by, _run

from do_it.config import DEFAULT_PROTECTED_APPS, Config

# Each app as the compositor names it: (class or Wayland app id, desktop file name), as Hyprland and KWin report them.
SECRETS = [
    ("org.keepassxc.KeePassXC", "org.keepassxc.KeePassXC"),
    ("keepassxc", ""),
    ("Bitwarden", "bitwarden"),
    ("1Password", "1password"),
    ("Proton Pass", "proton-pass"),
    ("org.gnome.seahorse.Application", "org.gnome.seahorse.Application"),
    ("hyprpolkitagent", ""),
    ("org.kde.polkit-kde-authentication-agent-1", "org.kde.polkit-kde-authentication-agent-1"),
    ("polkit-kde-authentication-agent-1", ""),
    ("polkit-gnome-authentication-agent-1", ""),
    ("lxpolkit", ""),
    ("polkit-mate-authentication-agent-1", ""),
    ("org.gnupg.pinentry-qt", "org.gnupg.pinentry-qt"),
    ("pinentry-qt", ""),
    ("Pinentry-gtk", ""),
    ("pinentry-gtk-2", ""),
    ("gcr-prompter", ""),
    ("org.gnome.keyring.SystemPrompter", ""),
]


@pytest.mark.parametrize("cls,desktop_file", SECRETS)
def test_a_secrets_app_is_refused_like_konsole(cls, desktop_file):
    app = (cls, desktop_file, 0, 32, 1920, 1048)
    backend, hand = _guarded_by(lambda: _desk(cls, DESKTOP, app), Config().protected_apps)
    assert "protected" in _run(backend, 'type "hunter2"').error
    assert "protected" in _run(backend, "click 960 500").error
    assert not [e for e in hand.posted if e.kind in ("unicode", "mouse_down")]


def test_konsole_is_still_protected_and_kitty_is_not():
    assert {"konsole", "org.kde.konsole"} <= set(DEFAULT_PROTECTED_APPS)
    kitty = ("kitty", "kitty", 0, 32, 1920, 1048)
    backend, _ = _guarded_by(lambda: _desk("kitty", DESKTOP, kitty), DEFAULT_PROTECTED_APPS)
    assert _run(backend, 'type "ls"').error is None


def test_a_config_that_lists_protected_apps_adds_to_the_defaults(tmp_path, monkeypatch):
    from do_it.config import load_config

    toml = tmp_path / "config.toml"
    toml.write_text('protected_apps = ["konsole", "orca-ide", "my-old-app"]\n')
    monkeypatch.delenv("DO_IT_PROTECTED_APPS", raising=False)
    apps = load_config(toml).protected_apps
    assert set(DEFAULT_PROTECTED_APPS) <= set(apps) and "my-old-app" in apps
    assert {"keepassxc", "pinentry"} <= set(apps) and "scrcpy" not in apps, "the phone's mirror only with the phone on"
    assert len(apps) == len(set(apps))
    monkeypatch.setenv("DO_IT_PROTECTED_APPS", "konsole")
    assert set(DEFAULT_PROTECTED_APPS) <= set(load_config(toml).protected_apps)
