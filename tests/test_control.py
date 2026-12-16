import asyncio
import threading
import time

import pytest

import do_it.control as control
from do_it.control import (
    DEAF, ORDINARY, REFUSALS, TABLE, TALKING, UNIVERSAL, Asked, Authority, Cause, ConfirmTicket, Expire, Fx, Grant,
    Hold, Interrupt, Lease, No, Phase, Refused, Release, Source, Vouch, Yes, build_table,
)


def asked(started=None):
    return Asked(time.monotonic() if started is None else started)


class Hands:
    def __init__(self):
        self.releases = 0
        self.last_post_mono = None

    def release_held(self, put_back):
        self.releases += 1


def reach(phase: Phase) -> tuple[Authority, Hands]:
    hands = Hands()
    a = Authority(hands)
    if phase is Phase.IDLE:
        return a, hands
    a.post(asked())
    if phase is Phase.LISTENING:
        return a, hands
    if phase is Phase.STOPPED:
        a.interrupt(Cause(Interrupt.STOP, Source.ESC_TWICE))
        return a, hands
    lease = a.post(Grant()).lease
    if phase is Phase.ACTING:
        return a, hands
    if phase is Phase.CONFIRMING:
        a.post(Hold(lease.epoch, ticket()))
        return a, hands
    assert phase is Phase.PAUSED
    a.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE))
    return a, hands


def ticket(**kw):
    return ConfirmTicket(**kw)


def event_for(a: Authority, kind: type):
    return {Asked: asked(), Grant: Grant(), Release: Release(a.state.epoch), Expire: Expire(),
            Hold: Hold(a.state.epoch, ticket()), Yes: Yes(a.state.epoch), No: No(a.state.epoch),
            Vouch: Vouch(a.state.epoch)}[kind]


@pytest.mark.parametrize("phase", list(Phase))
@pytest.mark.parametrize("intr", list(Interrupt))
def test_every_interrupt_is_accepted_in_every_phase(phase, intr):
    a, hands = reach(phase)
    before, released = a.state, hands.releases
    after = a.interrupt(Cause(intr, Source.ESC_TWICE if intr is Interrupt.STOP else Source.KEYBOARD))
    assert after is UNIVERSAL[intr][phase][0] and a.state.phase is after
    if UNIVERSAL[intr][phase] == (phase, Fx.NONE):
        assert a.state == before and hands.releases == released, "input that changes nothing costs nothing"
    else:
        assert a.state.epoch == before.epoch + 1, "every interrupt kills every lease"
        assert hands.releases == released + 1, "every interrupt lets go of held keys"


@pytest.mark.parametrize("edge", sorted(TABLE, key=lambda e: (e[0].value, getattr(e[1], "value", getattr(e[1], "__name__", "")))), ids=str)
def test_each_table_edge(edge):
    phase, ev = edge
    a, _ = reach(phase)
    to, _fx = TABLE[edge]
    if isinstance(ev, Interrupt):
        a.interrupt(Cause(ev, Source.KEYBOARD))
    else:
        a.post(event_for(a, ev))
    assert a.state.phase is to


def test_a_phase_without_an_interrupt_edge_refuses_to_load():
    universal = {i: dict(edges) for i, edges in UNIVERSAL.items()}
    del universal[Interrupt.TAKEOVER][Phase.PAUSED]
    with pytest.raises(TypeError, match="TAKEOVER"):
        build_table(ORDINARY, universal, REFUSALS)


@pytest.mark.parametrize("intr", list(Interrupt))
def test_the_confirming_phase_cannot_load_without_stop_takeover_and_talk(intr):
    universal = {i: dict(edges) for i, edges in UNIVERSAL.items()}
    del universal[intr][Phase.CONFIRMING]
    with pytest.raises(TypeError, match=intr.name):
        build_table(ORDINARY, universal, REFUSALS)


def test_a_per_phase_row_cannot_name_an_interrupt():
    ordinary = {p: dict(row) for p, row in ORDINARY.items()}
    ordinary[Phase.ACTING][Interrupt.STOP] = (Phase.ACTING, 0)
    with pytest.raises(TypeError, match="universal"):
        build_table(ordinary, UNIVERSAL, REFUSALS)


def test_stop_cancels_from_every_phase():
    assert all(fx & Fx.CANCEL for _, fx in UNIVERSAL[Interrupt.STOP].values())


@pytest.mark.parametrize("phase", [Phase.LISTENING, Phase.ACTING])
@pytest.mark.parametrize("intr", [Interrupt.TAKEOVER, Interrupt.TALK_PRESS])
def test_after_takeover_or_the_talk_key_nothing_acts_until_the_user_asks_again(phase, intr):
    a, _ = reach(phase)
    a.interrupt(Cause(intr, Source.MOUSE))
    assert a.post(Grant()).lease == Refused(TALKING if intr is Interrupt.TALK_PRESS else REFUSALS[Phase.PAUSED])
    a.post(asked())
    assert a.post(Grant()).lease.alive


def test_a_watcher_that_died_while_idle_keeps_every_later_request_from_acting():
    a, _ = reach(Phase.IDLE)
    a.interrupt(Cause(Interrupt.STOP, Source.WATCHER_DIED))
    a.post(asked())
    a.interrupt(Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD))
    a.post(asked())
    assert a.post(Grant()).lease == Refused(DEAF)


def test_words_spoken_before_a_stop_do_not_rearm_it():
    a, _ = reach(Phase.ACTING)
    spoke = time.monotonic()
    a.interrupt(Cause(Interrupt.STOP, Source.ESC_TWICE))
    a.post(asked(started=spoke))
    assert a.state.phase is Phase.STOPPED
    assert isinstance(a.post(Grant()).lease, Refused)


@pytest.mark.parametrize("phase", [p for p in Phase if p is not Phase.LISTENING])
def test_grant_outside_listening_is_refused_with_the_phase_reason(phase):
    a, _ = reach(phase)
    t = a.post(Grant())
    assert t.lease == Refused(REFUSALS[phase]) and a.state.phase is phase


def test_a_lease_dies_when_its_holder_leaves_acting_by_any_door():
    for door in (Release, Asked):
        a, _ = reach(Phase.ACTING)
        lease = Lease(a.state.epoch, a)
        assert lease.alive
        a.post(event_for(a, door))
        assert not lease.alive, door


def test_a_stale_release_does_not_end_the_next_lease():
    a, _ = reach(Phase.ACTING)
    old = a.state.epoch
    a.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE))
    a.post(asked())
    fresh = a.post(Grant()).lease
    a.post(Release(old))
    assert fresh.alive and a.state.phase is Phase.ACTING


def test_a_dead_input_watcher_keeps_the_desk_stopped():
    a, _ = reach(Phase.ACTING)
    a.interrupt(Cause(Interrupt.STOP, Source.WATCHER_DIED))
    assert a.state.deaf and a.state.phase is Phase.STOPPED
    a.post(asked())
    a.interrupt(Cause(Interrupt.TALK_PRESS, Source.TALK_CHORD))
    assert a.state.phase is Phase.STOPPED, "Esc twice is deaf: nothing may rearm"
    assert isinstance(a.post(Grant()).lease, Refused)


def test_the_users_next_request_rearms_after_esc_twice():
    a, _ = reach(Phase.STOPPED)
    a.post(asked())
    assert a.post(Grant()).lease.alive


def test_subscribers_hear_each_transition_on_their_own_loop():
    async def run():
        a, _ = reach(Phase.ACTING)
        seen, heard = [], asyncio.Event()
        loop = asyncio.get_running_loop()

        def hear(t):
            seen.append((t.before.phase, t.after.phase, threading.current_thread() is threading.main_thread()))
            heard.set()

        a.subscribe(hear, loop)
        await asyncio.to_thread(a.interrupt, Cause(Interrupt.STOP, Source.STOP_BUTTON))
        await asyncio.wait_for(heard.wait(), 1)
        return seen

    assert asyncio.run(run()) == [(Phase.ACTING, Phase.STOPPED, True)]


def test_a_takeover_while_stopped_does_not_make_a_later_request_stale():
    a, _ = reach(Phase.STOPPED)
    began = time.monotonic()
    a.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE))
    a.post(asked(started=began))
    assert a.state.phase is Phase.LISTENING


def test_the_keypress_that_submits_a_request_does_not_take_it_over():
    a, _ = reach(Phase.IDLE)
    enter = time.monotonic()
    a.post(asked(started=enter - 2))
    a.interrupt(Cause(Interrupt.TAKEOVER, Source.KEYBOARD, kernel_mono=enter))
    assert a.state.phase is Phase.LISTENING
    a.interrupt(Cause(Interrupt.TAKEOVER, Source.KEYBOARD, kernel_mono=time.monotonic()))
    assert a.state.phase is Phase.PAUSED


@pytest.mark.parametrize("phase", Phase)
@pytest.mark.parametrize("source", [Source.STOP_CALL, Source.ESC_TWICE, Source.STOP_BUTTON])
def test_only_the_user_stops_what_is_already_stopped_again(phase, source):
    a, _ = reach(phase)
    epoch = a.epoch
    a.interrupt(Cause(Interrupt.STOP, source))
    assert a.state.phase is Phase.STOPPED
    assert (a.epoch > epoch) == (phase is not Phase.STOPPED or source is not Source.STOP_CALL)


def hold(accept=True):
    a, _ = reach(Phase.ACTING)
    old = Lease(a.state.epoch, a)
    t = a.post(Hold(old.epoch, ticket(accept=accept)))
    return a, old, t.after.ticket


def test_a_hold_kills_the_lease_so_nothing_posts_while_the_bubble_is_up():
    a, old, tk = hold()
    assert a.state.phase is Phase.CONFIRMING and not old.alive
    assert a.post(Grant()).lease == Refused(REFUSALS[Phase.CONFIRMING])


def test_yes_returns_a_fresh_lease_once():
    a, old, tk = hold()
    t = a.post(Yes(tk.id))
    assert a.state.phase is Phase.ACTING and t.lease.alive and not old.alive and a.state.ticket is None
    again = a.post(Yes(tk.id))
    assert again.lease is None and again.after == again.before, "a second yes grants nothing"
    assert t.lease.alive


def test_a_yes_for_another_question_does_nothing():
    a, _, tk = hold()
    assert a.post(Yes(tk.id + 7)).lease is None and a.state.phase is Phase.CONFIRMING


def test_no_ends_the_question_and_grants_nothing():
    a, _, tk = hold()
    t = a.post(No(tk.id, "the user said no"))
    assert a.state.phase is Phase.LISTENING and t.lease is None and a.state.ticket is None
    assert a.post(Yes(tk.id)).lease is None


def test_speech_never_answers_a_question():
    a, _, _ = hold()
    a.post(asked())
    assert a.state.phase is Phase.CONFIRMING


def test_moving_the_mouse_or_clicking_while_the_bubble_is_up_is_not_a_takeover():
    a, _, tk = hold()
    epoch = a.epoch
    for source in (Source.MOUSE, Source.KEYBOARD):
        a.interrupt(Cause(Interrupt.TAKEOVER, source, time.monotonic()))
    assert a.state.phase is Phase.CONFIRMING and a.epoch == epoch and a.state.ticket == tk


@pytest.mark.parametrize("intr, source, to", [
    (Interrupt.STOP, Source.ESC_TWICE, Phase.STOPPED), (Interrupt.STOP, Source.STOP_BUTTON, Phase.STOPPED),
    (Interrupt.TALK_PRESS, Source.TALK_CHORD, Phase.PAUSED),
])
def test_stop_and_the_talk_key_end_the_question_as_no(intr, source, to):
    a, _, tk = hold()
    a.interrupt(Cause(intr, source))
    assert a.state.phase is to and a.state.ticket is None
    assert a.post(Yes(tk.id)).lease is None and a.state.phase is to, "no late yes"


def test_a_ticket_that_cannot_be_accepted_has_no_yes():
    a, _, tk = hold(accept=False)
    assert a.post(Yes(tk.id)).lease is None
    assert a.state.phase is Phase.CONFIRMING
    a.post(No(tk.id))
    assert a.state.phase is Phase.LISTENING


def test_a_hold_from_a_dead_lease_is_ignored():
    a, _ = reach(Phase.ACTING)
    stale = a.state.epoch
    a.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE))
    a.post(asked())
    a.post(Grant())
    a.post(Hold(stale, ticket()))
    assert a.state.phase is Phase.ACTING


def test_the_hand_still_moving_from_the_click_on_yes_is_not_a_takeover_but_esc_twice_still_stops(monkeypatch):
    a, _, tk = hold()
    lease = a.post(Yes(tk.id)).lease
    a.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE, time.monotonic()))
    assert a.state.phase is Phase.ACTING and lease.alive
    a.interrupt(Cause(Interrupt.STOP, Source.ESC_TWICE))
    assert a.state.phase is Phase.STOPPED and not lease.alive


def test_after_the_grace_the_users_hand_is_a_takeover_again(monkeypatch):
    monkeypatch.setattr(control, "CONFIRM_GRACE_S", 0.0)
    a, _, tk = hold()
    a.post(Yes(tk.id))
    a.interrupt(Cause(Interrupt.TAKEOVER, Source.MOUSE, time.monotonic()))
    assert a.state.phase is Phase.PAUSED


def test_a_vouch_for_an_old_ticket_or_for_one_that_is_not_checking_does_nothing():
    a, _ = reach(Phase.ACTING)
    a.post(Hold(a.state.epoch, ticket(accept=False, checking=True)))
    held = a.state
    a.post(Vouch(held.ticket.id + 1))
    assert a.state == held and not a.state.ticket.accept, "another ticket's vouch"
    a.post(Vouch(held.ticket.id))
    assert a.state.ticket.accept and not a.state.ticket.checking
    after = a.state
    a.post(Vouch(held.ticket.id))
    assert a.state == after
    b, _ = reach(Phase.ACTING)
    b.post(Hold(b.state.epoch, ticket(accept=False, checking=False)))
    before = b.state
    b.post(Vouch(before.ticket.id))
    assert b.state == before and not b.state.ticket.accept, "a test-mode question is never made answerable"
