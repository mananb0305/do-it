"""A heard order and the app's windows, each on a Broadway display: what the order says reaches the island and not
the panel's steps, and turning Always listening off in settings ends the order."""
import textwrap

from test_app_windows import APP, PREFIX, once
from test_ink_gtk import broadway, needs_gtk  # noqa: F401

SCRIPT = APP + PREFIX + textwrap.dedent("""
    from do_it.config import Config
    from do_it.server.session import Session
    import do_it.linux.app.voice as voice

    voice.make_transcriber = lambda *a, **k: (lambda pcm: "")

    class Order:
        listening = True

        def __init__(self):
            self.cancelled = []

        def cancel(self, why):
            self.cancelled.append(why)
            self.listening = False

    def go():
        app.record("you", "play with the arrow keys")
        app.tell(news.Requested("play with the arrow keys"))  # the request that set the order stays open while it runs
        app.settings.live_listen = True
        session = Session(Config(provider="fake", decider="fake"), drive=True, app=False)
        backends = ui.RealBackends(app.settings, app.emit, app.audio)
        backends.host = SimpleNamespace(session=session, interrupt=lambda cause: None, close=lambda: None)
        backends.runners["claude"] = Quiet()
        backends.voice("claude")
        app._backends = backends
        session.hear = lambda text, began, language, tell: [tell(t) for t in ["Heard up", "Heard left", "Didn't catch 'lep'"] * 20] and True
        backends.hear("up left lep", time.monotonic())
        pump(0.3)
        out["island"] = island()
        out["panel rows"] = [type(r).__name__ for r in app.panel.views[0].rows]

        order = session.reflex = Order()
        backends.mic(True)
        out["armed"] = [session.hands_free, session.taking_words]
        app.on_settings()
        pump(0.5)
        app.prefs.listen.set_active(False)
        pump(0.3)
        out["after"] = [app.settings.live_listen, session.hands_free, session.taking_words, order.cancelled]

    event_loop(go)
""")


@needs_gtk
def test_broadway_what_an_order_says_reaches_the_island_and_adds_no_steps_to_the_panel(broadway):
    r = once(broadway, SCRIPT)
    assert "Didn't catch 'lep'" in r["island"][1]
    assert "StepsRow" not in r["panel rows"]


@needs_gtk
def test_broadway_turning_always_listening_off_in_settings_ends_a_running_heard_order(broadway):
    r = once(broadway, SCRIPT)
    assert r["armed"] == [True, True]
    assert r["after"] == [False, False, False, ["hands-free listening was turned off"]]
