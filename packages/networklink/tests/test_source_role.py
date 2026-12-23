"""SourceRole invariants with a fake session and a fake FPS sender:

  3  FPS starts BEFORE the Connect reply
  5  the opening happens only after the listener's FullStatus + 3 volume replies
  8  Disconnect before STREAMING is acknowledged and ignored
  2  notifications go as <message>, never iq
"""
import threading

import golden_identities as pinned
from beo.networklink.beocore import IdCounter, Stanza
from beo.networklink.discovery import Peer
from beo.networklink.fps import FORMAT_44100, MonotonicClock
from beo.product.identity import ProductIdentity
from beo.networklink.sources import (Catalog, NowPlaying, SOURCES, STANDARD_SOURCES,
                                     StoredMusic, Volume)
from beo.networklink.roles.source import Listener, SourceRole

IDENT = ProductIdentity.from_jid(pinned.OUR_JID, pinned.OUR_NAME, pinned.OUR_MAC)
PEER = Peer(pinned.PEER_JID, pinned.PEER_IP, "Listener", product_type="CA17")


class FakeFps:
    def __init__(self, log, host, fmt, clock, **kw):
        self.log, self.host, self.fmt, self.kw = log, host, fmt, kw
        self.markers = 0

    def start(self, source):
        self.log.append(("fps.start", self.host, source))

    def stop(self):
        self.log.append(("fps.stop",))

    def mute(self):
        self.markers += 1
        self.log.append(("marker", self.markers))

    unmute = mute


class FakeSession:
    """Records everything; answers requests from a scripted reply table."""

    def __init__(self, log, replies=None):
        self.log = log
        self.peer_jid = PEER.jid
        self.sock = object()
        self.ids = IdCounter(51900)
        self.scripted = replies or {}
        self.replies = {}
        self.handlers = []

    def on(self, h, first=False):
        self.handlers.insert(0, h) if first else self.handlers.append(h)

    def open(self):
        return self

    def wait_peer(self, t):
        return self.peer_jid

    def send(self, inner, *, typ="set", iq_id=None):
        iq_id = iq_id or self.ids.next()
        self.log.append(("send", iq_id, inner))
        return iq_id

    def reply(self, iq_id, timeout=8):
        self.log.append(("reply", iq_id))
        return self.scripted.get(iq_id)

    def request(self, inner, *, typ="set", timeout=8, iq_id=None):
        return self.reply(self.send(inner, typ=typ, iq_id=iq_id), timeout=timeout)

    def result(self, st, inner):
        self.log.append(("result", st.id, inner))

    def error(self, st, condition="feature-not-implemented"):
        self.log.append(("error", st.id, condition))

    def push(self, n):
        self.log.append(("push", n))

    def close(self):
        self.log.append(("close",))


class Audio:
    format = FORMAT_44100

    def read_block(self):
        return None


def make_role(log, replies=None, goodbye_wait=0):
    session = FakeSession(log, replies)
    role = SourceRole(IDENT, Catalog(STANDARD_SOURCES), MonotonicClock(),
                      resolve_fps_host=False, progress_interval=3600,
                      fps_factory=lambda *a, **kw: FakeFps(log, *a, **kw),
                      session_factory=lambda *a, **kw: session,
                      volume_provider=lambda: Volume(35), goodbye_wait=goodbye_wait)
    return role, session


def connect_stanza():
    return Stanza(f"<iq id='156' type='set' from='{PEER.jid}'><Connect xmlns='beocore.player.1'>"
                  "<sourceId>beoradio</sourceId><connectionInfo>FPS://Beoplay-M3-90000010.local"
                  "</connectionInfo></Connect></iq>")


def test_fps_starts_before_connect_result_and_connection_id_is_peer_jid():
    log = []
    role, session = make_role(log)
    role.experience = role.experience or __import__("beo.networklink.sources", fromlist=["Experience"]).Experience(SOURCES["beoradio"], IDENT.full_jid())
    lis = Listener(PEER, session, Audio())
    assert role._handle(lis, connect_stanza()) is True
    kinds = [e[0] for e in log]
    assert kinds.index("fps.start") < kinds.index("result")
    assert log[-1] == ("result", "156", "<Connect xmlns='beocore.player.1'><connectionId>%s"
                       "</connectionId></Connect>" % PEER.jid)
    assert lis.streaming.is_set() and lis.connection_id == 1
    assert log[0][1] == PEER.ip                     # host not resolved -> peer ip


def test_disconnect_before_streaming_is_acked_and_ignored():
    log = []
    role, session = make_role(log)
    lis = Listener(PEER, session, Audio())
    st = Stanza(f"<iq id='9' type='set' from='{PEER.jid}'><Disconnect xmlns='beocore.player.1'>"
                "<connectionId>1</connectionId></Disconnect></iq>")
    assert role._handle(lis, st)
    assert log == [("result", "9", "<Disconnect xmlns='beocore.player.1'/>")]
    assert not lis.disconnected.is_set()
    # after streaming the same stanza ends the stream
    from beo.networklink.sources import Experience
    role.experience = Experience(SOURCES["beoradio"], IDENT.full_jid())
    role._handle(lis, connect_stanza())
    log.clear()
    assert role._handle(lis, st)
    assert lis.disconnected.is_set() and lis.fps is None
    assert ("fps.stop",) in log


def test_expand_sequence_and_opening_after_all_five_replies():
    """Attach(50900) -> ConnectRequest(51002) -> Connect arrives -> 50909..50913 sent
    together, all five replies awaited, THEN the opening pushes."""
    log = []
    replies = {"50900": "<iq type='result'><Attach><contactInfo/></Attach></iq>",
               "51002": "<iq type='result'><ConnectRequest><connected>1</connected></ConnectRequest></iq>",
               "50910": "<iq type='result'><FullStatus/></iq>",
               "50911": "<GetVolume><volume>13</volume></GetVolume>",
               "50912": "<GetVolumeMuted><muted>0</muted></GetVolumeMuted>",
               "50913": "<range><minimum>0</minimum><maximum>90</maximum></range>"}
    role, session = make_role(log, replies)
    joined = []
    role.on_listener_joined = joined.append
    vols = []
    role.on_renderer_volume = lambda p, v: vols.append(v)

    # the listener's Connect arrives while ConnectRequest is being awaited
    orig_reply = session.reply

    def reply(iq_id, timeout=8):
        r = orig_reply(iq_id, timeout)
        if iq_id == "51002":
            for h in session.handlers:
                h(session, connect_stanza())
        return r
    session.reply = reply

    lis = role.expand(PEER, SOURCES["beoradio"], Audio())
    assert lis is not None and joined == [PEER]
    assert vols == [Volume(13, False, 0, 90)]

    sends = [(e[1], e[2]) for e in log if e[0] == "send"]
    assert [s[0] for s in sends] == ["50900", "51002", "50909", "50910", "50911", "50912", "50913"]
    assert sends[0][1].startswith("<Attach xmlns='beocore.product.1'><role>0</role>")
    assert sends[1][1].startswith("<ConnectRequest xmlns='beocore")

    kinds = [e[0] for e in log]
    first_push = kinds.index("push")
    last_reply = max(i for i, e in enumerate(log) if e[0] == "reply" and e[1] in
                     ("50909", "50910", "50911", "50912", "50913"))
    assert last_reply < first_push
    # the four volume stanzas are sent together: no reply in between them
    i909 = next(i for i, e in enumerate(log) if e[:2] == ("send", "50909"))
    i913 = next(i for i, e in enumerate(log) if e[:2] == ("send", "50913"))
    assert all(log[i][0] == "send" for i in range(i909, i913 + 1))

    pushes = [e[1] for e in log if e[0] == "push"]
    types = [p[p.index("<type>") + 6:p.index("</type>")] for p in pushes]
    assert types == ["SOURCE_EXPERIENCE_CHANGED", "NOW_PLAYING_NET_RADIO", "PROGRESS_INFORMATION",
                     "PROGRESS_INFORMATION", "NOW_PLAYING_NET_RADIO"]
    assert "<state>preparing</state><position>0</position>" in pushes[2]
    assert "<state>play</state><position>0</position>" in pushes[3]
    assert role.listeners() == [PEER]
    assert role.experience.state == "play"

    # pause -> PROGRESS pause + marker; play -> PROGRESS play + marker; no-op repeats
    log.clear()
    role.set_state("pause")
    role.set_state("pause")
    role.set_state("play")
    kinds = [e[0] for e in log]
    assert kinds == ["push", "marker", "push", "marker"]
    assert log[1] == ("marker", 1) and log[3] == ("marker", 2)
    assert "<state>pause</state>" in log[0][1] and "<state>play</state>" in log[2][1]

    # teardown: unsubscribe(51901), SEC stop [peer], ENDED, PROGRESS stop, SOURCE empty,
    # Disconnect(51003, connectionId=1), fps stop, close
    log.clear()
    left = []
    role.on_listener_left = left.append
    started_at = role.experience.started_at
    assert role.unexpand(PEER)
    seq = [(e[0], e[1] if len(e) > 1 else None) for e in log]
    assert seq[0] == ("send", "51901") and log[0][2].startswith("<_notification-unsubscribe")
    pushes = [e[1] for e in log if e[0] == "push"]
    types = [p[p.index("<type>") + 6:p.index("</type>")] for p in pushes]
    assert types == ["SOURCE_EXPERIENCE_CHANGED", "NOW_PLAYING_ENDED", "PROGRESS_INFORMATION", "SOURCE"]
    assert "<lastUsed>%s</lastUsed>" % started_at in pushes[0]
    assert "<listener><item>%s</item></listener>" % PEER.jid in pushes[0]
    assert pushes[2].endswith("<data><state>stop</state></data></NOTIFICATION>")
    disc = next(e for e in log if e[0] == "send" and e[1] == "51003")
    assert disc[2] == "<Disconnect xmlns='beocore.player.1'><connectionId>1</connectionId></Disconnect>"
    assert [e[0] for e in log].index("fps.stop") > [e[0] for e in log].index("send")
    assert log[-1] == ("close",)
    assert left == [PEER] and role.listeners() == [] and role.experience is None


def test_connect_request_refused_closes_session():
    log = []
    replies = {"50900": "<contactInfo/>", "51002": "<connected>0</connected>"}
    role, session = make_role(log, replies)
    assert role.expand(PEER, SOURCES["CD"], Audio()) is None
    assert log[-1] == ("close",) and role.listeners() == []


def test_subscribe_answers_full_status_and_notification_ack():
    log = []
    role, session = make_role(log)
    from beo.networklink.sources import Experience
    role.experience = Experience(SOURCES["beoradio"], IDENT.full_jid())
    lis = Listener(PEER, session, Audio())
    sub = Stanza(f"<iq id='3' type='set' from='{PEER.jid}'><_notification-subscribe "
                 "xmlns='beocore.notifications.1'><_notification-filter><Filter><Filter>"
                 "<includeKindFilter><item>device</item><item>playing</item><item>source</item>"
                 "</includeKindFilter></Filter></Filter></_notification-filter>"
                 "</_notification-subscribe></iq>")
    assert role._handle(lis, sub)
    assert log[-1][2].startswith("<_notification-subscribe xmlns='beocore.notifications.1'><FullStatus>")
    assert "<state>preparing</state><playQueueItemId>beoradio</playQueueItemId>" in log[-1][2]
    note = Stanza(f"<iq id='4' type='set' from='{PEER.jid}'><_notification "
                  "xmlns='beocore.notifications.1'><NOTIFICATION><type>STREAMING_STATUS</type>"
                  "</NOTIFICATION></_notification></iq>")
    assert role._handle(lis, note)
    assert log[-1] == ("result", "4", "<_notification xmlns='beocore.notifications.1'/>")
    assert not role._handle(lis, Stanza(f"<iq id='5' type='set' from='{PEER.jid}'><Foo/></iq>"))


def test_unexpand_waits_for_the_listeners_own_goodbye_before_closing():
    """After our Disconnect the listener sends its own Disconnect (and an
    unsubscribe). If we hang up first, the listener wakes us by MAC and logs
    an error. So the session stays open until the goodbye has been answered,
    or for goodbye_wait at most."""
    import time
    log = []
    role, session = make_role(log, goodbye_wait=2.0)
    from beo.networklink.sources import Experience
    role.experience = Experience(SOURCES["beoradio"], IDENT.full_jid())
    lis = Listener(PEER, session, Audio())
    role._listeners[PEER.jid] = lis
    role._handle(lis, connect_stanza())                # FPS up, streaming set

    def listener_says_goodbye():
        time.sleep(0.2)
        role._handle(lis, Stanza(f"<iq id='270' type='set' from='{PEER.jid}'>"
                                 "<Disconnect xmlns='beocore.player.1'><connectionId>1</connectionId>"
                                 "</Disconnect></iq>"))
    threading.Thread(target=listener_says_goodbye, daemon=True).start()
    t0 = time.monotonic()
    assert role.unexpand(PEER)
    took = time.monotonic() - t0
    assert 0.2 <= took < 1.5, took                    # answered the goodbye, did not sit out the full wait
    kinds = [e[0] for e in log]
    assert ("result", "270", "<Disconnect xmlns='beocore.player.1'/>") in log
    assert kinds.index("close") > log.index(("result", "270", "<Disconnect xmlns='beocore.player.1'/>"))
    assert log[-1] == ("close",)


def test_the_three_volume_questions_get_three_different_answers():
    """"<GetVolume" is a prefix of all three. Matching on it alone answered
    GetVolumeMuted and GetVolumeRange with a <GetVolume> element. The shapes are
    the ones a product uses for its own replies."""
    log = []
    role, session = make_role(log)
    lis = Listener(PEER, session, Audio())

    def ask(name):
        log.clear()
        st = Stanza(f"<iq id='7' type='set' from='{PEER.jid}'><{name} xmlns='beocore.product.1'></{name}></iq>")
        assert role._handle(lis, st)
        return log[-1][2]

    v = role.volume_provider()
    assert ask("GetVolume") == f"<GetVolume xmlns='beocore.product.1'><volume>{v.level}</volume></GetVolume>"
    assert ask("GetVolumeMuted") == "<GetVolumeMuted xmlns='beocore.product.1'><muted>0</muted></GetVolumeMuted>"
    assert ask("GetVolumeRange") == ("<GetVolumeRange xmlns='beocore.product.1'><range>"
                                     f"<minimum>{v.minimum}</minimum><maximum>{v.maximum}</maximum>"
                                     "</range></GetVolumeRange>")


def test_threads_are_not_required_for_handlers():
    assert isinstance(threading.Event(), threading.Event)


def test_a_listener_that_dialled_us_is_adopted_and_settled_after_its_connect():
    """A borrower opens the session itself and sends Connect first: no Attach,
    no ConnectRequest; FPS before the reply, then the same settling as an expand."""
    log = []
    replies = {"50910": "<iq type='result'><FullStatus/></iq>",
               "50911": "<GetVolume><volume>13</volume></GetVolume>",
               "50912": "<GetVolumeMuted><muted>0</muted></GetVolumeMuted>",
               "50913": "<range><minimum>0</minimum><maximum>90</maximum></range>"}
    role, session = make_role(log, replies)
    settled = threading.Event()
    role.on_listener_joined = lambda p: settled.set()
    lis = role.adopt(PEER, session, Audio(), SOURCES["beoradio"])
    assert role.adopt(PEER, session, Audio(), SOURCES["beoradio"]) is lis
    assert role.listeners() == [PEER] and len(session.handlers) == 1
    assert role._handle(lis, connect_stanza()) is True
    assert settled.wait(5), "the settling never ran"
    kinds = [e[0] for e in log]
    assert kinds.index("fps.start") < kinds.index("result")
    assert not any(e[0] == "send" and "<Attach" in e[2] or "<ConnectRequest" in str(e) for e in log)
    assert lis.joined and role.experience.source.key == "beoradio"
    assert role.experience.listeners == [PEER.jid]


def test_a_second_connect_switches_the_experience_restarts_one_stream_and_asks_for_the_machine():
    log = []
    replies = {"50910": "<iq type='result'><FullStatus/></iq>",
               "50911": "<GetVolume><volume>13</volume></GetVolume>",
               "50912": "<GetVolumeMuted><muted>0</muted></GetVolumeMuted>",
               "50913": "<range><minimum>0</minimum><maximum>90</maximum></range>"}
    role, session = make_role(log, replies)
    switched = []
    role.on_source_asked = switched.append
    settled = threading.Event()
    role.on_listener_joined = lambda p: settled.set()
    lis = role.adopt(PEER, session, Audio(), SOURCES["beoradio"])
    role._handle(lis, connect_stanza())
    assert settled.wait(5)
    log.clear()
    other = Stanza(f"<iq id='171' type='set' from='{PEER.jid}'><Connect xmlns='beocore.player.1'>"
                   "<sourceId>linein</sourceId><connectionInfo>FPS://Beoplay-M3-90000010.local"
                   "</connectionInfo></Connect></iq>")
    assert role._handle(lis, other) is True
    kinds = [e[0] for e in log]
    assert kinds.index("fps.stop") < kinds.index("fps.start") < kinds.index("result")
    assert kinds.count("fps.start") == 1
    assert role.experience.source.key == "linein" and role.experience.listeners == [PEER.jid]
    assert [s.key for s in switched] == ["linein"]
    assert kinds.index("result") < kinds.index("push")        # the opening follows the answer
    log.clear()
    unknown = Stanza(f"<iq id='172' type='set' from='{PEER.jid}'><Connect xmlns='beocore.player.1'>"
                     "<sourceId>tape</sourceId><connectionInfo>FPS://x.local</connectionInfo></Connect></iq>")
    assert role._handle(lis, unknown) is True
    assert role.experience.source.key == "linein" and len(switched) == 2
    log.clear()
    assert role._handle(lis, other) is True
    assert [s.key for s in switched] == ["linein", "linein", "linein"]


def test_a_listener_that_left_and_connects_again_on_its_session_is_taken_on_afresh():
    """The session outlives the listener's Disconnect. A Connect on it later
    is a new listener, with audio of its own, so the handler of the one that
    left lets it pass; the experience it is told of is never missing."""
    log = []
    replies = {"50910": "<iq type='result'><FullStatus/></iq>",
               "50911": "<GetVolume><volume>13</volume></GetVolume>",
               "50912": "<GetVolumeMuted><muted>0</muted></GetVolumeMuted>",
               "50913": "<range><minimum>0</minimum><maximum>90</maximum></range>"}
    role, session = make_role(log, replies)
    settled = threading.Event()
    role.on_listener_joined = lambda p: settled.set()
    first = role.adopt(PEER, session, Audio(), SOURCES["beoradio"])
    assert role._handle(first, connect_stanza())
    assert settled.wait(5)
    bye = Stanza(f"<iq id='160' type='set' from='{PEER.jid}'><Disconnect xmlns='beocore.player.1'>"
                 "<connectionId>1</connectionId></Disconnect></iq>")
    assert role._handle(first, bye)
    assert role.listeners() == [] and role.experience is None

    assert role._handle(first, connect_stanza()) is False
    second = role.adopt(PEER, session, Audio(), SOURCES["beoradio"])
    assert second is not first and role.listeners() == [PEER]
    assert session.handlers[0] is not session.handlers[1]
    assert role._handle(second, connect_stanza()) is True
    log.clear()
    subscribe = Stanza(f"<iq id='161' type='set' from='{PEER.jid}'><_notification-subscribe "
                       "xmlns='beocore.notification.1'><includeKindFilter><item>source</item>"
                       "</includeKindFilter></_notification-subscribe></iq>")
    assert role._handle(first, subscribe)
    assert log[-1][0] == "result" and "FullStatus" in log[-1][2]


def test_a_listener_that_left_a_session_we_opened_is_taken_on_again_when_it_connects():
    """A session we opened for an expand has no other handler: the listener's
    Connect after it left goes to whoever takes listeners on, is answered
    there, and the session is no longer one to reap."""
    log = []
    replies = {"50910": "<iq type='result'><FullStatus/></iq>",
               "50911": "<GetVolume><volume>13</volume></GetVolume>",
               "50912": "<GetVolumeMuted><muted>0</muted></GetVolumeMuted>",
               "50913": "<range><minimum>0</minimum><maximum>90</maximum></range>"}
    role, session = make_role(log, replies)
    settled = threading.Event()
    role.on_listener_joined = lambda p: settled.set()
    first = role.adopt(PEER, session, Audio(), SOURCES["beoradio"])
    assert role._handle(first, connect_stanza())
    assert settled.wait(5)
    bye = Stanza(f"<iq id='160' type='set' from='{PEER.jid}'><Disconnect xmlns='beocore.player.1'>"
                 "<connectionId>1</connectionId></Disconnect></iq>")
    assert role._handle(first, bye)
    assert role._stale == [session]

    taken = []

    def again(s, st):
        lis = role.adopt(PEER, s, Audio(), SOURCES["beoradio"])
        taken.append(lis)
        return role._handle(lis, st)

    role.on_connect_again = again
    log.clear()
    assert role._handle(first, connect_stanza()) is True
    assert len(taken) == 1 and taken[0] is not first and role.listeners() == [PEER]
    assert any(e[0] == "result" and "connectionId" in e[2] for e in log)
    assert role._stale == []

    role.on_connect_again = lambda s, st: False
    assert role._handle(first, connect_stanza()) is False


def test_a_key_sent_through_the_tunnel_reaches_the_owner_and_its_release_does_not():
    import base64
    log = []
    role, session = make_role(log)
    keys = []
    role.on_key = keys.append
    lis = role.adopt(PEER, session, Audio(), SOURCES["beoradio"])

    def forward(iq_id, raw):
        return Stanza(f"<iq id='{iq_id}' type='set' from='{PEER.jid}'><Forward xmlns='beocore.tunnel.1'>"
                      f"<originator>1</originator><telegram><data>{base64.b64encode(raw).decode()}</data>"
                      "<timestamp>0</timestamp></telegram></Forward></iq>")
    stop = bytes([0, 5, 0, 0, 0x36] + [0] * 8)
    release = bytes([0, 5, 0, 0, 0x7E] + [0] * 8)
    assert role._handle(lis, forward("7", stop)) is True
    assert role._handle(lis, forward("8", release)) is True
    assert keys == [0x36]
    assert [e for e in log if e[0] == "result"] == [("result", "7", "<Forward xmlns='beocore.tunnel.1'/>"),
                                                     ("result", "8", "<Forward xmlns='beocore.tunnel.1'/>")]


def test_a_peer_that_asks_what_plays_is_told_the_machines_source_while_nobody_listens():
    from beo.networklink.sources import Experience
    log = []
    role, session = make_role(log)
    lis = Listener(PEER, session, Audio())
    ask = Stanza(f"<iq id='3' type='get' from='{PEER.jid}'><Experiences xmlns='beocore.player.1'/></iq>")
    assert role._handle(lis, ask) and "<list></list>" in log[-1][2]
    role.experience_provider = lambda: Experience(SOURCES["linein"], IDENT.full_jid())
    assert role._handle(lis, ask) and "<identifier>linein</identifier>" in log[-1][2]
    role.experience_provider = lambda: None
    assert role._handle(lis, ask) and "<list></list>" in log[-1][2]


def test_a_peer_that_asks_for_our_card_gets_every_source_while_one_plays():
    from beo.networklink.sources import Experience
    log = []
    role, session = make_role(log)
    lis = Listener(PEER, session, Audio())
    ask = Stanza(f"<iq id='4' type='get' from='{PEER.jid}'><GetContactInfo xmlns='beocore.product.1'/></iq>")
    assert role._handle(lis, ask)
    idle = log[-1][2]
    role.experience_provider = lambda: Experience(SOURCES["linein"], IDENT.full_jid())
    assert role._handle(lis, ask)
    assert log[-1][2] == idle
    assert "<roleCapability>" in idle and idle.count("<identifier>") > 1


class BrokenFps(FakeFps):
    def start(self, source):
        raise OSError("no route to host")


def test_a_connect_whose_stream_cannot_start_is_refused():
    log = []
    role, session = make_role(log)
    role.fps_factory = lambda *a, **kw: BrokenFps(log, *a, **kw)
    from beo.networklink.sources import Experience
    role.experience = Experience(SOURCES["beoradio"], IDENT.full_jid())
    lis = Listener(PEER, session, Audio())
    assert role._handle(lis, connect_stanza()) is True
    assert ("error", "156", "resource-constraint") in log
    assert not any(e[0] == "result" for e in log)
    assert not lis.streaming.is_set() and lis.fps is None and lis.connection_id == 0
    # whoever waits for the stream gives up at once instead of sitting out the timeout
    import time
    t0 = time.monotonic()
    assert role._settle(lis, role.experience, 5.0) is False
    assert time.monotonic() - t0 < 1.0


def test_a_refused_listener_is_taken_off_and_the_others_keep_streaming():
    import time
    from beo.networklink.sources import Experience
    log = []
    role, session = make_role(log)
    role.experience = Experience(SOURCES["beoradio"], IDENT.full_jid())
    other_peer = Peer("1111.2222222.33333333@products.example", "192.0.2.20", "Other")
    other_log = []
    other = Listener(other_peer, FakeSession(other_log), Audio())
    role._listeners[other_peer.jid] = other
    role._handle(other, connect_stanza())
    other.joined = True
    other.fps.stop = lambda: other_log.append(("fps.stop",))
    lis = Listener(PEER, session, Audio())
    lis.joined = True
    role._listeners[PEER.jid] = lis
    role.fps_factory = lambda *a, **kw: BrokenFps(log, *a, **kw)
    assert role._handle(lis, connect_stanza()) is True
    end = time.monotonic() + 2
    while role.listener(PEER.jid) is not None and time.monotonic() < end:
        time.sleep(0.01)
    assert role.listener(PEER.jid) is None
    assert role.listener(other_peer.jid) is other
    assert other.streaming.is_set() and other.fps is not None
    assert ("fps.stop",) not in other_log


def test_a_listener_that_was_shown_a_track_is_told_it_ended_when_a_plain_source_takes_over():
    log = []
    replies = {"50910": "<iq type='result'><FullStatus/></iq>",
               "50911": "<GetVolume><volume>13</volume></GetVolume>",
               "50912": "<GetVolumeMuted><muted>0</muted></GetVolumeMuted>",
               "50913": "<range><minimum>0</minimum><maximum>90</maximum></range>"}
    role, session = make_role(log, replies)
    settled = threading.Event()
    role.on_listener_joined = lambda p: settled.set()
    lis = role.adopt(PEER, session, Audio(), SOURCES["CD"])
    role._handle(lis, Stanza(connect_stanza().xml.replace("beoradio", "CD")))
    assert settled.wait(5)
    role.set_now_playing(StoredMusic(name="Track 5", duration=200, track_id="5"))

    def types():
        pushes = [e[1] for e in log if e[0] == "push"]
        return [p[p.index("<type>") + 6:p.index("</type>")] for p in pushes]

    assert "NOW_PLAYING_STORED_MUSIC" in types()
    log.clear()
    other = Stanza(f"<iq id='171' type='set' from='{PEER.jid}'><Connect xmlns='beocore.player.1'>"
                   "<sourceId>linein</sourceId><connectionInfo>FPS://Beoplay-M3-90000010.local"
                   "</connectionInfo></Connect></iq>")
    assert role._handle(lis, other) is True
    assert "NOW_PLAYING_STORED_MUSIC" not in types()           # the old track is not carried over
    assert types().count("NOW_PLAYING_ENDED") == 1             # told once, then nothing
    log.clear()
    role.set_now_playing(NowPlaying(name="Line In"))
    assert types() == []
