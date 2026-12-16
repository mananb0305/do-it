"""The look of the panel, the settings and the first-run window: libadwaita's own surfaces and text, so the user's
theme (a matugen gtk.css, plain light or dark) shows through, with one marigold and a few shapes of their own.

Every colour here is an expression over the theme's named colours, so a light theme gets a light panel and a dark one
a dark panel from the same sheet. This provider sits at the application's priority: the user's gtk.css still wins
wherever it says something about the same node.

The sharp corner of a bubble points at who is speaking: the user's bubbles end at their bottom right, the app's start
at their top left. Rubik for the few display lines, the theme's font for the rest."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

CSS = """
@define-color ff_acc #ffc23d;
@define-color ff_onacc #241a00;
@define-color ff_s1 mix(@window_bg_color, @window_fg_color, 0.05);
@define-color ff_s2 mix(@window_bg_color, @window_fg_color, 0.10);
@define-color ff_s3 mix(@window_bg_color, @window_fg_color, 0.17);
@define-color ff_line alpha(@window_fg_color, 0.10);
@define-color ff_accd mix(@window_bg_color, @ff_acc, 0.28);
@define-color ff_accd2 mix(@window_bg_color, @ff_acc, 0.38);
@define-color ff_acct mix(@window_fg_color, @ff_acc, 0.45);
@define-color ff_mu alpha(@window_fg_color, 0.74);
@define-color ff_mu2 alpha(@window_fg_color, 0.58);

.ff-display { font-family: Rubik, sans-serif; font-weight: 600; letter-spacing: -0.01em; }
.ff-wm { font-family: Rubik, sans-serif; font-weight: 600; font-size: 15px; }
.ff-mark { min-width: 11px; min-height: 11px; background-color: @ff_acc; border-radius: 6px 6px 6px 2px; }
.ff-chip { background-color: @ff_s2; color: @ff_mu; border-radius: 3px 15px 15px 15px; min-height: 30px; padding: 0 12px;
           font-size: 12.5px; box-shadow: none; }
.ff-chip:hover { background-color: @ff_s3; }

/* the state line */
.ff-status { background-color: @ff_s2; border-radius: 3px 14px 14px 14px; margin: 6px 16px 0 16px; padding: 0 6px 0 14px;
             min-height: 42px; }
.ff-status .heading { font-family: Rubik, sans-serif; font-weight: 500; font-size: 13.5px; }
.ff-status.working { background-color: @ff_s2; }
.ff-status .accent { color: @ff_acct; }
.ff-status .success { color: #8fd694; }
.ff-status .warning { color: @ff_acc; }
.ff-stopbtn { background-image: none; background-color: alpha(@error_color, 0.9); color: #2a0802; border-radius: 3px 15px 15px 15px;
              min-height: 30px; padding: 0 14px; font-size: 12.5px; font-weight: 500; box-shadow: none; }
.ff-stopbtn:hover { background-color: @error_color; }
.ff-checks { background-image: repeating-linear-gradient(135deg, @ff_accd 0px, @ff_accd 6px, @ff_accd2 6px, @ff_accd2 12px);
             color: @ff_acct; border-radius: 3px 12px 12px 12px; padding: 2px 11px 2px 10px; font-size: 12px; font-weight: 500; }

/* the conversation */
.ff-you { background-color: @ff_s3; border-radius: 16px 16px 3px 16px; padding: 9px 15px; }
.ff-you.fix { background-color: @ff_acc; color: @ff_onacc; }
.ff-said { background-color: @ff_s2; border-radius: 3px 16px 16px 16px; padding: 10px 15px; }
.ff-error-card { background-color: alpha(@error_color, 0.14); border-radius: 3px 16px 16px 16px; padding: 10px 15px; }
.ff-note { color: @ff_acct; font-size: 12.5px; }
.ff-note.quiet { color: @ff_mu; }
.ff-sum { background-color: @ff_s2; border-radius: 3px 14px 14px 14px; padding: 5px 12px 5px 10px; min-height: 0; box-shadow: none; }
.ff-sum:hover { background-color: @ff_s3; }
.ff-sum .count { font-size: 13px; color: @ff_mu; }
.ff-sum-dot { min-width: 9px; min-height: 9px; border-radius: 5px; background-color: @ff_acc; box-shadow: 0 0 0 3px @ff_accd; }

/* the path of steps */
.ff-path { font-size: 14px; }
.ff-path.cut { color: @ff_mu2; }

/* nothing yet */
.ff-empty-title { font-family: Rubik, sans-serif; font-weight: 600; font-size: 28px; letter-spacing: -0.02em; }
.ff-empty-sub { color: @ff_mu; font-size: 14px; }
.ff-eg { background-color: @ff_s2; border-radius: 3px 16px 16px 16px; padding: 4px 6px; min-height: 0; }
.ff-eg:hover { background-color: @ff_s3; }
.ff-eg .title { font-family: Rubik, sans-serif; font-size: 12px; font-weight: 500; color: @ff_acct; }
.ff-eg .subtitle { font-size: 14.5px; opacity: 1; color: @window_fg_color; }

/* the type box and the mic */
.ff-dock { padding: 0; }
.ff-input { background-color: @ff_s2; border-radius: 26px 26px 26px 6px; min-height: 52px; padding: 0 12px 0 20px; }
.ff-input entry, .ff-input entry:focus { background: none; box-shadow: none; outline: none; border: none; min-height: 0; padding: 0; }
.ff-input entry text { color: @window_fg_color; }
.ff-input:focus-within { box-shadow: 0 0 0 2px alpha(@ff_acc, 0.7); }
.ff-mic { background-image: none; background-color: @ff_acc; color: @ff_onacc; border-radius: 999px; min-width: 46px;
          min-height: 46px; padding: 0; box-shadow: none; transition: transform 160ms cubic-bezier(0.23, 1, 0.32, 1); }
.ff-mic:hover { background-color: shade(@ff_acc, 1.06); }
.ff-mic:active { transform: scale(0.95); }
.ff-mic.on { background-color: @error_color; color: #2a0802; }
.ff-mic:focus-visible { outline: 2px solid @window_fg_color; outline-offset: 2px; }

/* settings: the same rows, in the panel's shapes, group titles in the accent */
.ff-prefs preferencespage { background: none; }
.ff-prefs preferencesgroup .heading { font-family: Rubik, sans-serif; font-size: 12.5px; font-weight: 500; color: @ff_acct; }
.ff-prefs list.boxed-list, .ff-prefs list.boxed-list > row { background-color: @ff_s2; box-shadow: none; }
.ff-prefs list.boxed-list { border-radius: 3px 16px 16px 16px; border: none; }
.ff-prefs list.boxed-list > row:hover { background-color: @ff_s3; }
.ff-prefs list.boxed-list > row:focus-visible { outline: 2px solid @ff_acc; outline-offset: -2px; }
.ff-prefs switch:checked { background-color: @ff_acc; }
.ff-prefs switch:checked slider { background-color: @ff_onacc; }
.ff-prefs preferencesgroup .description { font-size: 13px; }

/* settings and the first run read as sentences */
.ff-sentence { font-size: 16px; }
.ff-section { font-family: Rubik, sans-serif; font-size: 12.5px; font-weight: 500; color: @ff_acct; }
.ff-val { background-image: none; background-color: @ff_accd; color: @ff_acct; border-radius: 3px 15px 15px 15px; min-height: 30px;
          padding: 0 8px 0 12px; font-weight: 500; box-shadow: none; }
.ff-val:hover { background-color: @ff_accd2; }
.ff-val.plain { background-color: @ff_s3; color: @window_fg_color; }
.ff-hint { font-size: 12.5px; color: @ff_mu2; }
.ff-ob-title { font-family: Rubik, sans-serif; font-weight: 600; font-size: 23px; letter-spacing: -0.015em; }
.ff-ob-body { color: @ff_mu; font-size: 14px; }
.ff-ob-art { background-color: @ff_s1; border-radius: 3px 22px 22px 22px; min-height: 176px; }
.ff-kbd { background-color: @ff_s3; border-radius: 14px; min-width: 84px; min-height: 58px; font-family: Rubik, sans-serif;
          font-size: 20px; font-weight: 500; box-shadow: inset 0 -4px 0 alpha(black, 0.3); }
.ff-try { background-color: @ff_s2; border-radius: 3px 14px 14px 14px; padding: 10px 16px; font-size: 14px; }
.ff-try.first { background-color: @ff_acc; color: @ff_onacc; }
.ff-cta { background-image: none; background-color: @ff_acc; color: @ff_onacc; border-radius: 3px 22px 22px 22px; min-height: 44px;
          padding: 0 22px; font-size: 14.5px; font-weight: 500; box-shadow: none; }
.ff-cta:hover { background-color: shade(@ff_acc, 1.06); }
.ff-link { background: none; color: @ff_acct; box-shadow: none; min-height: 44px; padding: 0 10px; }
.ff-stepdot { min-width: 10px; min-height: 10px; border-radius: 5px; background-color: @ff_s3; }
.ff-stepdot.on { background-color: @ff_acc; box-shadow: 0 0 0 4px @ff_accd; }
"""


def install(display) -> None:
    css = Gtk.CssProvider()
    css.load_from_string(CSS)
    Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
