"""The answers to the app's GET requests, by path."""
from __future__ import annotations


from . import facade
from .beozone import _editable


# Static GET responses. Field types follow the app's DTOs exactly; a wrong type
# is as fatal as a missing field (docs/app-protocol.md §4).
GET_ROUTES = {
    "/api/v1/product/info": facade.product_info,
    "/api/v1/remote": facade.remote_menu,
    "/api/v1/playback/sources": facade.playback_sources,
    "/api/v1/state": lambda: {"power": {"value": facade._power["value"]}, "volume": facade.volume_state()},
    "/api/v1/state/power": lambda: {"value": facade._power["value"]},
    "/api/v1/sound/volume": lambda: facade.volume_state(),
    "/api/v1/sound/volume/level": lambda: {"level": facade._volume["level"]},
    "/api/v1/sound/volume/mute": lambda: {"muted": facade._volume["muted"]},
    "/api/v1/sound/volume/settings": lambda: {"default": {"level": facade._volume["default"]},
                                             "maximum": {"level": facade._volume["maximum"]}},
    "/api/v1/content-triggers": lambda: {"items": []},
    "/api/v1/playback/queue/settings": lambda: {
        "consume": False, "gapless": True, "repeat": "none", "shuffle": False},
    # An empty leader is an empty group in the app (docs/app-protocol.md §9).
    "/api/v1/beolink/audioleader": lambda: facade.audio_leader(),

    "/api/v1/content/active": lambda: facade.active_content(),
    "/api/v1/beolink/enabled": lambda: {"value": True},
    "/api/v1/beolink/self": lambda: {"jid": facade.nl_jid(),
                                     "friendlyName": facade.FRIENDLY},
    # Objects with jid and audioTransport, not bare jid strings
    # (docs/app-protocol.md §9).
    "/api/v1/beolink/listeners": lambda: [
        {"jid": j,
         "audioTransport": facade.peer_by_jid(j).get("audioTransport", "wireless")}
        for j in facade._beolink_listeners],
    # Every peer, including those already listening, and only jid. Filtering or
    # adding fields broke it.
    "/api/v1/beolink/available-listeners": lambda: [
        {"jid": p["jid"]} for p in facade.peers()],
    "/api/v1/beolink/peers": lambda: [dict(p) for p in facade.peers()],
    "/api/v1/network": facade.network_status,
    # The product has no software of B&O's to fetch, and says so: the app's
    # setup asks it to download, then reads this until the state says whether
    # there is an update, and skips the step on noUpdatesAvailable. The state
    # is an object; a bare string reads to the app as a failed check.
    "/api/v1/softwareupdate": lambda: {
        "softwareVersion": facade.FIRMWARE, "availableUpdate": "",
        "state": {"value": "noUpdatesAvailable", "secondsRemaining": 0},
        "updateProgress": 0, "updateType": "none"},
    "/api/v1/setup/linein": lambda: {"enabled": True},
    "/api/v1/hdmi": lambda: {"items": []},
    "/api/v1/scenes": lambda: {},
    "/api/v1/alarms": lambda: {},
    "/api/v1/timers": lambda: {},
    "/api/v1/sound/features": lambda: {},

    # --- the endpoints the app asked for and previously got an empty {} ------
    "/api/v1/cast/tos-accepted": lambda: {"accepted": True},
    "/api/v1/cast/version": lambda: {"version": "1.56.500000"},
    "/api/v1/playback/state": facade.playback_state,
    "/api/v1/playback/queue": lambda: {"items": []},
    "/api/v1/playback/sources/active": facade.current_source,
    "/api/v1/proximity/settings": lambda: {"disabled": True},
    "/api/v1/setup/enableusagereport": lambda: {"enabled": False},
    "/api/v1/setup/presets": lambda: {},          # dict<string, MozartPreset>
    "/api/v1/softwareupdate/settings": lambda: {"automaticUpdate": False},
    "/api/v1/sound/settings/adjustments": lambda: {
        "advancedBeamforming": 0, "ambience": 0.0, "bass": 0, "directivity": "omni",
        "ecoMode": False, "fadein": False, "loudness": False, "treble": 0},
    "/api/v1/sound/settings/toneTouch": lambda: {"x": 0.0, "y": 0.0, "z": 0.0},

    # SpeakerLink: answer truthfully that we are a lone speaker. Saying
    # "standalone" is safer than 404 here — it stops the app offering to pair us.
    "/api/v1/speakerlink/role": lambda: {"role": "none", "desired": "none",
                                         "channel": "all", "primary": ""},
    "/api/v1/speakerlink/association": lambda: {
        "name": facade.FRIENDLY, "type": "standalone", "supported": ["standalone"],
        "secondaries": [],
        # Structurally present, semantically empty — `type: standalone` is what
        # says we are not paired; these exist only so nothing NPEs reading them.
        "primary": {"name": "", "channel": "left"},
        "secondary": {"name": "", "channel": "left", "ipAddress": "", "serialNumber": ""}},

    # The BeoZone surfaces a product serves and other products read
    # (docs/app-protocol.md §10). Sources is where a peer fetches our catalogue.
    # Each source as a pair of its id and itself, the way a product lists
    # them; the app passes over any entry that is not such a pair.
    "/BeoZone/Zone/Sources": lambda: {
        "sources": [[s["id"], s] for s in facade.beozone_sources()]},
    # The service index a peer starts at; a product's own list.
    "/": lambda: {"services": [
        {"name": "BeoNotify", "path": "BeoNotify/"},
        {"name": "BeoZone", "path": "BeoZone/"},
        {"name": "BeoDevice", "path": "BeoDevice/"},
        {"name": "BeoContent", "path": "BeoContent/"},
        {"name": "BeoHome", "path": "BeoHome/"},
        {"name": "BeoSecurity", "path": "BeoSecurity/"},
        {"name": "Ping", "path": "Ping"}]},
    "/BeoNotify": lambda: {"beoNotify": {"notifications": {
        "_links": {"self": {"href": "./Notifications"}}}}},
    "/BeoSecurity": lambda: {"Sessions": {
        "_links": {"self": {"href": "./Sessions"}}}},
    "/BeoHome": lambda: {"beoHome": {"profiles": [
        {"name": "triggerProfile", "version": 1,
         "_links": {"self": {"href": "./trigger/"}}}]}},
    "/BeoZone/System": lambda: {"features": ["PRODUCTS"]},
    # A product answers 200 with an empty body.
    "/Ping": lambda: {},

    # The shapes of a product's replies, with only the capabilities
    # a BeoSound 9000 has; peers read the features lists before trying anything.
    "/BeoZone/Zone": lambda: {"features": []},
    "/BeoZone/Zone/Sound": lambda: {"features": ["VOLUME", "VOLUME_LEVEL"]},
    "/BeoZone/Zone/Stream": lambda: {"features": ["PAUSE", "PLAY", "SKIP",
                                                  "STOP"]},
    "/BeoZone/Zone/List": lambda: {"features": ["STEP"]},
    "/BeoZone/Zone/Sound/Volume/Speaker/Level": lambda: _editable("level", int(facade._volume["level"])),
    "/BeoZone/Zone/Sound/Mode": lambda: {"mode": {"list": [
        {"id": 1, "friendlyName": "default", "digit": 1,
         "_links": {"/relation/modify": {"href": "./1"},
                    "self": {"href": "./1"}}}], "active": 1}},
    "/BeoZone/Zone/Sound/SpeakerGroup": lambda: {"speakerGroup": {"list": [
        {"id": 1, "friendlyName": "SpeakerGroup HH1", "digit": 1,
         "_capabilities": {"editable": ["friendlyName"]},
         "_links": {"/relation/modify": {"href": "./1"},
                    "self": {"href": "./1"}}}], "active": 1}},
    "/BeoContent": lambda: {"sources": []},
    "/BeoSecurity/Sessions": lambda: {"sessionList": {"session": []}},
    "/BeoDevice/powerManagement": lambda: {"profile": {
        "name": "powerManagementProfile", "version": 1,
        "_links": {"self": {"href": "./"}},
        "powerManagement": {
            "standby": {
                "powerState": ("standby" if facade._active["state"] != "started"
                               else "on"),
                "_capabilities": {"editable": ["powerState"],
                                  "value": {"powerState": ["on", "standby"]}},
                "_links": {"/relation/modify": {"href": "./standby"},
                           "self": {"href": "./standby"}}}}}},

    # A disc player has no queue, but the surface must exist and answer empty.
    "/BeoZone/Zone/PlayQueue": lambda: {
        "playQueue": {"playQueueItem": [],
                      "_capabilities": {"editable": []}}},

    "/BeoZone/System/Products": lambda: {"products": facade.system_products()},

    # Hardware a speaker lacks answers 404, as a real product does.
    "/api/v1/sound/listening-modes/active": lambda: facade.NOT_FOUND,
    # No type: the product cannot measure the room, and the app's setup skips
    # the step without counting it a failure.
    "/api/v1/sound/settings/roomCompensation": lambda: {},
    "/api/v1/setup/allowuserdataupload": lambda: dict(facade._user_data_upload),
    "/api/v1/stand/info": lambda: facade.NOT_FOUND,
    # No microphones: both off, so the About page says Off. A 404 reads as
    # unknown, which the page shows as On.
    "/api/v1/state/microphones": lambda: {"microphoneState": {"value": "off"},
                                          "microphoneSwitchState": {"value": "off"}},
    "/api/v1/stand/endstops": lambda: facade.NOT_FOUND,
    "/api/v1/stand/status": lambda: facade.NOT_FOUND,
}


# A product may answer routes no other product has. The Classics Adapter check
# lives here rather than in the facade, because a speaker has no adapter.
GET_ROUTES.update(facade.PROFILE.extra_routes(facade.MAC))
