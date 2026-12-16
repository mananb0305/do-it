"""The user's words while a batch acts cut it: the Authority ends the lease at once, lets go of what is held, and
says so. Words said before the batch was granted do not."""
import time

from do_it.control import Authority, ConfirmTicket, Grant, Hold, Lease, Phase, Release, Yes
from test_control import Hands, asked, reach


def lease_of(a: Authority) -> Lease:
    """The lease the batch that is acting holds."""
    return Lease(a.epoch, a)


def test_words_said_after_the_batch_began_end_its_lease_and_let_go_of_whatever_is_held():
    a, hands = reach(Phase.ACTING)
    before = a.epoch
    live = lease_of(a)
    time.sleep(0.001)
    assert a.steer(time.monotonic()) is True
    assert a.state.phase is Phase.LISTENING and not live.alive and a.epoch == before + 1
    assert hands.releases == 1 and a.state.cut_epoch == live.epoch


def test_words_said_before_the_batch_was_granted_do_not_cut_it():
    hands = Hands()
    a = Authority(hands)
    said = time.monotonic()
    a.post(asked(said))
    time.sleep(0.001)
    lease = a.post(Grant()).lease
    assert a.steer(said) is False
    assert a.state.phase is Phase.ACTING and lease.alive and hands.releases == 0


def test_a_yes_starts_a_new_hold_on_the_hands_that_earlier_words_do_not_cut():
    a, _ = reach(Phase.ACTING)
    lease = lease_of(a)
    a.post(Hold(lease.epoch, ConfirmTicket()))
    said = time.monotonic()  # said while the question was up: that is a no, not words for the next act
    time.sleep(0.001)
    t = a.post(Yes(a.state.ticket.id))
    assert t.lease is not None and a.steer(said) is False and t.lease.alive


def test_the_cut_batchs_release_comes_too_late_to_end_what_the_words_began():
    a, _ = reach(Phase.ACTING)
    lease = lease_of(a)
    time.sleep(0.001)
    a.steer(time.monotonic())
    a.post(Release(lease.epoch))
    assert a.state.phase is Phase.LISTENING


def test_words_that_find_no_batch_cut_nothing():
    for phase in (Phase.LISTENING, Phase.CONFIRMING):
        a, hands = reach(phase)
        assert a.steer(time.monotonic()) is False and hands.releases == 0
