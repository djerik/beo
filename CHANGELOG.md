# Changelog

What changed between releases, for the people who run it. The packages and
the application share one version.

## Unreleased

## 0.6.2 — 2027-01-01

### Added

- **The log says when the machine waits for a television.** A machine set
  up for a television (option 0) asks the video master before it plays.
  When nothing answers, the log says so, and that a machine with no
  television on Master Link should be set to option 1.

- **Text on the machine's display without being the Source Center.** A
  recognised disc's artist and title go to the machine's display also with
  *Be the Source Center* switched off: the machine shows text sent for the
  source it plays. While another product speaks as Source Center, the
  product sends none, and the log says so. Not tried on the machine without
  the role yet.

### Fixed

- **A digit on another source than the discs chose a disc.** A digit from a
  product playing along, or from a remote, picks a station on internet radio
  and a preset on the machine's radio. It is a disc only while the discs
  play.
- **The Source Center answered an address that does not exist.** It listens
  to its own address only.

## 0.6.1 — 2026-12-29

### Added

- **A tone as an input.** `tone:<Hz>` can be the input of a source, so a test
  product without the machine plays a tone of its own pitch for each source
  it has not got, through the same sound path as the real inputs.
- **An input without a signal says so.** When a capture keeps failing for
  5 seconds, as a digital input does with nothing coming in, the log and the
  support file say that no sound comes in on that input, and again when it
  comes back.
- **Who is given the product's copy of a cover, experimental.** `BEO_COVERS`
  and a setting on the page choose, for the app, remotes and the products
  playing along, whether a cover or logo is given at the address it was found
  at or as the product's copy over http, and the log says when and by whom
  the copy is fetched. It is there to find out which of them show the copy
  and how much sooner.
- **The lock on the bus is named in the log.** Telegrams that pass the key a
  product must hold to change source or track say which step they are
  (asking for the key, handing it over, acknowledging it, refusing it, the
  key lost), so a key press the machine is slow to carry out can be seen
  waiting for the key.
- **The product holds the key on the bus when it changes source.** It asks
  everyone for it, keeps it afterwards, and hands it to whoever asks next
  unless it is changing source at that moment. When nobody answers, the key
  is declared lost and, after five tries, made the product's own.

### Changed

- **Internet radio plays as a network radio in the app.** The player heads it
  with the radio's icon and shows it as live, where it said Line-In and showed
  a track's progress.
- **A station shows like a B&O radio station.** What the station says plays
  now is the title, the station's name stands under it, and its logo shows.
  The name was missing and the logo did not show in the app. Not tried in the
  app yet.

### Removed

- **`--beolink-tone`.** It sent one tone to every listener whatever played;
  a `tone:` input does that per source.

### Fixed

- **Internet radio stopped when the machine switched itself off.** A source
  of the product's own that does not go into the machine leaves the machine
  unused, and the machine's standby switched the product off with it. Like
  a room's standby on Master Link, the machine's standby now leaves such a
  source playing; everything switched off on the bus ends it.
  Sources played into the machine still go off with it.
- **The machine switched itself on every hour.** The clock the machine
  broadcasts each hour was taken as the machine starting the source it last
  played, and a product playing along was brought in.
- **The update failed with "Permission denied" on `.git`.** A git run with
  sudo in the clone left files only root could write. The update gives them
  back to the clone's owner before it fetches.
- **The CD did not start after the radio.** The product changed the
  machine's source with the source's key, which only selects it: the machine
  showed the disc and left it standing still, with nothing on the digital
  output, until it was put in standby. Toward the machine the product is now
  a link room, and does only what a link room does:
  - **It connects to a source.** That is how it switches the machine on,
    and over to another source. It takes the key on the bus, asks whether
    the machine is there, asks to be connected and waits for the machine to
    say it is. When the machine says it left the old source, the product
    answers with a standby of that link. A connection the machine does not
    answer is asked for once more and then reported as failed.
  - **It sends keys for the source it is connected to,** with the key on the
    bus, and as a remote's keys when it is not connected.
  - **It releases its link to switch off.** The machine then switches off
    when nobody else listens.

  Which source it is connected to is the machine's word, which also follows
  another room moving the machine to another source. Gone with it:
  - the source key when the product is switched on or the discs are chosen
  - the request for the machine's sound sent after it, and every few
    seconds after that while anyone listened
  - PLAY for a disc that stood still
  - the route through standby to choose a disc; a disc that does not come
    is now a failure

  Not tried on the machine yet.
- **Everything switched off from the television left the product on.** The
  television's all-off on the bus was not taken as one, so the product stayed
  on and asked the machine for its sound again, which switched the machine
  back on. Not tried on the machine yet.
- **The About page in the app was empty.** The network answer lacked what
  the page reads, which threw inside the app and left every row out. It now
  says which interface is in use and its address, so the page shows the IP
  address.
- **The About page shows only what the product has.** No touch or
  front-end processor rows, the hardware address of the interface in use
  only, and the microphones as Off.
- **A disc's cover did not show in the app.** The app asks for a cover over
  https, and was given the product's copy, which is served over http only. It
  is given the archive's address again.
- **A disc's cover did not show on the products playing along.** They were
  given the product's copy over http and showed none. Every receiver is now
  given the archive's address, unless `BEO_COVERS` says otherwise.
- **Internet radio gave way to the CD after a few seconds.** A source of the
  product's own that does not go into the machine left the machine's disc
  playing, and the machine's next word about it took the product back to the
  CD. Such a source now switches the machine off, whatever it played, its
  disc or its radio, and only the machine starting its discs again, or going
  to another disc, takes the product back. It was asked of what the app was
  shown, which the app's own choice had already changed, so the disc was
  mostly left playing.

## 0.6.0 — 2026-12-24

### Added

- **Another Source Center on the bus.** Under *Details*, *Be the Source
  Center* can be switched off when another product, such as a BeoSound 5,
  puts N.MUSIC and N.RADIO on the bus. They can then be switched on as
  sources of the machine's, selected at the master and taken off the bus.
  Not tried with a BeoSound 5.
- **Each source's sound from its own input.** Under *Sound*, each source that
  is on can take its sound from another input than the usual one: the CD off
  a card fed from the machine's digital output, say, and A.AUX off the bus.
  The listeners stay when the input changes. Not tried on a Pi.
- **A disc without a name as artist and album.** "CD 2" as the artist and
  "Track 2" as the album, which a screen shows as "CD 2 - Track 2".
- **The product's own sources: Line-In and Internet radio.** Under *The
  product's own sources*, one of the Pi's inputs and internet radio can be
  switched on as sources of the product's own, which every product can play.
  Each can also go into the machine on N.MUSIC, N.RADIO, A.AUX or A.MEM, and
  is then started from the machine's remote too, with the digits choosing a
  station. Stations are found on the page in the Radio Browser directory, and
  the station's title is shown as what plays. *Play* beside a station plays it
  in the browser, or changes the product to it while Internet radio plays,
  and the arrows move a station up and down the list. Tried without a
  machine only.
- **Datalink.** Under *Datalink* the product's page says what is on the
  socket of a MasterDataTool, v1 or v2: a record player, played as Line-In,
  which choosing Line-In starts and the remote's arrows step through; or a
  music system from before Master Link, chosen as the machine, which is told
  the Beo4's keys and whose sound is taken from the socket. The page can send
  a byte or a frame and shows what went each way. Not tried on any of them.
- **An input behind a switch.** An input can name the switches in front of
  the card's converter, such as the MasterDataTool's choice between the bus
  and the Datalink socket; they are set while it is heard and put back after.

### Changed

- **The support file covers a day.** It holds the last 24 hours of the log
  without the requests made every few seconds, which are now logged only at
  DEBUG. It also says whether ffmpeg, arecord and aplay work: each is tried
  at the start, and one that is missing or broken is logged as an error.

- **A link room, not only a BeoLab 3500.** *Also on the bus* says a link room,
  which a BeoLink Active or Passive is as well; `beolab3500` is still read.
  A link room found on the bus can be given a name.

- **Covers come from the product.** A recognised disc's cover is fetched once
  and kept on the product, and the app and the other products get it from
  there over plain http, instead of each fetching it from the archive, which
  takes seconds and only answers over https. Whether a product that showed no
  cover before shows this one has not been tried.
- **Changing the product type says what to do in the app.** The app keeps the
  identity it read when the product was added, so after a change the old
  product is removed in the app and this one added again; until then other
  products cannot join it.
- **Without a machine, skip changes the track.** A product with no machine
  behind it steps the track itself, so it can be tried on its own.

### Fixed

- **A listener shows what it listens to.** A product listening to another
  names it as its leader, shows a BeoLink source named after it, and shows
  what it plays and whether it plays. The app treats a product as part of a
  group only from that.
- **A product asking for our sources gets all of them while one plays.**
  It was told only the source that played, and none of the product's roles,
  where a product of B&O's own lists every source either way.
- **A listener joining a disc that plays no longer restarts it.** The disc
  was chosen again, which could start it over, and the machine was switched
  off when the listener left.
- **Back on the discs, the disc plays.** Coming back to CD from another
  source, the machine named the disc and left it standing. PLAY is now
  pressed when it does not start by itself.
- **A switched-off machine stays off.** A status it repeats after standby was
  taken as playing, which switched the product, and the products playing
  along, on again.
- **A product playing along that turns away switches the machine off.** When
  the last product chosen to play along leaves by itself, the machine goes
  to standby. One taken away from the app leaves it on.
- **A listener that comes back on its old connection is answered.** A
  product that left and asked again for a source on the connection it kept
  got no answer and never played.
- **The product's own sources leave the machine alone.** Choosing Internet
  radio or Line-In asked the machine for sound, which woke it on its discs,
  and the discs then took over.
- **Renamed sources are offered to the other products.** Sources under the
  owner's names, Internet radio among them, were left out of what the other
  products are told. An own source beside a source of the machine's of the
  same kind gets an item of its own: the two under one name made the
  network refuse the product's whole description.
- **The description is not sent again and again.** It is sent again only
  when something in it has changed, and one that is refused only at the
  next start.
- **Changing station keeps the sound.** The stream fell behind while the new
  station was opening and never caught up, so the listeners dropped all of
  it. The same could happen when an input was started again.
- **A track ends on the listeners when the source changes.** A product
  shown a disc's track was told it ended when the source became one
  without tracks.

## 0.5.0 — 2026-12-21

### Added

- **What the other products are told can be tried from the page.** Under
  Settings, *For trying out* makes the product a BeoLink Converter NL/ML to
  the other products, with its own number or only in the fields that
  describe it, lists its sources with their remote keys or one for each
  source of the machine, and puts a disc without a name as the artist, the
  album, nowhere, or as a radio station, for finding out what another
  product needs to draw and show it. Each is what it was unless chosen.
- **The machine behind the product and its sources are set on the page.**
  Under Settings, *Behind it* chooses the machine, and the machine chooses the
  icon and the sources. Under *Details* each source has a switch and a name:
  CD, RADIO, A.AUX and A.MEM, as an audio master on Master Link can have them.
  A 9000 offers A.AUX, for its aux socket, switched off. A source switched on
  reaches the app, other products and the BeoZone list under its name. A.AUX
  and A.MEM have not been tried on a machine.
- **Discs only where there are discs to choose.** The app is shown six discs
  only for a 9000 with CD on. A machine with one disc, or a 9000 with CD
  switched off, is shown its sources as a menu. Moving between the two makes
  the app see another product, and the page says so before it is saved.
- **A television and a link room on the same bus.** Under *Also on the bus*
  a BeoVision as the video master adds its sources to the product's: TV
  switched on, DTV, DVD, V.MEM, V.AUX and PC offered switched off. Their keys
  go to the television, and its sound is streamed when it is on the bus. A
  BeoLab 3500 can be named as a link room. Neither has been tried on the
  real product, and the codes are the gateway protocol's.
- **N.MUSIC and N.RADIO answer when the machine asks for them.** Picked on
  the machine's own remote, or by a link room through it, they used to be
  silent unless a stream had been started from the app. The machine now gets
  what the product listens to, or else the music or radio it last listened
  to, asked for again from the product that played it. With nothing to
  play, its display says NO SELECTION. Not tried on a machine.
- **Link rooms are found on the bus and switched on from the page.** Under
  *Link rooms on the bus*, a search asks every address who is there, and a
  link room found, a BeoLab 3500 among them, can be switched on to
  N.MUSIC, the way a gateway does it. Not tried on a link room.
- **The product stops when the bus goes to a source it does not show.**
  Another master taking the bus, or a source switched off here picked on the
  machine, no longer leaves the app and the listeners on the source before.
- **Switched on with the source last played.** The app's power button and
  MUSIC on a Beoremote One start the machine on the source it last played,
  not always on CD.
- **A digit from another product chooses the disc.** A product that sends a
  digit the way it sends one to a converter now gets that disc.

### Changed

- **The icon goes where a converter puts it.** The classic product other
  products draw is now also named in the product's `_beoremote` record, where
  a BeoLink Converter NL/ML names it, not only in `/BeoDevice`.
- **Music recognition is installed on every product.** The installer puts
  Shazam's library in place whether recognition is on or not, so the
  product's page can switch it on without installing again; nothing is sent
  to Shazam until it is switched on.

### Fixed

- **A product without discs no longer says CD 1.** Switched off, it showed
  disc 1 as the last thing played; it now says nothing is playing.
- **The BeoZone list holds the discs only where they are shown.** A product
  shown its sources as a menu listed CD first even with CD switched off, and
  twice with it on.
- **A disc without a name no longer begins with a dash on a screen.** A
  screen that shows the artist, a dash and the album showed the dash and
  then the disc; the disc now stands where the artist would, also in what a
  remote following the product is told.
- **Setting the product up in the app runs to the end.** The app's setup
  asks the product to look for new software and took the product's answer
  as a failed check; it is now told there is nothing to update, the way it
  expects. A name chosen in the app is kept and shown at once, and the
  product answers the setup's questions about measuring the room, sending
  usage data and listening modes.
- **Choosing the product's source from the app works when the app knows it
  as a converter.** The app then chooses the source, brings speakers in and
  lets them go, and puts the product in standby over the product's BeoZone
  surface, which did not answer that yet.
- **A speaker listening to another product asks for what it missed.** A
  datagram lost on the way is asked for again at once, and played in its
  place when it comes, instead of leaving a gap in the sound.
- **A speaker the product cannot stream to is told so.** When the stream to
  a speaker cannot be started, the speaker is refused and let go, instead of
  being told yes and left in silence; the other speakers play on.
- **Every telegram in a burst from the machine is read.** Two telegrams with
  stray bytes between them both come through, at once, instead of only the
  last one, or none until the buffer filled.
- **A disc put back in an empty tray is seen.** A tray the machine reported
  empty is no longer taken as empty once that disc plays.
- **Other products see the product's real volume.** A source that shows the
  volume of each speaker in its group was told a fixed level; it is now told
  the level, mute and top the product has, also when it reads the
  product's BeoZone surface, where it can now also set the volume and start,
  pause or skip the music.
- **The app catches up with the machine.** A command the app showed at once
  but the machine never carried out no longer leaves the app showing it until
  the machine next changes: the machine's next report puts the app right.
- **The app finds the product again after a network drop.** When the
  product comes back on the network, or gets another address, it announces
  itself anew, so the app reconnects instead of holding on to the old one.

## 0.4.3 — 2026-12-16

### Added

- **Other products draw the machine.** The product tells other products
  which classic product is behind it, as a BeoLink Converter NL/ML does, so
  a Beosound Moment shows a BeoSound 9000 instead of a Beoplay M3. It follows
  the machine by itself; the product's page can pick another icon or none.

## 0.4.2 — 2026-12-16

### Added

- **A Beoremote One takes the product.** The product offers the remote the
  Bluetooth service it looks for on a product of B&O's own, so the remote
  lists it by name and sends it its keys. Pair and remove remotes from the
  product's page or from the app. Picking CD or radio in the remote's list
  switches the product to it.

### Changed

- The installer no longer pairs a remote; the page and the app do. It sets
  the connection timing the remote expects from a product.
- A pairing keeps trying until the remote answers, and leaves a remote that
  is paired already alone.

### Fixed

- **Speakers joined to the CD show the track.** A joined speaker was told
  of the disc as a radio station, so a remote showed no track number or
  title; it is now told of a track with its title, artist, album and cover.
- **Choosing the CD on a joined speaker wakes the machine.** A speaker that
  asks again on the connection it has open, as one does when the system was
  off, now brings the machine on as a first ask does.
- **The product no longer runs out of threads.** Each look for the shared
  setup's leader left a thread behind; after a day or two the product could
  no longer join other rooms.
- **P+ and P- go the right way.** They were swapped; P+ and the up arrow now
  go to the next track or station, P- and the down arrow to the previous.

## 0.4.1 — 2026-12-13

### Fixed

- **A speaker that chooses the CD a second time gets sound.** A speaker
  that left keeps its connection open and can ask again on it; it was given
  the stream of the time before, which no longer carried anything.
- **The sound card is opened again when it gives up.** A card that takes
  its clock from its input can stop recording when the machine is not yet
  playing; the recording now starts again, and the log says why it stopped.
- **Deploying no longer removes the Pi's git clone.** The deploy script
  cleared away everything it did not bring, the clone's history included,
  and the Update tab had nothing to update from afterwards.

## 0.4.0 — 2026-12-13

### Added

- **A Beoremote One works the product.** Paired with the Pi over Bluetooth,
  which the installer does, its buttons do what they do on a speaker of
  B&O's own: volume and mute, play and pause, the next and previous track,
  the digits for a disc and a track, MUSIC to switch on, MUSIC held to join
  what plays elsewhere, and standby. Its display lists nothing of ours yet.
  A remote pairs with the Pi; its keys have not yet been seen to arrive.
- **A Bluetooth speaker as the product's own output.** `BEO_SPEAKER_DEVICE`
  takes a speaker paired through BlueALSA, and the installer offers to pair
  one. It plays in step with the other rooms by writing ahead of time,
  `BEO_SPEAKER_LATENCY_MS` sets by how much, and a speaker that is switched
  off is found again when it comes back. Not yet tried on a speaker.

### Fixed

- **The machine stays on what it was joined to.** A machine woken to play
  another product's source told of its own disc as it came on, and the
  product took the disc to be playing and asked for its sound, which moved
  the machine off the stream. Nothing of the machine's own is asked for now
  while the product listens to another.
- **Leaving a group switches the machine off.** The standby key the machine
  was sent only made it let go of one network source, and it stayed on,
  silent. It is now switched off as for its own sources, and a disc that
  played before the join does not start again.
- **Remotes and other products see the product play.** A remote's join
  screen, another product's Link screen and a home controller learn what a
  product plays from its notification stream, and ours said which source it
  had only once, when they connected, in a form they could not match to the
  source, and then nothing but a progress count in the app's words. The
  stream now says what a product's own says: the source and who listens to
  it, what plays, whether it plays, and the volume, each as it changes.
- **A Mozart product brought in to play along now plays.** The app never
  expands to a Mozart product: it asks the product to join, and the product
  calls the source itself. We called it the way one product calls another,
  and it could answer that it had joined and play nothing. A product that
  announces itself as a Mozart product is now asked to join, through its own
  API, when it is brought in by *Play on*, at switch-on or from the app; one
  that has no such join is called as before.

### Changed

- **A product that listens adds itself to the network.** Sources play only
  to products in the configuration all the products share, so `BEO_ENROL`
  now follows `BEO_LISTEN` when it is left empty, as new installs write it.
  `BEO_ENROL=0` keeps a listening product out, as on a test instance. An
  existing `/etc/beo/product.env` is not rewritten, so a `BEO_ENROL=0` there
  stays as it is.

## 0.3.0 — 2026-12-12

### Added

- **What the machine plays can be named from its sound.** With
  `BEO_RECOGNITION=on`, short snippets of the machine's sound go to Shazam,
  and the tracks of a disc are placed on a release through MusicBrainz.
  Title and artist show in the app, on the speakers that play along and on
  the machine's own display; the album and its cover show once the tracks
  heard narrow the disc to one album. What is learnt is kept, so a disc
  played again is named as soon as a track begins. The installer puts
  Shazam's library in an environment of its own, `/opt/beo/recognition`.
- **The product's page has tabs:** Player, Products, Settings, Update and
  Support, along its foot.
  - *Settings* changes the product's name and type, whether it offers its
    music to other products, plays theirs and adds itself to the network,
    its own speaker output and the log level. The service restarts when the
    music stops, or at once if asked.
  - Recognition is switched on and off there, at once.
  - What the machine's display is sent is chosen there, at once: where it
    plays and then the artist and title, or where it plays alone; and
    whether text wider than the display scrolls, slowly, normally or fast,
    or stands still.
  - *Update* lists the releases and installs one, on a product installed
    from a clone of the repository.
  - *Support* shows the product's state and log, and gives a support file
    to download, with the settings but without keys or passwords.
- **Each speaker that plays along has its own volume** on the page.

### Fixed

- **A product deleted from the network's shared configuration comes back.**
  A product away from the network when the configuration is rebuilt is
  marked deleted there, and an entry written again in the ordinary way is
  accepted but ignored. The product now writes its entry with revisions
  above the deletion's, which restores it.
- **BeoTool no longer reports inconsistencies for the product.** Every
  product answers with the whole network's list of products and their
  sources, and this one answered with itself alone. It now keeps a copy of
  the shared configuration and answers from that.
- **Timing is taken from the network's grandmaster alone.** With several
  products sending PTP announcements, the clock followed whichever spoke
  last. The grandmaster is now chosen the way PTP chooses it, and timing is
  taken only from the one chosen.
- **The deploy script no longer copies a worktree's `.git` file** to the Pi.

### Changed

- **A disc is its number and a track its place on it**, until recognition
  names them. The demo titles and covers are gone, and with them
  `--faithful` and `BEO_FAITHFUL`, which only switched them off; a
  `BEO_FAITHFUL` line left in the configuration is ignored.

## 0.2.0 — 2026-12-03

### Fixed

- **The app no longer closes when the disc player is opened.** The answer
  to what is playing now has the playing item under `content`, beside its
  `id`, as the app's own description of it has. It was the flat item from
  the browse list, which older versions of the app accepted because they
  read only the `id`; newer versions read the item itself, found nothing,
  and closed.
- **Other products can now find this one's address.** The product's
  announcement to other products carries its jid as the service's name,
  and the products ask for that name as one label, dots and all. zeroconf
  split it at every dot, so they listed the product by name but could not
  resolve it, showed no IP address under *Discover devices*, answered
  "Unknown peer" and never dialled it. The announcement now goes through
  the Pi's Avahi daemon, which keeps the name whole; zeroconf remains the
  fallback where no daemon runs. The installer adds `python3-dbus`.
- **The product's source can be borrowed.** In the entry the product writes
  into the network's shared configuration, the jid inside its source's id
  was written with literal dots, where every product writes it with the dots
  written out, as the entry's own name is. A product set up with this one
  as its primary found no source to borrow. The entry now has the written-out
  form, and a product that finds its own entry saying something else than
  it writes now sends it again at start. The source is offered under its
  own names, CD and RADIO on a music system, with the product's name
  beside them, as the borrower lists the two.
- **A product that has borrowed the source can play it.** Such a product
  opens a session to this one and asks for the source with a Connect of its
  own, with no request from our side first. That question was declined as
  not implemented. The source side now takes the caller on as a listener,
  starts the stream to it and brings the machine to the source, unless it
  plays it already. When the last such listener goes, a machine switched
  on for it is switched off again. A listener that then asks for another of the
  product's sources gets it: the machine switches, and the one stream
  follows, where before a second stream started beside the first.
- **The keys on a product that plays this one's sound work.** Play,
  pause, next and previous pressed there arrive as the machine's own key
  codes through the product-to-product tunnel, where they went
  unanswered. They now go the way the app's commands go, and every
  product that plays the sound is told whether it plays or pauses, so a
  pause stays a pause with them instead of resuming after a second.
- **A source switch no longer switches the machine off.** Between two
  sources the machine reports standby for a moment, and that was taken
  for it switching off: every listener was dropped. While a selection of
  ours is under way it is the switch.
- **A speaker can join the machine's own playing.** Asked what there is
  to join while the machine played and nobody listened, the product
  answered with nothing; now it answers with the source the machine is
  on, and the speaker's own Connect is served.
- **The app no longer keeps a speaker that left.** A product that stops
  playing this one's sound by itself now leaves the app's list, and one
  that starts by itself is drawn in it.
- **Deeper queues on the way out, and dropped blocks counted.** A block
  dropped between the sound card and a stream is a hole the listener
  fills with a resync, which is a glitch. The queues are deep enough to
  ride out a reader held up for over a second, and a run says at its end
  how many blocks it dropped for whom.
- **Expand is quick again.** A product that already knows this one's
  capabilities says nothing after its stream header when this one dials
  it, and the expand then waited six seconds for a first stanza before
  going on. The peer's jid is now read from its header, so the request
  follows as soon as the peer has spoken.
- **A television can be expanded to.** It wakes its panel before it
  answers, which takes ten seconds and more, and the expand gave up at
  ten. It now waits twenty, as long as the app allows.
- **A lost datagram is sent again.** A product that misses a datagram
  of the stream asks the source for it again, on the stream port plus
  one, and asks until it comes. Nobody listened there, so the product's
  player ran a datagram short of the timestamps and started itself over
  every few seconds: a small gap in the sound each time. The last six
  seconds of every stream are kept, and a request is answered with the
  datagram as it went out.
- **The digit keys on a product that plays this one's sound are the
  machine's own**: a digit alone chooses the disc, and GO, or the centre
  button on a Beoremote One, followed by one or two digits a track on it,
  as on the machine's own remote.
- **`beo-listening`**, installed on the Pi: a speaker's own log as one
  command, the counts of its last minutes of listening, or with
  `--find` the lines that say what it did with a join or a link, or with
  `--sources` its source list, which the older products answer too;
  `--device`, `--active` and `--join` ask the same API what the product
  is, what it plays, and make it join what plays elsewhere; `--peers` is
  its own view of the network and whom it can reach.

### Added

- **The source, on the product's page.** The page shows which of the
  machine's sources plays, CD or Radio on a music system, and a tap on the
  other switches the machine to it, the way the app's own pick does. The
  choice is hidden while the product listens to another product.
- **Speakers that play along by themselves.** On the product's page, under
  *Play on other products*, each product has a button that makes it play
  this product's sound now, and a tick, **Auto**, that makes it play along
  every time this product is switched on, from the app, the remote or the
  machine itself. The ticks are kept in `/etc/beo/play-on`. The page's two
  link blocks, listening to another product and playing on other products,
  fold so that the open one is the direction the product is in.
- **The MasterDataTool v2** as a Master Link interface, beside the v1. It
  sits on the Pi's own UART and has a controller that does the bus framing,
  so the product talks to it in frames of its own rather than in the bus's
  bytes. `BEO_ML_INTERFACE=mdt2` in the configuration selects it, and the
  installer asks when it finds the UART turned on and no USB interface. It
  has not been run against a machine. See
  [getting started](docs/getting-started.md#setup-a-a-classic-music-system).

## 0.1.0 — 2026-10-15

The first release. A Raspberry Pi with a Master Link interface puts a classic
Bang & Olufsen music system in the Bang & Olufsen app and plays it on network
speakers.

### What it does

- **The music system in the app.** Its discs, play, pause, skip and volume
  from the phone, and what the machine is actually playing. Verified with a
  BeoSound 9000; the BeoSound 3000, 3200 and 4 and the BeoCenter 2 can be
  chosen in the installer and have not been run against the machine.
- **Its sound in other rooms.** Expanded to network speakers from the app,
  in time with them.
- **The house's music on the classic system.** What another product plays
  comes out of the music system. Experimental, and off until turned on.
- **A network speaker of the Pi's own.** With a speaker on the Pi's audio
  output, other products can play to the Pi, with or without a music system.
  Experimental, and off until turned on.
- **In a browser.** A page of the product's own at
  `http://<product>.local/web/`, on the port the app uses: play, pause, skip,
  volume, the discs, and listening to another product. It plays the product's
  sound in the browser, the machine's or the stream the product receives from
  another, and keeps playing on a locked phone. On an iPhone it can be added
  to the home screen. While the product listens to another, the page shows
  and steers that one, its volume included. A pause on a locked phone cannot
  be resumed there; see [configuration](docs/configuration.md).

It is installed with one script, updated with another, and set in one file,
`/etc/beo/product.env`. The libraries it is built from, `beo-product`,
`beo-masterlink`, `beo-networklink` and `beo-mozart`, are versioned with it.

### Fixed before the release

- A source that pauses goes on sending its music and only asks its listeners
  to fall silent. The product did not, so a pause at the source went unheard
  on the machine and on an output of the product's own. Every output now
  plays silence while the source says it pauses.
- With only what the machine reports shown, the title read "CD 1 · Spor",
  the track's name with its number taken out. It is now "CD 1", with the
  track number where the app keeps it.
