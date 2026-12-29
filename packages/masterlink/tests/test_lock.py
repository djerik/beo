"""The lock on the bus, as a link room holds it."""
from __future__ import annotations

import threading

from beo.masterlink.codec import LOCK_REQUEST, LOCK_TRANSFER, decode_lock, lock_telegram
from beo.masterlink.lock import LinkLock

from bus_support import master_answers, wait_until


def steps(tr):
    return [(t.to, decode_lock(t)) for t in tr.sent if decode_lock(t)]


def test_the_key_is_asked_for_acknowledged_and_kept(fake_bus):
    bus, tr = fake_bus
    tr.responder = master_answers
    lock = LinkLock(bus)
    lock.start()
    assert lock.acquire() and lock.held
    assert steps(tr) == [(0x80, "REQUEST_KEY"), (0xC1, "NEW_LOCK_MANAGER")]
    assert lock.acquire()                    # kept: not asked for again
    assert len(steps(tr)) == 2


def test_the_key_is_handed_to_whoever_asks_unless_it_is_in_use(fake_bus):
    bus, tr = fake_bus
    tr.responder = master_answers
    lock = LinkLock(bus)
    lock.start()
    release = threading.Event()
    using = threading.Event()

    def change():
        with lock.holding():
            using.set()
            release.wait(2)
    threading.Thread(target=change, daemon=True).start()
    assert using.wait(2)
    tr.inject(lock_telegram(LOCK_REQUEST, 0x80, frm=0xC0))
    assert wait_until(lambda: (0xC0, "KEY_TRANSFER_IMPOSSIBLE") in steps(tr))
    assert lock.held
    release.set()
    tr.inject(lock_telegram(LOCK_REQUEST, 0x80, frm=0xC0))
    assert wait_until(lambda: (0xC0, "KEY_TRANSFER") in steps(tr))
    assert not lock.held


def test_someone_else_taking_the_key_leaves_us_without_it(fake_bus):
    from beo.masterlink.codec import LOCK_NEW_MANAGER
    bus, tr = fake_bus
    tr.responder = master_answers
    lock = LinkLock(bus)
    lock.start()
    lock.acquire()
    tr.inject(lock_telegram(LOCK_NEW_MANAGER, 0x80, frm=0xC0))
    assert wait_until(lambda: not lock.held)


def test_a_key_nobody_gives_is_declared_lost_and_then_made(fake_bus):
    bus, tr = fake_bus
    lock = LinkLock(bus, answer_s=0.02, pause_s=0.01, rounds=3)
    lock.start()
    assert lock.acquire() and lock.held
    assert steps(tr) == [(0x80, "REQUEST_KEY"), (0x80, "KEY_LOST")] * 3 + [(0x80, "NEW_LOCK_MANAGER")]


def test_the_lock_telegrams_have_the_form_the_bus_carries():
    assert lock_telegram(LOCK_REQUEST, 0x80).hex == "8006010b0000005c010101f100"
    assert lock_telegram(LOCK_TRANSFER, 0xC0, frm=0xC1).hex == "c0c101140000005c010201f600"
