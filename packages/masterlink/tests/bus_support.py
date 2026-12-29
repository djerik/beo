"""Shared waiting helper for the bus tests.

It lived in conftest.py and was imported from there directly, which pytest
discourages and which breaks outright in a monorepo: two packages each with a
tests/conftest.py put the same module name on sys.path twice.
"""
import time


def wait_until(pred, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


def master_answers(sent, connected_status=None):
    """What a master answers a link room that changes source: the key, the
    presence question, and CONNECTED to the source asked for, followed by
    `connected_status(code)` when that gives the machine's own status."""
    from beo.masterlink.codec import LOCK_REQUEST, LOCK_TRANSFER, RESP, Telegram, lock_telegram
    if sent.payload_type == 0x5C and sent.flag == LOCK_REQUEST:
        return [lock_telegram(LOCK_TRANSFER, sent.frm, frm=0xC1)]
    if sent.payload_type == 0x04 and sent.typ == 0x0B:
        return [Telegram.build(sent.frm, sent.to, RESP, 0x04, bytes([0x01, 0x02, 0x01]), flag=0x04)]
    if sent.payload_type == 0x45:
        code = sent.payload[1]
        out = [connected(code, to=sent.frm, frm=sent.to)]
        extra = connected_status(code) if connected_status else None
        return out + ([extra] if extra is not None else [])
    return []


def connected(code, *, to=0x06, frm=0xC1, signal=0x05):
    """A master's 0x44: connected (05) to a source, or another signal."""
    from beo.masterlink.codec import RESP, Telegram
    return Telegram.build(to, frm, RESP, 0x44,
                          bytes([0x02, code, 0x00, 0x02, 0x01, 0x00, 0x01, 0x00, 0x00, 0x00, 0xFF]),
                          flag=signal)
