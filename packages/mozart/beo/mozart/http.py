"""The HTTP server the app, other products and the page talk to."""
from __future__ import annotations

import json
import queue
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler

from . import facade
from .beozone import (BEOZONE_SPEAKER, BEOZONE_STREAM, LEGACY_ROUTES, NOTIFY_KEEPALIVE_S,
                      activate_zone_source, notify_line)
from .static import GET_ROUTES

# What the app, other products and the product's page ask for every few
# seconds: logged only at DEBUG, or it buries everything else in the log.
ROUTINE = ("/Ping", "/BeoNotify/Notifications", "/api/v1/beolink/listeners",
           "/api/v1/beolink/peers", "/web/peer", "/web/sources")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # http.server sends headers and body separately; with Nagle on, every
    # response waited ~15 ms for the client's ACK.
    disable_nagle_algorithm = True

    def _send(self, obj, code=200):
        # HTTP forbids a body on a 204, and a client that reads for a
        # Content-Length of 2 on one hangs on the next request.
        if code == 204:
            self.send_response(204)
            self._flush_with_body(b"")
            return
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self._flush_with_body(body)

    def _flush_with_body(self, body: bytes):
        """end_headers() + body as a single send."""
        self._headers_buffer.append(facade.CRLF)
        self.wfile.write(b"".join(self._headers_buffer) + body)
        self._headers_buffer = []

    def _read_body(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        return self.rfile.read(n) if n else b""

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = urllib.parse.parse_qs(parsed.query)
        # Who is asking matters as much as what they ask for: it decides
        # whether a 404 hits the app, another product, or nobody.
        (facade.log.debug if path.startswith(ROUTINE) else facade.log.info)(
            "GET  %-46s <- %s", self.path, self.client_address[0])

        for prefix, handler in facade._served.items():
            if path == prefix or path.startswith(prefix + "/"):
                return handler(self, path)

        # The long notification stream: line-delimited JSON, connection held
        # open, every line beginning with '{' (docs/app-protocol.md §10).
        if path == "/BeoNotify/Notifications":
            facade.log.debug("     -> notification stream opened")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Connection", "keep-alive")
            self.send_header("Cache-Control", "no-cache")
            self._headers_buffer.append(facade.CRLF)
            self.wfile.write(b"".join(self._headers_buffer))
            self._headers_buffer = []
            q, first = facade.beonotify.open()
            try:
                for item in first:
                    self.wfile.write(notify_line(item))
                self.wfile.flush()
                while True:
                    try:
                        self.wfile.write(notify_line(q.get(timeout=NOTIFY_KEEPALIVE_S)))
                    except queue.Empty:
                        # An empty line keeps the connection, as a product's own does.
                        self.wfile.write(b"\r\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                facade.log.debug("     -> notification stream closed")
            finally:
                facade.beonotify.close(q)
            return

        if path == "/api/v1/content":
            start = qs.get("startWith", [""])[0]
            items = facade.content_items(start)
            facade.log.info("     -> %d content items for startWith=%r", len(items), start)
            return self._send(items)

        for table in (GET_ROUTES, LEGACY_ROUTES):
            if path in table:
                payload = table[path]()
                if payload is facade.NOT_FOUND:
                    facade.log.info("     -> 404 (feature not present on this product)")
                    return self._send({}, 404)
                if payload is facade.NO_CONTENT:
                    facade.log.info("     -> 204 (no group yet)")
                    return self._send({}, 204)
                return self._send(payload)

        # The app reads the group out of this BeoZone surface: who can be
        # added, and who listens now. The source id is the BeoZone shape,
        # CD:jid, not a Mozart content path (docs/app-protocol.md §10).
        if path == "/BeoZone/Zone/ActiveSources":
            jid = facade.nl_jid()
            cds = [f"CD:{jid}"]
            free = [p["jid"] for p in facade.peers()]
            return self._send({"primaryExperience": {
                "source": {
                    "id": f"CD:{jid}",
                    "friendlyName": "Beosound 9000",
                    "sourceType": {"type": "CD"},
                    "category": "MUSIC",
                    "inUse": True,
                    "linkable": True,
                    "product": {"jid": jid, "friendlyName": facade.FRIENDLY},
                    "_capabilities": {"editable": ["id"], "value": {"id": cds}},
                },
                "listenerList": {
                    "listener": [{"jid": j} for j in facade._beolink_listeners],
                    "_capabilities": {"editable": ["listener.jid"],
                                      "value": {"listener.jid": free}},
                    "_links": {"/relation/create":
                               {"href": "./primaryExperience/"}},
                },
            }})

        # 404, not {}: see NOT_FOUND.
        facade.log.warning("     UNHANDLED GET %s  -> 404 (add a route if the app needs it)", path)
        self._send({}, 404)

    def _write_like(self, verb):
        body = self._read_body()
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")
        facade.log.info("%s %s <- %s  body=%s", verb, self.path,
                 getattr(self, "client_address", ("?",))[0],
                 body[:400].decode("utf-8", "replace"))

        for prefix, handler in facade._served.items():
            if path == prefix or path.startswith(prefix + "/"):
                self.body = body
                return handler(self, path)

        # The app talks to a product it knows as a converter over the
        # BeoZone surface: choosing the source, bringing listeners in and
        # letting them go, and standby, by removing the experience. Its own
        # screen for such a product has no keypad, but other products may
        # send digits.
        if path == "/BeoZone/Zone/ActiveSources" and verb.strip() in ("POST", "PUT"):
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                return self._send({"error": "bad json"}, 400)
            source = ((data.get("primaryExperience") or {}).get("source") or {}) if isinstance(data, dict) else {}
            return self._send({}, 200 if activate_zone_source(source.get("id")) else 404)
        # A digit, as a converter passes it to the machine: on discs, the disc.
        if path == "/BeoZone/Zone/Digits" and verb.strip() in ("POST", "PUT"):
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                return self._send({"error": "bad json"}, 400)
            digit = data.get("digits") if isinstance(data, dict) else None
            if not isinstance(digit, int) or isinstance(digit, bool):
                return self._send({}, 400)
            return self._send({}, 200 if facade.trigger_content(f"{facade.CLASSICS_PREFIX}{digit}") else 404)
        if path == "/BeoZone/Zone/ActiveSources/primaryExperience":
            if verb.strip() == "DEL":
                jid = urllib.parse.parse_qs(parsed.query).get("jid", [""])[0]
                if jid:
                    facade.unexpand(jid)
                else:
                    facade.go_standby()
                return self._send({}, 200)
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                return self._send({"error": "bad json"}, 400)
            listener = (data.get("listener") or data.get("Listener") or {}) if isinstance(data, dict) else {}
            jid = listener.get("jid") if isinstance(listener, dict) else None
            if not jid:
                return self._send({}, 400)
            return self._send({}, 200 if facade.expand_to(jid) else 404)

        # What other products send to a product's BeoZone surface: PUT and
        # POST alike, since they differ between them.
        if path.startswith("/BeoZone/Zone/Stream/"):
            command = BEOZONE_STREAM.get(path[len("/BeoZone/Zone/Stream/"):])
            return self._send({}, 204 if command and facade.playback_command(command) == 200 else 404)
        if path in (BEOZONE_SPEAKER, BEOZONE_SPEAKER + "/Level", BEOZONE_SPEAKER + "/Muted"):
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                return self._send({"error": "bad json"}, 400)
            values = data.get("speaker", data) if isinstance(data, dict) else {}
            level = values.get("level")
            level = level if isinstance(level, (int, float)) and not isinstance(level, bool) else None
            muted = values.get("muted") if isinstance(values.get("muted"), bool) else None
            if level is None and muted is None:
                return self._send({}, 400)
            facade.set_volume(level=level, muted=muted)
            return self._send({}, 204)

        if path.startswith("/api/v1/sound/volume"):
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                return self._send({"error": "bad json"}, 400)
            # The app takes 201 as done on these three, and anything else as
            # a failure: a 200 moves the volume and still shows an error.
            if path.endswith("/level"):
                return self._send(facade.set_volume(level=data.get("level")), 201)
            if path.endswith("/mute"):
                return self._send(facade.set_volume(muted=data.get("muted")), 201)
            if path.endswith("/settings"):
                mx = data.get("maximum", {}).get("level") if isinstance(data.get("maximum"), dict) else None
                if mx:
                    # The owner may lower the top, not raise it past the scale.
                    facade._volume["maximum"] = min(int(mx), facade.PROFILE.volume_maximum)
                df = data.get("default", {}).get("level") if isinstance(data.get("default"), dict) else None
                if df is not None:
                    facade.set_default_volume(df)
                return self._send(facade.volume_state(), 201)
            return self._send(facade.set_volume(level=(data.get("level") or {}).get("level")
                                         if isinstance(data.get("level"), dict) else data.get("level"),
                                         muted=(data.get("muted") or {}).get("muted")
                                         if isinstance(data.get("muted"), dict) else data.get("muted")), 200)

        # PUT state/standby is the app's power button; state/power {"value":
        # "on"} wakes the product (docs/app-protocol.md §5).
        if path == "/api/v1/state/standby":
            facade.log.info("     -> the app switches off (standby)")
            facade.go_standby(from_app=True)
            return self._send({}, 200)
        if path == "/api/v1/state/power":
            try:
                want = json.loads(body or b"{}").get("value", "on")
            except ValueError:
                return self._send({"error": "bad json"}, 400)
            if want == "on":
                facade.wake_last()
                facade.set_power("on")
            else:
                facade.go_standby(from_app=True)
            return self._send({}, 200)

        if path.startswith("/api/v1/content/") and path.endswith("/trigger"):
            uri = urllib.parse.unquote(
                path[len("/api/v1/content/"):-len("/trigger")])
            return self._trigger_content(uri)

        if path.startswith("/api/v1/content-trigger/"):
            trigger_id = urllib.parse.unquote(path[len("/api/v1/content-trigger/"):])
            if verb.strip() == "POST":
                # POST activates the trigger; PUT only renames it.
                return self._activate(trigger_id)
            facade.log.info("     -> content trigger modified: %s", trigger_id)
            return self._send({}, 200)

        if path.startswith("/api/v1/playback/sources/active/"):
            return self._activate(urllib.parse.unquote(
                path[len("/api/v1/playback/sources/active/"):]))

        if path.startswith("/api/v1/playback/command/"):
            return self._command(path[len("/api/v1/playback/command/"):])

        # Private control endpoints for the Master Link side, outside the Mozart
        # API; the app never calls them (docs/app-protocol.md §5).
        if path.startswith("/api/v1/_ml/key/"):
            key = path[len("/api/v1/_ml/key/"):].strip().lower()
            if facade._ml is None:
                return self._send({"error": "no machine attached"}, 409)
            if key == "linkroom":
                facade.log.info("     -> _ml/key: link-room request 0x45 (measurement)")
                facade._ml.player.request_distribution()
                return self._send({"sent": "linkroom"}, 200)
            if key == "oracle":
                try:
                    src = facade._ml.player.distributed_source(timeout=1.5)
                except Exception as e:      # noqa: BLE001
                    return self._send({"error": str(e)}, 500)
                facade.log.info("     -> _ml/key: oracle 0x08 -> %r", src)
                return self._send({"distributed": src}, 200)
            # A key with its telegram spelled out, for finding the form the
            # machine answers to: 0x60,src=0x7a,dest=0x0f,rel
            if "," in key and hasattr(facade._ml, "raw_key"):
                try:
                    sent = facade._ml.raw_key(key)
                except ValueError as e:
                    return self._send({"error": str(e)}, 400)
                facade.log.info("     -> _ml/key: %s (measurement, not the app)", sent)
                return self._send({"sent": sent}, 200)
            try:
                k = int(key, 0) if key[:1].isdigit() else key
            except ValueError:
                return self._send({"error": "key must be a name or a number"}, 400)
            facade.log.info("     -> _ml/key: %r (measurement, not the app)", k)
            facade.ml_send(k)
            return self._send({"sent": key}, 200)

        if path.startswith("/api/v1/_ml/telegram/") and hasattr(facade._ml, "raw_telegram"):
            try:
                sent = facade._ml.raw_telegram(path[len("/api/v1/_ml/telegram/"):].strip())
            except ValueError as e:
                return self._send({"error": str(e)}, 400)
            facade.log.info("     -> _ml/telegram: %s (measurement, not the app)", sent)
            return self._send({"sent": sent}, 200)

        if path.startswith("/api/v1/_ml/volume-form/") and hasattr(facade._ml, "set_volume_form"):
            try:
                form = facade._ml.set_volume_form(path[len("/api/v1/_ml/volume-form/"):])
            except ValueError as e:
                return self._send({"error": str(e)}, 400)
            facade.log.info("     -> _ml/volume-form: %s", form)
            return self._send({"form": form}, 200)

        if path == "/api/v1/_ml/state":
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                return self._send({"error": "bad json"}, 400)
            try:
                res = facade.apply_ml_state(data.get("cd"), data.get("track"), data.get("state"))
            except ValueError as e:
                return self._send({"error": str(e)}, 400)
            return self._send(res, 200)

        # BeoLink multiroom, the app-facing flow. The audio is the BeoLink plane,
        # plugged in as _beolink_out. Everything the app sends here is logged,
        # because nothing documents it (docs/app-protocol.md §9).
        if path == "/api/v1/product/info/friendlyname" and verb.strip() == "PUT":
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                return self._send({"error": "bad json"}, 400)
            name = data.get("friendlyName") if isinstance(data, dict) else None
            if not isinstance(name, str) or not facade.rename(name):
                return self._send({"error": "the name cannot be used"}, 400)
            return self._send({}, 204)

        if path == "/api/v1/setup/allowuserdataupload" and verb.strip() == "PUT":
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                return self._send({"error": "bad json"}, 400)
            allowed = data.get("allowed") if isinstance(data, dict) else None
            if not isinstance(allowed, bool):
                return self._send({"error": "allowed is true or false"}, 400)
            facade._user_data_upload["allowed"] = allowed
            return self._send(dict(facade._user_data_upload), 201)

        # A listening mode the app's setup creates: taken, though a product
        # with no speaker of its own has nothing to apply it to.
        if path == "/api/v1/sound/listening-modes" and verb.strip() == "POST":
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                return self._send({"error": "bad json"}, 400)
            mode = data.get("id", 1) if isinstance(data, dict) else 1
            return self._send({"href": f"./{mode}"}, 201)

        # Download and install are taken, as the app requires, with 201: any
        # other code reads to it as a failed update and stalls its setup.
        if path in ("/api/v1/softwareupdate/download", "/api/v1/softwareupdate/install"):
            return self._send({}, 201)

        if path.startswith("/api/v1/beolink/expand/"):
            jid = urllib.parse.unquote(path[len("/api/v1/beolink/expand/"):])
            facade.log.warning("     -> the app asks us to expand to %s  (body=%r)",
                        jid, (body or b"")[:200])
            if not facade.expand_to(jid):
                return self._send({"error": "Remote device not found"}, 404)
            return self._send({}, 202)

        if path.startswith("/api/v1/beolink/unexpand/"):
            facade.unexpand(urllib.parse.unquote(path[len("/api/v1/beolink/unexpand/"):]))
            return self._send({}, 202)

        if path.startswith("/api/v1/beolink/join/"):
            jid = urllib.parse.unquote(path[len("/api/v1/beolink/join/"):])
            facade.log.warning("     -> the app asks US to join %s  (body=%r)",
                        jid, (body or b"")[:200])
            # The app keeps the request id and waits for a join result that
            # carries it; without one its own timer reports a failure, even
            # while the audio is arriving.
            request_id = str(uuid.uuid4())
            if facade._beolink_in is not None:
                facade._beolink_in.join(jid, lambda joined: facade._join_result(jid, request_id, joined))
            return self._send({"jid": jid, "requestID": request_id,
                               "result": "/api/v1/beolink/join/result/" + request_id}, 202)

        if path == "/api/v1/beolink/leave":
            facade.log.warning("     -> the app asks us to leave the group")
            if facade._beolink_in is not None:
                facade._beolink_in.leave()
            facade._beolink_listeners.clear()
            if facade._beolink_out is not None:
                facade._beolink_out.clear()
            facade._notify_listeners_changed()
            return self._send({}, 202)
        if path.startswith("/api/v1/remote/"):
            item_id = path[len("/api/v1/remote/"):]
            try:
                label = json.loads(body or b"{}").get("label")
            except ValueError:
                label = None
            if label:
                facade._remote_labels[item_id] = label
                facade.log.info("     -> remote menu item %s renamed to %r (persisted)",
                         item_id, label)
            else:
                facade.log.info("     -> remote menu item %s updated", item_id)
            return self._send({}, 200)

        facade.log.warning("     UNHANDLED %s %s  -> returning {}", verb, path)
        self._send({})

    def _command(self, command):
        """POST api/v1/playback/command/{play|pause|stop|skip|prev}"""
        return self._send({}, facade.playback_command(command))

    def _trigger_content(self, uri):
        """POST api/v1/content/{uri}/trigger: how the app selects a disc.

        Not playback/sources/active/{id}; see docs/app-protocol.md §5.
        """
        return self._send({}, 200 if facade.trigger_content(uri) else 404)

    def _activate(self, source_id):
        """POST api/v1/playback/sources/active/{id}."""
        found = facade.activate_source(source_id)
        return self._send({}, 200 if found or not source_id.rsplit("/", 1)[-1].isdigit() else 404)

    def do_PUT(self):
        self._write_like("PUT ")

    def do_POST(self):
        self._write_like("POST")

    def do_PATCH(self):
        self._write_like("PATC")

    def do_DELETE(self):
        self._write_like("DEL ")

    def log_message(self, *a):   # silence BaseHTTPRequestHandler's own logging
        pass
