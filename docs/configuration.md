# Configuration

Every setting the product has, and what each one does. Nothing here is needed
to get started: the installer writes a working file, and
[getting-started.md](getting-started.md) never opens it.

One file, `/etc/beo/product.env`, read by systemd:

    BEO_SERIAL=99123456
    BEO_NAME=Beosound 9000
    BEO_PRODUCT=beolab-8
    BEO_MACHINE=bs9000
    BEO_BACKEND=masterlink
    BEO_ML_PORT=/dev/ttyUSB0
    BEO_ML_INTERFACE=mdt1
    BEO_BEOLINK=1
    BEO_LISTEN=off
    BEO_ENROL=
    BEO_PLAYBACK_DEVICE=hw:0,0
    BEO_CAPTURE_DEVICE=hw:0,0
    BEO_SPEAKER_DEVICE=
    BEO_LOG_LEVEL=INFO

Every setting is written out, with its default where nothing was chosen, so
the file shows what there is to change. Edit it and restart the service. **The
installer never rewrites it**, so nothing you change here is lost on an
upgrade. It checks that the file makes
sense, refuses to continue if the serial is missing rather than inventing a
new one, and changes a line only on a yes to the question about a speaker.

`BEO_SERIAL` is the one line to leave alone. The identity it forms is the app's
primary key for this product: change it and the app sees an entirely new
product, forgets the old one along with any group it was part of, and other
speakers keep a stale identity they can no longer reach. It is derived from the
machine itself at install, so reinstalling on the same hardware gives the same
product back.

`BEO_PRODUCT` is which Mozart product the app draws. The app can only render
the product types compiled into it, and only `beolab-8` has been verified
against it; the installer lists the others, which are there to be tried. The
log says what the app asks a given product for that it does not answer. The
type number is the first field of the jid, so changing the product changes the
jid: the app sees a new product, exactly as with the serial. The app keeps the
jid it read when the product was added, so an entry left from before asks
other products to join a jid nobody has any more. Change it, restart the
service, remove the old product in the app and set it up again.
[product-matrix.md](product-matrix.md) is the list of types still to be tried.

`BEO_MACHINE` is the classic product behind this one: `bs9000`, or `none`. It
decides both how the bus is spoken to and what the app draws. With a 9000 the
app sees a product with a Classics Adapter and six discs. With `none` it sees
a plain speaker that answers everything and has nothing to play. `bs3000`,
`bs3200`, `bs4` and `bc2` are there to be tried and have not been run against
a machine: each is taken to have one disc and a radio, and the app is shown
them as a menu of sources, CD and Radio. `beovision` is a television as the
video master, shown as a menu with TV in it. `beosystem` is a music system
on Datalink rather than the bus, described with `BEO_DATALINK` below. A
configuration written before this setting existed has no such line, and a bus
is then taken to have a BeoSound 9000 on it.

`BEO_BESIDE` is what else is on the bus, comma by comma. A bus has room for one
audio master, one video master and any number of link rooms. `beovision` adds
a television's sources to the product's: TV switched on, and DTV, DVD, V.MEM,
V.AUX and PC switched off until the owner says what is plugged in. A key for
one of them goes to the video master, and its sound, when it is the one on
the bus, is what the product streams; a listener hears it after the picture.
`linkroom` is a link room, such as a BeoLab 3500 or a BeoLink Active or
Passive (`beolab3500`, its earlier name, is still read): it plays what its
master sends it, and the product leaves it to that master. A BeoLink PC 2 in
its usual option 6 is a link room too, and also puts the computer's music on
the bus as N.MUSIC: with one there, the product is not the Source Center.
Whether it answers the search below as a link room is not known. Saying a
link room is there changes nothing else; the search below finds the link rooms there are either
way. Without a master on the bus it
has nothing to play from this product, which is not a master, and the log
says so. With no `BEO_MACHINE`, a television beside is the machine. Two
masters of a kind are refused.

With a bus attached, the page has *Link rooms on the bus*. *Search the bus*
asks every address from 0x01 to 0x7f who is there, a little apart, which
takes about 15 seconds; a product answers with its class, and a link room's
is 0x08. A link room found can be switched on to N.MUSIC: the key is sent to
its address from the gateway's address, 0xf0, the way a gateway switches a
room on, and the room asks its master for the source. With a 9000 as the
master, that comes back to the product as the machine asking for N.MUSIC.
The search answers on `GET /web/linkrooms` and is started with
`POST /web/linkrooms/search`; `POST /web/linkrooms/on` with an address and a
source (N.MUSIC, N.RADIO, CD or RADIO) switches a room on. A room found can
be given a name, such as Kitchen, which is kept by its address in
`link-rooms.json` beside the radio's stations (`POST /web/linkrooms/name`
with an address and a name; an empty name takes it away). None of it has
been tried on a link room.

When the machine asks for N.MUSIC or N.RADIO by itself, from its own remote or
for a link room, it is given what the product listens to. Listening to
nothing, the product asks the product and source it last listened to of that
kind, radio or music, to play to it again; they are kept in
`/etc/beo/last-listened`. With nothing to ask for, or listening switched off,
the machine's display says NO SELECTION. Whether a product starts a source it
was not playing when asked for it has not been tried.

When a master goes to a source the product does not show, the product stops,
as when the machine is switched off: one sound goes over the bus, so what it
played is gone, and a listener would be given the other under its name.

`BEO_SOURCES` says how the product's sources differ from what the machine
has by itself, comma by comma. A source is named by what the remote calls it:
`+A.AUX` switches one on, `-RADIO` switches one off, and `A.AUX=Record player`
gives it a name. Empty, the default, is the machine's own choice: a 9000 shows
CD and RADIO. The sources an audio master can have are CD, RADIO, A.AUX and
A.MEM, with N.RADIO and N.MUSIC from a Source Center on the bus, and a video
master's TV, DTV, DVD, V.MEM, V.AUX and PC. A 9000 has an aux socket, so
A.AUX is listed for it as a source that plays when something is plugged in;
a 9000 has been seen to answer A.MEM too, with the same socket. A source switched
on shows in the app's menu, in what other products are offered, under the
converter's own slot name (`AUX_A` for A.AUX), and in the BeoZone list. A name
is used in all three; without one, a source keeps the name it has always had.
Any source can be switched off, but not all of them. The app is shown the
discs to choose between only for a machine that has them, with CD on; for any
other, and for a 9000 with CD off, it is shown the sources as a menu. The two
are told apart by their item number, which is part of the product's jid, so
the app takes a change from one to the other for another product, and the
product has to be set up in the app again. The codes for A.AUX, A.MEM and the
television's sources are the ones the public gateway protocol lists; none has
been seen from a machine, and the log says so at start. A selection the machine does not answer logs the source
it is on instead. A line the product cannot read is ignored, and the machine's
own choice is used.

`BEO_SOURCE_CENTER=off` leaves N.MUSIC and N.RADIO to another product on the
bus, such as a BeoSound 5. The product then does not answer as the Source
Center: what it listens to no longer goes into the machine, and the machine
asking for N.MUSIC is answered by the other. N.RADIO and N.MUSIC can then be
switched on in `BEO_SOURCES` as sources of the machine's: their key goes to
the master, and their sound is taken off the bus, like A.AUX. While the
product is the Source Center, the default, they are not shown as the
machine's, and the log says so when they are switched on.

`BEO_SOURCE_INPUTS` is the input a source's sound is taken from where it is
not `BEO_CAPTURE_DEVICE`, source by source with a semicolon between them:
`CD=plughw:CARD=Digital,DEV=0` takes the CD off a card fed from the machine's
digital output, and the rest stays on the usual input. A digital output may
carry only the CD, and then the other sources are best taken off the bus. The
input changes when the source does, and the listeners stay. The page lists
the inputs the Pi has under *Sound*, for each source that is on.

An input can also be a tone: `tone:440` is a 440 Hz tone at the pace of a
sound card. It stands in for a source a test product without the machine
behind it has not got, and each source can have a pitch of its own, so a
change of source is heard at the listeners: `BEO_CAPTURE_DEVICE=tone:440`
with `BEO_SOURCE_INPUTS=RADIO=tone:660`.

The product can have two sources of its own, which every product can play:
Line-In, the sound of one of the Pi's inputs, and Internet radio. They are
switched on under *The product's own sources*, and kept in
`/etc/beo/own-sources.json` (`BEO_OWN_SOURCES_FILE`). Each can also go into
the machine, on a key of the bus: N.MUSIC or N.RADIO while the product is the
Source Center, or A.AUX or A.MEM through one of the Pi's outputs wired to the
machine's aux socket, named `BEO_AUX_DEVICE` and chosen on the page. A source
on a key is started by that key from the machine's remote as well, and stops
when the machine goes to another source or to standby. Without a key the
source only plays to the other products.

The radio's stations are kept in `/etc/beo/radio.json` (`BEO_RADIO_FILE`)
and are found on the page in the Radio Browser directory; the page shows each
station's flag from flagcdn.com. *Play* beside a station plays it in the
browser, to hear it before it is kept; while the product plays Internet radio
it changes the product to that station instead. The arrows beside a station
move it up and down the list, and so change its number. On a key, the
remote's digits choose a station by its number, 1 to 9 and 0 for the tenth,
and the arrows go to the next or the one before. The
title the station sends is shown as what plays.

The product's page has the machine under *Behind it*, what else is there under
*Also on the bus*, and the icon and the sources under *Details*: a row for each source, with a switch and a name. A
machine chosen there brings its own icon and sources, and *As the machine has
them* sets the rows back. Only what differs from the machine is written, so a
machine chosen later brings its own choice too. The page says whether the app
is shown discs or a menu, and when a change would move it from one to the
other.

Switched on from the app or with MUSIC on a Beoremote One, the machine starts
on the source it last played, kept in `/etc/beo/last-source`. A source
switched off since gives the discs where the app is shown them, and else the
first source there is.

`BEO_ML_ICON` is the classic product other products draw for this one, a
Beosound Moment among them. It is sent as `proxyMasterLinkType` in the
`_beoremote` record and in `/BeoDevice`, the field a BeoLink Converter NL/ML
sends for its own "Icon shown in Apps"; the product type, type and item number
stay as they are. Left empty
it follows `BEO_MACHINE`, `none` sends no icon, and `bs9000`, `bc2`, `bs5`,
`bs4` or `bs3000` names one. `BEOSOUND_9000` and `BEOCENTER_2` have been read
off a converter; the other three follow their pattern and have not. A
BeoSound 3200 is drawn as a 3000, which the converter has and the 3200 looks
like. The product's page sets it.

`BEO_DATALINK` says what is on the interface's Datalink socket: `off`, the
default, `beogram` for a record player on Datalink '80, or `system` for a
music system on Datalink '86. A MasterDataTool v1 reaches the socket through
three lines in the Pi's start-up file, which the installer offers to add:
`dtoverlay=gpio-ir,gpio_pin=9`, `dtoverlay=gpio-ir-tx,gpio_pin=10,invert=1`
and `gpio=12=op,dl`. The kernel then reads and drives the wire as an
infrared receiver and sender without a carrier. A v2's controller does it
itself, on the port the bus is on. Under *Datalink* the page sends a byte or
a frame and shows what went each way, for finding out what a product
answers.

A record player is played as Line-In. Its input is the socket: on a
MasterDataTool the socket's sound goes into the same converter as the bus's,
through a switch, and the input is written as the card with the switch after
a bar, `plughw:CARD=sndrpihifiberry,DEV=0|ADC Left Capture Source=VINL4[SE]|ADC
Right Capture Source=VINR4[SE]`. A switch is one of the card's mixer controls, or where the
driver has none a register of the converter's, `i2c:1:0x4a:0x06=0x48`; each
is set while the input is heard and put back after. The page lists the
switches each card has, and *Datalink socket* fills them in. Choosing Line-In
then starts the record, the arrows move between tracks, and pause, another
source or standby stop it. The record player started by hand starts Line-In,
and stopped leaves it paused. The bytes are those a Beogram has been seen to
take: `a9` plays, `95` and `f3` move a track, `cb` is standby. It says `fc`
when it starts and `f1` on its standby key, and the `c3`, `c5` and `ce` of
other record players are taken the same way.

A music system on Datalink is chosen as the machine, `BEO_MACHINE=beosystem`:
a BeoSystem or BeoCenter from before Master Link, with CD and RADIO, and the
tape deck as A.MEM. It is told the Beo4's keys, each as 17 bits to the music
system, and its sound is taken from the socket unless `BEO_SOURCE_INPUTS`
says otherwise. Standby goes to all. Its status says what it plays, and a
source chosen on the music system itself is followed. An own source goes into
it on A.AUX or A.MEM through the output named for the aux socket, which on a
MasterDataTool is the same card; it wakes muted to that, and is told to
sound. None of this has been run against a record player or a music system.

`BEO_BACKEND` is `masterlink` when the machine is on the bus, and `none` when
no bus is attached. `BEO_MACHINE=bs9000` with `BEO_BACKEND=none` shows the
9000's product in the app with nothing on the other side, which is how the app
side is tried without the machine.

`BEO_ML_PORT` is the serial port the Master Link interface is on, and
`BEO_ML_INTERFACE` which interface that is. `mdt1` is a MasterDataTool v1: it
is a USB serial port, `/dev/ttyUSB0` as a rule, and carries the bus's own
bytes. `mdt2` is a MasterDataTool v2: it sits on the Pi's own UART,
`/dev/serial0` once that is turned on, and has a controller of its own that
does the bus framing. A configuration from before the setting existed has no
such line and is taken to have a v1. The v2 has not been run against a
machine; [getting-started.md](getting-started.md) says what the Pi needs for
it.

`BEO_BEOLINK` turns on streaming this product's sound to other speakers, which
needs a capture device. Listening is built on it too, so it is also on for a
product that only listens; expanding from that one finds nothing to capture.

`BEO_RECOGNITION=on` names what the machine plays from its sound, whether it
plays to other products or only in its own room: while a disc plays, the
product asks the machine for its sound on Master Link and listens to it.
Ten-second snippets go to Shazam; a name is shown
once two of them agree. MusicBrainz then finds the release: the disc is the
one on which every track named so far sits at the place the machine
reported, which tells an album from a single or a compilation. The app gets
the title and artist at once, and the album and cover when the release is
known; the speakers get the same. MusicBrainz's answers and what each slot
held are kept in `/var/lib/beo/recognition.json` (`BEO_RECOGNITION_CACHE`),
so a disc played again is named the moment a track begins and confirmed by
a single snippet; after the product was switched off that is only taken as
expected, since discs may have been changed.

A cover is found in the Cover Art Archive, which passes each request on
twice and takes seconds to answer, over https only. Every receiver is given
the archive's address, and a station's logo where the station has it.

`BEO_COVERS` is experimental: it gives a receiver the product's own copy
instead, kept in `/var/lib/beo/covers` (`BEO_COVER_DIR`), the latest 200, and
served over plain http at `/web/cover/`. The receivers are `app`, `remote` (a
remote reading what plays, such as Beoremote Halo) and `listeners` (products
playing along), each `origin` or `copy`, for example
`BEO_COVERS=listeners:copy,remote:copy`. It is there to find out which of
them show a picture over http and how much sooner it comes: until the copy is
fetched a receiver given it is shown no cover, and one that cannot be fetched
is given at the archive's address. The app asks for pictures over https only,
so it shows no copy. The log says each time the copy is fetched, by whom and
how long after it was kept. The page sets it under Settings, at once; that
choice is kept in `/etc/beo/covers` (`BEO_COVERS_FILE`) and goes before
`BEO_COVERS`. With the page switched off (`--web off`) the archive's address
is always given. The installer puts Shazam's library in
`/opt/beo/recognition` whether the setting is on or not; nothing is sent
until it is.

The product's page switches recognition on and off under Settings, at once
and without a restart. That choice is kept in `/etc/beo/recognition`
(`BEO_RECOGNITION_FILE`) and goes before `BEO_RECOGNITION`, which then only
says what a new product starts with. The page can switch it on only where
the installer has put Shazam's library.

What the machine's display is sent is chosen under Settings too, at once:
where it plays then the artist and title, or where it plays alone (the disc
and track, or the station of another product's music); and whether text wider
than the display's twelve characters scrolls, slowly, normally or fast, or
stands cut to the display. The choice is kept in `/etc/beo/display`
(`BEO_DISPLAY_FILE`).

The rest are written as off, and `BEO_ENROL` empty. They need `BEO_BEOLINK`.

`BEO_LISTEN=on` lets other products play to this one. The product then also
listens on ports 5222 and 1234 and announces itself to the other products.
With a machine behind it the stream is played into the machine, which is
offered it as N.MUSIC. With `BEO_SPEAKER_DEVICE` it is played on that card.
With neither it is received and not played. A list of addresses instead of
`on` also holds a session open to each of them. A source that pauses goes on
sending its music and asks its listeners to fall silent, so while it says it
pauses, every output here plays silence instead.

`BEO_ENROL` lets the product add itself to the configuration the products
on the network share. A source plays only to products it finds there, so
without an entry nothing will offer this product as a listener. Left empty it
follows `BEO_LISTEN`, so a product that listens enrols; `0` keeps it out, for
a test instance that borrows another product's identity, and `1` enrols one
that does not listen. The entry
also lists the machine's sources, CD and Radio on a music system, which is
what the other products borrow: under *Link to other products* on a Beoplay
M3, or with Join on any of them while the machine plays, a product plays the
machine's source, switches it from CD to Radio and back, and pauses, plays
and skips it with its own keys. It changes a document every product holds,
and only so far: it adds this product's entry if there is none, sends the
entry again when it no longer says what the product writes, and never removes
anything.

Four settings are for trying what another product needs to show this one
well; the product's page has them under *For trying out*, and each takes
effect at the next start. Left out, each is what the product has always been.

`BEO_NL_IDENTITY` is what the other products are told the product is.
`product`, the default, is the product the app sees. `nlml-converter` is a
BeoLink Converter NL/ML: type 1790, item 1179011, product type
`BEOLINK_CONVERTER_NL_ML`, in the `_beoremote` record, `/BeoDevice` and every
BeoZone answer. A product that knows only the products of its own day may draw
a converter where it draws nothing for a newer type. The jid changes with it,
so the product joins the shared configuration as a new product, the entry
under the old jid stays, and the app, which still knows the product by the
old jid, cannot show it in a group. `nlml-converter-fields` gives the same
type, item and product type in the `_beoremote` record and `/BeoDevice` but
keeps the jid the app knows, so the app can still show it in a group; the jid
then no longer says what the fields say.

`BEO_REMOTE_KEYS=on` lists the CD and RADIO sources with the remote keys that
select them, CD and RADIO in both remote formats, as a converter lists them.

`BEO_ZONE_SOURCES` is how `/BeoZone/Zone/Sources` lists the machine, which is
what the app reads for a product it knows as a converter. `one`, the default,
is one source for the discs; `slots` is one for each source of the machine,
named by its slot (CD, RADIO and so on) as a converter names them. Choosing
one there selects it on the machine. The app shows no keypad for a converter
and so no way to choose a disc; another product may still send a digit, which
selects that disc.

`BEO_DISC_LABEL` is where a disc without a name is put in what other products
are told plays; a screen shows the artist, a dash and the album. `artist`, the
default, puts "CD 2" as the artist, `album` as the album, `both` puts "CD 2" as
the artist and "Track 2" as the album, and `none` leaves
both empty. `station` tells it the way a radio is told: the disc as the
station and the track, or the artist and title once recognised, as what plays
now. A recognised disc keeps its artist and album in every case but
`station`.

`BEO_PLAYBACK_DEVICE` is the sound card output that feeds the machine, and
`BEO_CAPTURE_DEVICE` the input its sound is captured from. `hw:0,0` is the
first card to come up. With more than one card that is not the same card on
every start, so name it: `hw:CARD=<name>,DEV=0`, with
the name `aplay -l` prints after the card's number. Turning on the Pi's own
jack makes a second card, so name the machine's before you do.

`BEO_SPEAKER_DEVICE` is a sound card that plays to a speaker directly, such as
`plughw:CARD=Headphones,DEV=0` for the Pi's own jack, or a Bluetooth speaker
paired with the Pi, as `bluealsa:DEV=<address>,PROFILE=a2dp`. Empty means none. What
other products play to this one comes out there. It needs `BEO_LISTEN`, and it does not need a
machine: with one, both play, each block at the same time on the network's
clock. The two cards do not have the same delay, so in one room the pair can
sound coloured; in two rooms it cannot be heard.

The product's volume and mute are set on that card's mixer, with the top of
the app's scale as the card's full level. The control is the card's playback
volume with the widest range; `BEO_SPEAKER_MIXER` names another. A machine is
not affected: it has a volume of its own.

A Bluetooth speaker is played through BlueALSA, which the installer sets up
when it pairs one. Its mixer control is the speaker's own volume where it has
one. It is heard later than a card, by a fifth of a second or more, and each
block is written that much ahead of its time so that it plays in step with
the other products: 250 ms unless `BEO_SPEAKER_LATENCY_MS` says otherwise,
and 60 ms for a card. When the speaker is behind or ahead of another room,
that is the number to change. A speaker that is turned off or out of reach is
tried again every few seconds while the stream lasts, and is given the
product's volume again when it is back.

The Pi's Bluetooth and its WiFi share one radio, and a speaker played over it
can stutter while the Pi is on 2.4 GHz WiFi. A cable, or 5 GHz, avoids it.

A Beoremote One BT paired with the Pi works the product as it works a
speaker of B&O's own. Pair one from the product's page (Settings, *Pair a
remote*) or from the app (the product's remote controls), and on the remote
choose LIST, SETTINGS, PAIRING, PAIR within the two minutes it is looked for. The
remote then lists the product under its name. Both the page and the app can
remove it again. Its buttons:

| Button | What it does |
|---|---|
| Volume, mute | the product's volume, as the app's slider; held, the volume goes on |
| Play | plays, or pauses what plays |
| Left/right, up/down | the next or previous track |
| The digits | a disc; after the centre button, a track on it, as on the machine's own remote |
| MUSIC | switches the product on with its own source |
| MUSIC held for a second | joins what another product plays |
| Power | standby |

A remote takes a product only when the product offers it a Bluetooth
service of its own, which tells the remote what the product is and which
sources it has; the service needs D-Bus for Python (`python3-dbus`,
`python3-gi`). The installer tells the system to leave a keyboard's power key
alone, since the remote's would otherwise switch the Pi off. `BEO_REMOTE=off`
makes the service leave remotes alone.

The product has a page of its own at `http://<product>.local/web/`, on the
port the app uses. It controls the product the way the app does, and plays
the product's sound in the browser: the machine's, or while the product
listens to another, the stream it receives, never both. On an iPhone it can
be added to the home screen. The sound arrives a few seconds after it plays.
The encoder and the capture run only while a browser listens, and opening the
page alone starts neither. With a machine behind the product, playing in a
browser asks the machine for its sound the way an expand does, which switches
the machine on and starts its discs.

While the product listens to another, the page is about that one: it shows
what plays there, its play, pause and skip keys go to it, and its volume
slider sets that product's volume, since that is the room that plays. The
discs are offered only while the product's own source is its discs. Above
them the machine's sources, CD and Radio on a music system, with the one
that plays marked; a tap on the other switches the machine, the way the
app's own pick does. The choice is hidden while the product listens to
another product.

The page has a block for each direction of the link: listening to another
product, and playing on other products. The open block is the direction the
product is in, and the other folds to one line of status; a tap on its
heading opens it. In the second block each product has a button that makes
it play this product's sound now, the way an expand from the app does, and
a tick, **Auto**, that makes it play along every time this product is
switched on, whether from the app, the remote or the machine itself. A
product that cannot be found when the switch-on happens is waited for a
short while, and then left out. Nothing is brought in while this product
listens to another. Standby lets every product go, as it always did. The
ticks are kept across a restart.

A browser's sound keeps playing on a locked phone. Play and pause on the lock
screen are the phone's own: they pause what the phone plays and nobody
else's, while skipping there goes to the product. A phone will not start a
stream again behind a locked screen, so after a pause there the sound returns
only once the phone is unlocked and play is pressed on the page. The page's
own keys steer the product, and its play starts a fresh stream, so nothing
buffered before a pause is heard after it.

The page is on unless `BEO_WEB=off`. The sound is sent as AAC at 256 kbit/s;
`BEO_WEB_FORMAT=mp3` sends MP3 instead, for a browser that will not play the
AAC, and `BEO_WEB_BITRATE` sets the rate as ffmpeg writes it, such as `320k`.
None of the three are in the file. The machine's sound needs `BEO_BEOLINK`,
since that builds the capture; without it a browser hears silence until
another product plays to this one. Anyone on the network can open the page,
as anyone can use the app.

Three settings are not in the file, because nobody should need them. Add a
line to use one. `BEO_PTP=0` stops the product following the other products'
clock and makes it use a stored offset alone, read from the file
`BEO_PTP_OFFSET` names (`/etc/beo/ptp_offset.ns`). `BEO_LOG` is where the
service keeps a copy of its log, beside the journal.

The service keeps three files of its own in `/etc/beo`: `version`, written
by the installer, `volume-default`, the default volume set in the app, and
`play-on`, the products ticked on the page to play along when the product is
switched on, one jid per line.
