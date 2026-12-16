"""A number counts as typed in pieces only when the pieces join up in one field: Tab, Enter, a line break at the end of a
text, a click or another window ends the run. Ordinary number entry in a sheet or a form is never refused."""
import random

import pytest
from desk import gate
from test_safeguard_gate import run, settle_all

from do_it.safety.consequence import Where

CALC = Where("libreoffice-calc", "budget.ods - LibreOffice Calc", "0xc")
OTHER = Where("firefox", "Some page - Mozilla Firefox", "0xp")


def refused(lines, where=CALC):
    g = gate(live=True, windows=where)
    return [line for line, v in zip(lines, run(settle_all(g, lines))) if v.action == "deny"]


def amounts_with(sep, n=8):
    out = []
    for text in ("1200", "340", "56000", "78", "9100", "4500", "12", "880000")[:n]:
        out += [f'type "{text}"'] + sep
    return out


def test_amounts_with_tab_between_are_not_refused():
    assert refused(amounts_with(["press tab"])) == []


def test_amounts_each_ending_in_a_newline_are_not_refused():
    assert refused([f'type "{t}\\n"' for t in ("1200", "340", "56000", "78", "9100", "4500", "12", "880000")]) == []


def test_amounts_each_followed_by_enter_are_not_refused():
    assert refused(amounts_with(["press return"])) == []


def test_three_dates_with_tab_between_are_not_refused():
    assert refused(['type "2026-12-16"', "press tab", 'type "2026-12-17"', "press tab", 'type "2026-12-18"']) == []


def test_a_phone_number_then_tab_then_a_count_is_not_refused():
    assert refused(['type "+91 98765 43210"', "press tab", 'type "2 adults"']) == []


def test_a_long_number_then_a_click_then_an_amount_is_not_refused():
    assert refused(['type "123456789012"', 'click 5 5 "amount field"', 'type "450"']) == []


def test_numbers_typed_in_two_windows_do_not_join():
    g = gate(live=True, windows=CALC)
    cs = ['type "4111 1111 "']
    run(settle_all(g, cs))
    g.read_where = lambda cmd, frame: OTHER
    assert run(settle_all(g, ['type "1111 1111"']))[0].action == "allow"


def test_random_columns_of_amounts_dates_phones_and_orders_are_never_refused():
    rnd = random.Random(7)
    kinds = [lambda: str(rnd.randint(1, 99999999)), lambda: f"2026-{rnd.randint(1, 12):02}-{rnd.randint(1, 28):02}",
             lambda: f"+91 {rnd.randint(70000, 99999)} {rnd.randint(10000, 99999)}", lambda: f"ORD{rnd.randint(10**9, 10**12)}",
             lambda: f"{rnd.randint(1, 999)},{rnd.randint(100, 999)}.{rnd.randint(0, 99):02}", lambda: str(rnd.randint(10**11, 10**12 - 1))]  # 13 digits or more that pass Luhn are card-shaped
    for column in range(200):
        make = kinds[column % len(kinds)]
        ender = [["press tab"], ["press return"], None, ['click 5 5 "next cell"']][column % 4]
        if ender is None:  # each text ends in its own line break
            lines = [f'type "{make()}\\n"' for _ in range(8)]
        else:
            lines = [line for _ in range(8) for line in [f'type "{make()}"', *ender]]
        assert refused(lines) == [], (column, lines[:6])


def test_a_card_number_split_over_two_type_lines_is_still_refused():
    assert refused(['type "4111 1111 "', 'type "1111 1111"']) == ['type "1111 1111"']


def test_a_card_number_pressed_one_key_at_a_time_is_still_stopped():
    got = refused([f"press {c}" for c in "4111111111111111"])
    assert got and got[0] == "press 1" and len(got) >= 3, got
