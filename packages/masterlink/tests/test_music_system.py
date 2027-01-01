from __future__ import annotations

import time
from dataclasses import replace

from beo.masterlink.codec import Beo4, PlayState, Telegram, checksum, decode_beo4, PL_RELEASE
from beo.masterlink.music_system import MusicSystem, OperationFailed
from beo.masterlink.profiles import BS9000, MusicSystemProfile, Source

from bus_support import master_answers, wait_until

STATUS = bytearray.fromhex("83c10114008d008715048d0100000008010100ffff0201ffffffffffffffff1700")


def status(disc: int, track, state: int, mask: int, media: bool = True) -> Telegram:
    raw = bytearray(STATUS)
    raw[11] = 0x09 if media else 0x01
    raw[15] = mask
    raw[17] = disc
    raw[19] = 0xFF if track is None else track
    raw[21] = state
    raw[-2] = checksum(bytes(raw[:-2]))
    return Telegram.parse(bytes(raw))


class Machine:
    """A tiny BeoSound 9000 as a link room sees it: it connects us to a
    source as a master does, and answers keys with 0x87 the way the real one
    does. A digit is a disc. Slot 3 is empty and is skipped silently; slot 6
    is empty and the machine goes to disc 1 instead."""

    def __init__(self, slow_mechanics: bool = False):
        self.disc, self.track, self.state = 1, 3, 0x02
        self.slow_mechanics = slow_mechanics      # the track comes later than any wait

    def __call__(self, sent: Telegram):
        if sent.payload_type == 0x45:
            self.state = 0x02
            return master_answers(sent, lambda code: status(self.disc, self.track, 0x02, 0x20))
        answered = master_answers(sent)
        if answered:
            return answered
        if sent.payload_type == PL_RELEASE:
            # off, answered with the playing state byte, no change bits and no media flag
            self.state = 0x06
            return [status(self.disc, self.track, 0x02, 0x00, media=False)]
        k = decode_beo4(sent)
        if not k:
            return []
        key = k[0]
        if key in (Beo4.STEP_UP, Beo4.STEP_DOWN):
            self.track += 1 if key == Beo4.STEP_UP else -1
            return [status(self.disc, self.track, self.state, 0x08),
                    status(self.disc, self.track, self.state, 0x00)]     # the echo
        if key == Beo4.STOP:
            self.state = 0x01
            return [status(self.disc, self.track, 0x01, 0x20)]
        if key == Beo4.PLAY:
            self.state = 0x02
            return [status(self.disc, self.track, 0x02, 0x20)]
        if 1 <= int(key) <= 6 and self.state == 0x02:
            if int(key) == 3:
                return []
            if int(key) == 6:
                self.disc, self.track = 1, 1
                return [status(1, None, 0x02, 0x02), status(1, 1, 0x02, 0x08)]
            old_track = self.track
            self.disc, self.track = int(key), 1
            if self.slow_mechanics:
                return [status(self.disc, None, 0x02, 0x0A), status(self.disc, None, 0x02, 0x00)]
            # new disc with the old track first, the first track once the mechanics are done
            return [status(self.disc, old_track, 0x02, 0x02), status(self.disc, 1, 0x02, 0x08)]
        return []


def quick() -> MusicSystemProfile:
    """The 9000 with its waits cut down to what a test can sit through."""
    return replace(BS9000, discs=replace(BS9000.discs, digit_delay_s=0.01, confirm_timeout_s=1.0))


def make(fake_bus, slow_mechanics: bool = False):
    bus, tr = fake_bus
    m = Machine(slow_mechanics)
    tr.responder = m
    p = MusicSystem(bus, quick(), digit_gap_s=0.0, press_timeout_s=1.0)
    p.start()
    return p, m, tr


def test_next_confirmed_by_status_and_echo_deduped(fake_bus):
    p, m, tr = make(fake_bus)
    changes = []
    p.on_state_changed.append(lambda o, n: changes.append(n))
    st = p.next().result(timeout=2)
    assert st.track == 4 and st.disc == 1
    assert len([c for c in changes if c.track == 4]) == 1      # echo did not fire twice


def test_standby_without_a_link_releases_the_machine_and_takes_its_status_as_the_answer(fake_bus):
    p, m, tr = make(fake_bus)
    st = p.standby().result(timeout=2)        # the answer reads as an echo and still counts
    assert st.play_state == PlayState.STANDBY
    assert tr.sent[-1].hex == "c106010a000000110001e400"
    assert m.state == 0x06


def keys_sent(tr):
    return [decode_beo4(t)[0] for t in tr.sent if decode_beo4(t)]


def test_select_disc_connects_to_the_discs_and_sends_the_digit_as_a_key_for_them(fake_bus):
    p, m, tr = make(fake_bus)
    st = p.select_disc(2).result(timeout=3)
    assert st.disc == 2
    assert keys_sent(tr) == [Beo4.DIGIT_2]
    assert [t for t in tr.sent if decode_beo4(t)][0].body.hex() == "c106010a0000000d0201" + "8d02"
    assert p.connected == 0x8D


def test_a_disc_named_before_its_track_is_selected(fake_bus):
    p, m, tr = make(fake_bus, slow_mechanics=True)
    st = p.select_disc(2).result(timeout=3)
    assert st.disc == 2
    assert keys_sent(tr) == [Beo4.DIGIT_2]


def test_select_empty_slot_reports_failure(fake_bus):
    p, m, tr = make(fake_bus)
    f = p.select_disc(3)
    try:
        f.result(timeout=3)
        assert False, "expected OperationFailed"
    except OperationFailed as e:
        assert "disc 3" in str(e)
    assert keys_sent(tr) == [Beo4.DIGIT_3]


def test_a_skipped_slot_is_a_failure(fake_bus):
    p, m, tr = make(fake_bus)
    f = p.select_disc(6)
    try:
        f.result(timeout=3)
        assert False, "expected OperationFailed"
    except OperationFailed as e:
        assert "went to disc 1" in str(e)
    assert keys_sent(tr) == [Beo4.DIGIT_6]


def test_last_wins_for_absolute_operations(fake_bus):
    p, m, tr = make(fake_bus)
    f3 = p.select_disc(3)               # an empty slot: it waits, and is superseded
    time.sleep(0.2)
    f5 = p.select_disc(5)
    assert f3.cancelled() or f3.exception(timeout=3) is not None
    assert f5.result(timeout=3).disc == 5


def test_stop_clears_queue(fake_bus):
    p, m, tr = make(fake_bus)
    fdisc = p.select_disc(3)
    fnext = p.next()
    fstop = p.stop()
    assert fstop.result(timeout=3).play_state == PlayState.STOP
    assert fnext.cancelled()
    assert fdisc.cancelled() or fdisc.exception(timeout=3) is not None


def test_no_confirmation_is_a_failure(fake_bus):
    bus, tr = fake_bus
    tr.responder = lambda sent: []     # a silent machine
    p = MusicSystem(bus, BS9000, press_timeout_s=0.2)
    p.start()
    try:
        p.play().result(timeout=2)          # play needs a confirming 0x87
        assert False
    except OperationFailed:
        pass
    # next/prev are different: silence means "the 9000 did not change track"
    assert p.next().result(timeout=2) == p.state


def test_distributed_source_query(fake_bus):
    bus, tr = fake_bus
    tr.responder = lambda sent: [Telegram.parse(bytes.fromhex("06c10114000000080506020100a1019400"))] \
        if sent.payload_type == 0x08 else []
    p = MusicSystem(bus, BS9000)
    p.start()
    assert p.distributed_source(timeout=1) == 0xA1


def test_state_follows_machine_not_keys(fake_bus):
    p, m, tr = make(fake_bus)
    tr.inject(status(4, 7, 0x02, 0x2A))
    assert wait_until(lambda: p.state.disc == 4 and p.state.track == 7 and p.state.is_playing)
    tr.inject(status(4, None, 0x07, 0x22))      # slot reported empty: pointer stays
    time.sleep(0.05)
    assert p.state.track == 7 and 4 in p.state.empty_discs


def test_a_tray_marked_empty_is_cleared_when_that_disc_plays(fake_bus):
    p, m, tr = make(fake_bus)
    tr.inject(status(4, 7, 0x02, 0x2A))
    assert wait_until(lambda: p.state.disc == 4 and p.state.track == 7 and p.state.is_playing)
    tr.inject(status(4, None, 0x07, 0x22))
    assert wait_until(lambda: 4 in p.state.empty_discs)
    tr.inject(status(4, 2, 0x02, 0x2A))
    assert wait_until(lambda: 4 not in p.state.empty_discs and p.state.track == 2)


def test_a_tray_marked_empty_is_cleared_by_a_repeat_of_the_status_before_it(fake_bus):
    p, m, tr = make(fake_bus)
    tr.inject(status(4, 7, 0x02, 0x2A))
    assert wait_until(lambda: p.state.disc == 4 and p.state.track == 7 and p.state.is_playing)
    tr.inject(status(4, None, 0x07, 0x22))
    assert wait_until(lambda: 4 in p.state.empty_discs)
    tr.inject(status(4, 7, 0x02, 0x00))         # same disc, track and state, no change bits
    assert wait_until(lambda: 4 not in p.state.empty_discs and p.state.is_playing)


def test_a_profile_names_its_sources_by_slot_and_by_byte():
    assert BS9000.main.key == "CD" and BS9000.discs.count == 6
    assert BS9000.source("radio").code == 0x6F and BS9000.source("tape") is None
    assert BS9000.source_coded(0x8D) is BS9000.main
    assert BS9000.source_coded(0x7A) is None and BS9000.source_coded(None) is None


def test_a_machine_without_discs_has_none_to_select(fake_bus):
    bus, tr = fake_bus
    single = MusicSystemProfile("synthetic", "Synthetic player", False, (Source("CD", 0x8D, Beo4.CD),))
    p = MusicSystem(bus, single)
    p.start()
    try:
        p.select_disc(1).result(timeout=2)
        assert False, "expected OperationFailed"
    except OperationFailed as e:
        assert "no discs" in str(e)
    assert keys_sent(tr) == []


def test_the_keys_of_a_queued_operation_go_to_the_first_source(fake_bus):
    bus, tr = fake_bus
    other = MusicSystemProfile("synthetic", "Synthetic machine", False,
                               (Source("CD", 0x79, Beo4.A_MEM), Source("RADIO", 0x6F, Beo4.RADIO)))
    p = MusicSystem(bus, other, press_timeout_s=0.1)
    p.start()
    p.next().result(timeout=2)
    assert tr.sent[-1].body[-2:] == bytes([0x79, Beo4.STEP_UP])


def test_a_repeated_status_is_told_again_while_the_product_disagrees(fake_bus):
    p, m, tr = make(fake_bus)
    tr.inject(status(4, 7, 0x02, 0x2A))
    assert wait_until(lambda: p.state.disc == 4 and p.state.track == 7)
    told = []
    p.on_state_changed.append(lambda o, n: told.append(n))
    tr.inject(status(4, 7, 0x02, 0x2A))
    time.sleep(0.05)
    assert told == []                           # the product shows it already
    p.agrees = lambda state: False
    tr.inject(status(4, 7, 0x02, 0x2A))
    assert wait_until(lambda: len(told) == 1 and told[0].track == 7)


def test_back_on_the_discs_from_another_source_with_the_same_status(fake_bus):
    p, m, tr = make(fake_bus)
    tr.inject(status(1, None, 0x02, 0x00))
    assert wait_until(lambda: p.state.source == 0x8D)
    radio = bytearray(status(1, 1, 0x02, 0x00).raw)
    radio[5] = radio[10] = 0x6F
    radio[-2] = checksum(bytes(radio[:-2]))
    tr.inject(Telegram.parse(bytes(radio)))
    assert wait_until(lambda: p.state.source == 0x6F)
    tr.inject(status(1, None, 0x02, 0x00))      # the status from before, no change bits
    assert wait_until(lambda: p.state.source == 0x8D)


def test_a_switched_off_machine_repeating_its_source_stays_off(fake_bus):
    p, m, tr = make(fake_bus)
    assert p.standby().result(timeout=2).play_state == PlayState.STANDBY
    tr.inject(status(1, None, 0x02, 0x00, media=False))     # reads as playing, no change bits
    time.sleep(0.1)
    assert p.state.play_state == PlayState.STANDBY
    tr.inject(status(1, 1, 0x02, 0x08))                     # the disc runs: the machine is on
    assert wait_until(lambda: p.state.is_playing)


def connect_answers(tr, signals):
    """A master that answers the connection with `signals`, a list of 0x44
    telegrams, and the key and the presence question as a master does."""
    def answer(sent):
        if sent.payload_type == 0x45:
            for i, tg in enumerate(signals):      # in order, a little apart
                tr.inject(tg, delay=0.02 * (i + 1))
            return []
        return master_answers(sent)
    return answer


def radio_status() -> Telegram:
    raw = bytearray(STATUS)
    raw[10], raw[15], raw[21] = 0x6F, 0x20, 0x02
    raw[-2] = checksum(bytes(raw[:-2]))
    return Telegram.parse(bytes(raw))


def test_a_source_is_connected_to_with_the_key_and_no_source_key(fake_bus):
    from bus_support import connected
    bus, tr = fake_bus
    tr.responder = connect_answers(tr, [connected(0x6F), radio_status()])
    p = MusicSystem(bus, quick(), press_timeout_s=1.0)
    p.start()
    p.select_source(BS9000.source("RADIO")).result(timeout=3)
    assert [t.hex for t in tr.sent[:4]] == [
        "8006010b0000005c010101f100",                  # the key asked of everyone
        "c106010a0000005c0104013400",                  # and acknowledged to the one that gave it
        "c106010b0000000403040a0100e900",              # the master there?
        "c106010b000000450701026f0002010000" + "94" + "00",   # connect to the radio
    ]
    assert keys_sent(tr) == []
    assert p.lock.held


def test_the_master_leaving_a_source_is_answered_with_a_standby_of_that_link(fake_bus):
    from bus_support import connected
    bus, tr = fake_bus
    left = Telegram.build(0x06, 0xC1, 0x14, 0x44,
                          bytes.fromhex("026f000201000201000000038d"), flag=0x07)
    tr.responder = connect_answers(tr, [left, connected(0x8D), status(1, 1, 0x02, 0x20)])
    p = MusicSystem(bus, quick(), press_timeout_s=1.0)
    p.start()
    p.select_source(BS9000.main).result(timeout=3)
    standby = [t for t in tr.sent if t.payload_type == 0x10]
    assert [t.body.hex() for t in standby] == ["c106010a00000010030301" + "0002"]


def test_a_refused_connection_is_a_failure_with_its_reason(fake_bus):
    bus, tr = fake_bus
    refused = Telegram.build(0x06, 0xC1, 0x14, 0x44, bytes.fromhex("026f3000"), flag=0x09)
    tr.responder = connect_answers(tr, [refused])
    p = MusicSystem(bus, quick(), press_timeout_s=1.0)
    p.start()
    try:
        p.select_source(BS9000.source("RADIO")).result(timeout=3)
        assert False, "a refusal must fail"
    except OperationFailed as e:
        assert "refused" in str(e) and "3000" in str(e)
    assert keys_sent(tr) == []


def test_an_unanswered_connection_is_asked_twice_and_then_fails_without_a_key(fake_bus):
    bus, tr = fake_bus
    tr.responder = connect_answers(tr, [])
    p = MusicSystem(bus, quick(), press_timeout_s=1.0, source_timeout_s=0.2)
    p.start()
    try:
        p.select_source(BS9000.source("RADIO")).result(timeout=5)
        assert False, "silence must fail"
    except OperationFailed as e:
        assert "twice" in str(e)
    assert len([t for t in tr.sent if t.payload_type == 0x45]) == 2
    assert keys_sent(tr) == []


def test_standby_with_a_link_releases_the_link(fake_bus):
    p, m, tr = make(fake_bus)
    p.select_source(BS9000.main).result(timeout=3)
    assert p.standby().result(timeout=2).play_state == PlayState.STANDBY
    assert tr.sent[-1].body.hex() == "c106010a0000001102020100"
    assert p.connected is None


def test_keys_go_as_keys_for_the_connected_source_and_as_a_remote_s_keys_without_a_link(fake_bus):
    p, m, tr = make(fake_bus)
    p.next().result(timeout=2)
    assert [t.payload_type for t in tr.sent if decode_beo4(t)] == [0x20]
    p.select_source(BS9000.main).result(timeout=3)
    p.next().result(timeout=2)
    assert [t.payload_type for t in tr.sent if decode_beo4(t)] == [0x20, 0x0D]


def test_the_link_follows_the_master(fake_bus):
    from bus_support import connected
    p, m, tr = make(fake_bus)
    p.select_source(BS9000.main).result(timeout=3)
    # another room moves the master to the radio, and us with it
    tr.inject(Telegram.build(0x06, 0xC1, 0x14, 0x44, bytes.fromhex("028d000201000201000000036f"), flag=0x07))
    assert wait_until(lambda: p.connected == 0x6F)
    tr.inject(connected(0x8D))
    assert wait_until(lambda: p.connected == 0x8D)
    # everything off on the bus ends it
    tr.inject(Telegram.from_body_hex("80c0010a000000110001"))
    assert wait_until(lambda: p.connected is None)
    assert not any(t.payload_type == 0x10 for t in tr.sent)      # nothing answered when not asked


def test_a_machine_waiting_for_a_video_master_nobody_answers_says_so_once(fake_bus, monkeypatch, caplog):
    from beo.masterlink import music_system
    monkeypatch.setattr(music_system, "VIDEO_MASTER_ANSWER_S", 0.05)
    p, m, tr = make(fake_bus)
    question = Telegram.from_body_hex("c0c1010b000000040304010200")
    answer = Telegram.from_body_hex("c1c00114000000040304020101")
    with caplog.at_level("WARNING", logger="beo.masterlink.music_system"):
        tr.inject(question, delay=0.01)
        tr.inject(answer, delay=0.02)
        time.sleep(0.2)
        assert "option 1" not in caplog.text            # a video master answered
        tr.inject(question)
        time.sleep(0.2)
        assert caplog.text.count("option 1") == 1
        tr.inject(question)
        time.sleep(0.2)
        assert caplog.text.count("option 1") == 1       # said once, not on every question
    p.close()
