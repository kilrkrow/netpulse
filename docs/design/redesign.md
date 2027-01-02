# NetPulse redesign: one view, many paths, actions in context

Status: built. Section 9 records how the open points were settled and where the build differs from the proposal.

## 1. What NetPulse is for

NetPulse answers one question for anyone, not just network people:

> "Something on my computer is slow or dropping. Where between me and the other end is the problem?"

The origin was a game with packet loss, but the same question covers a video call that freezes, a site that hangs,
a backup that crawls. The audience runs from the curious non-technical user ("how does my computer even reach that
place?") to the person who wants ports and ASNs.

Everything in this document serves that question. A feature that does not help someone find *where* is a candidate
to drop or hide.

## 2. Principles

1. **One primary view.** The path is the product. Other tabs exist today because each feature was built on its own;
   they become actions on the things in the path view.
2. **Objects and verbs.** Every visible thing is an object (this PC, a hop, a segment, a path, the shared trunk).
   Right-click gives its verbs; selecting it shows its details in the inspector panel. Nothing needs a separate tab
   to be reached.
3. **Everything is a rendering of one model.** The technical view and the simple (city) view draw the same model and
   offer the same verbs, in different words. Neither is a separate app.
4. **Quiet by default, deep on demand.** Ports, ASNs and raw numbers exist but are opt-in. Hints are subtle (the
   "double-click to pause" line is the house style).
5. **Honest about what it cannot see.** Silent routers, servers that ignore ping and UDP traffic we cannot observe
   are stated plainly, never shown as faults.
6. **Nothing leaves the machine without consent.** One lookup service, one consent switch, one cache.

## 3. Today

| Tab        | What it does                                                                                      | Fate                                                                      |
|------------|---------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------|
| Path       | Live per-hop probing to one target, segment ribbon, verdict, hop detail, IP research panel         | Becomes the only primary view                                             |
| Outages    | Outage history log                                                                                 | Stays for now (history, not a live view)                                  |
| Monitor    | Several end-to-end ping sessions; table and overlay graph; process watch (TCP); pause, delete; CSV export | Folded into Path as path rows and actions                                 |
| Traceroute | One-shot traceroute to any host; abort; "Monitor Path"; copy IP                                    | Folded into Path: the path view *is* a continuous traceroute               |
| Dossier    | DNS records, WHOIS, location (ip-api.com) for a domain or IP                                       | Folded into the inspector and context menus via one lookup service        |
| Alerts     | Alert rules and their settings                                                                     | Stays as settings; firing alerts show in the main view                    |

Two problems found while surveying:

- **Two ping engines**: `core/ping_engine.py` (Monitor) starts Windows `ping.exe` as a separate process for every
  probe, one thread per session, and parses its printed text, which changes with the Windows display language.
  `core/rc/probe.py` (Path) calls the Windows ICMP API directly (`core/rc/icmp.py`), already supports direct
  (not hop-by-hop) probing of a destination, and has a simulated prober for tests.
- **Two lookup stacks**: the Path tab's IP research (Team Cymru, RDAP, reverse DNS) honours the "allow lookups"
  consent, skips private addresses and caches. The Dossier tab ignores that consent and calls ip-api.com over plain
  HTTP (`core/dossier.py`, `_get_geoip`).

## 4. The target design

### 4.1 Layout

```
+-----------------------------------------------------------------------------------+
| Verdict: plain sentence, confidence, evidence list            [+ Add] [view] [⚙]  |
+-----------------------------------------------------------------------------------+
| ribbon:  THIS PC | GATEWAY |      STARLINK      |            INTERNET               |
|                                                                                   |
|  [PC]-[hop1]-[hops 2-6 tile] ─┬─ Cloudflare 1.1.1.1      [hop7]-[target]          |
|        shared trunk           ├─ Google 8.8.8.8          [hop7]-[target]          |
|                               └─ Game (3 conns)  light   ............[target]     |
+--------------------------------------------+--------------------------------------+
| Detail graph (selected object; overlays    | Inspector (selected object):         |
| other paths for comparison)                | quick facts, then full lookup        |
+--------------------------------------------+--------------------------------------+
```

- **Trunk**: hops shared by every traced path (same TTL, same address), drawn once.
- **Path rows**: one per destination after the routes split.
  - **Light row**: end-to-end ping only (what Monitor does today). Cheap; many allowed.
  - **Traced row**: per-hop probing, joins the trunk. Promote with one click; a light row that starts failing can
    promote itself.
- **Segment tiles** can collapse ("Starlink, hops 2-6") to make room.
- **Compact mode** (today's Monitor table) is a density toggle of the same rows, not a separate screen.

### 4.2 The `+ Add` entry point (one box, three jobs)

One field accepts a hostname, an IP, or a program name:

- **Address or host** -> adds a light path row (Monitor's target box).
- **Program** -> opens the connections dialog (4.4).
- **Look up only** -> fills the inspector without adding a row (Dossier's text box).

Recent entries are remembered, as the tab combo boxes do today.

### 4.3 Verbs per object

| Object            | Verbs (context menu; the inspector shows the same)                                                                     |
|-------------------|-------------------------------------------------------------------------------------------------------------------------|
| This PC           | Show local addresses, gateway, DNS servers; Find my public address (needs consent)                                      |
| Hop               | Quick lookup; Full lookup; Pause / resume pinging; Label as Gateway / Dish / Internet; Watch on its own row; Copy address; Alert me about this hop |
| Segment (ribbon)  | Who runs this stretch (all owners, prefixes); Rename (the dish label); Collapse / expand                                |
| Path row          | Show hops (promote light -> traced); Look up host (DNS, WHOIS, owner); Show connections and ports; Trace now (one-shot rediscovery); Copy as traceroute text; Export CSV; Pause row; Remove; Alert me about this path |
| Trunk             | Explain: "every path shares these hops; a fault here affects everything"                                                |

Notes:

- **Traceroute** survives as *Trace now* and *Copy as traceroute text* (for pasting into a support ticket).
  "Monitor Path" from the Traceroute tab is now simply *Show hops*.
- **Alerts**: rules live in settings; *Alert me about this* pre-fills a rule for the object. A firing alert badges
  the object in the main view.
- **Discoverability**: the selected object shows one subtle hint line for its most useful hidden gesture, as the
  hop cell does now. A first-run coach mark may point at `+ Add` and right-click.

### 4.4 Program-first flow

1. `+ Add` -> type or pick a running program (or one not yet running: watching starts when it launches).
2. A dialog lists its connections, **all checked**. Grouped by remote address (we ping addresses, not ports), with a
   count per group. Sorted by connection age (long-lived first). Well-known ports annotated (443 = HTTPS).
3. Uncheck what you do not want; press Monitor. Each group becomes a light row.
4. "Keep watching for new connections" (default on): servers that appear later (a match server after the lobby)
   are added automatically.

**Ports** are captured (local and remote port, protocol) and hidden by default; a *Show ports* toggle reveals them in
the dialog and on expanded rows.

**Limitation to state in the UI**: Windows' connection table gives remote addresses for TCP only. UDP (most game and
call traffic) needs packet observation: an elevated kernel network trace (ETW) or a capture driver. See 6.3.

### 4.5 Verdict across paths

With a shared trunk the verdict can compare:

- Fault on the trunk -> every path suffers -> "your side" (router, ISP, dish), high confidence.
- One row fails while others cross the same trunk cleanly -> "that destination's side; your connection is fine".
- A destination that never answers ping is treated like a silent hop: "does not answer pings", not "down".

### 4.6 One lookup service

Merge Dossier into `core/rc/ipinfo.py`'s design:

- One consent switch, one cache, never sends private or CGNAT addresses.
- Sources: Team Cymru (owner), RDAP (registration), reverse DNS, DNS records and WHOIS for hostnames.
- Location is optional and over HTTPS only; shown as "registered in" (RDAP) by default, because router locations
  are often wrong.
- Two depths: **quick card** (owner, country, reverse DNS; instant from cache) and **full lookup** in the inspector.

## 5. Architecture shift that everything rests on

Separate **model** from **rendering**:

- A path model: trunk, rows, segments, hops, each with a stable id, live state, and the list of verbs it offers.
- An action registry: verbs are defined once (id, label for technical view, label for simple view, enabled-when,
  handler). Context menus, the inspector and keyboard shortcuts all read it.
- Renderers: today's technical view first; the simple (city) view later is another renderer over the same model and
  registry.

This is the reason slice 1 is worth doing before the city view: once verbs live in a registry, every later view gets
them for free.

The model is shaped for many paths from the start: paths are a list of rows (slice 1 has the existing traced path
plus light rows), and hops are objects that a later trunk can share between rows. Slice 2 then adds the trunk
without restructuring the model.

## 6. Delivery slices

### Slice 1: merge the tabs (first PR series)

- Path model and action registry (5).
- Context menus and inspector driven by the registry.
- One lookup service with consent; Dossier's DNS / WHOIS folded in; plain-HTTP location removed or moved to HTTPS.
- `+ Add` box; light path rows (end-to-end ping) on the Path view, with Monitor's pause, delete, compact mode, overlay
  graph and CSV export.
- **Engine merge**: light rows run on the Path engine (`core/rc/probe.py`, direct probing through the ICMP API),
  extended for several destinations and hostname targets. `core/ping_engine.py` is deleted with the Monitor tab.
  Building light rows on the old engine would mean writing them twice.
- Program connections dialog (TCP), all checked by default, ports captured and hidden behind *Show ports*.
- Traceroute verbs (*Trace now*, *Copy as traceroute text*).
- Remove the Monitor, Traceroute and Dossier tabs once every feature in section 3 has a home. Alerts rules move to
  settings with *Alert me about this*.

Out of slice 1: more than one traced path, and the shared trunk (the existing traced path stays as it is), and UDP.
The model is shaped for them (section 5), so slice 2 adds rather than rewrites.

### Slice 2: many traced paths

- Per-hop probing for several targets on the merged engine (the engine itself is merged in slice 1).
- Traced rows, trunk detection (merge only identical hops; split early on load-balanced routes), auto-promotion.
- Cross-path verdict (4.5). Probe budget: cap traced rows (about 4-5) or slow unselected rows.
- Hostname targets for traced rows (light rows get them in slice 1).

### Slice 3: UDP visibility (prototype starts now, alongside slice 1)

It is the largest unknown and decides whether the program-first flow works for games and calls, and it touches none
of slice 1's code. So the prototype runs in parallel with slice 1 rather than waiting:

- Prototype: an elevated ETW kernel-network trace that lists a program's UDP remote endpoints. Decide the elevation
  UX ("Run elevated to see game and call traffic"): the whole app elevated, or a small elevated helper.
- Once slice 1's connections dialog exists and the prototype works, fold UDP endpoints into the dialog.

### Slice 4: simple (city) view

See enhancement E2.

## 7. Enhancements (separate from the slices)

### E1. Watch the basics by default

A setting, on by default: monitor your DNS servers and the ISP hand-off point (first hop whose owner is not your
ISP's ASN) as rows or markers. Also helps the city view place its on-ramp.

### E2. Simple view: the city metaphor

A plain-language rendering of the same model, for people who know nothing about networks.

| Network                    | City                                                                                       |
|----------------------------|--------------------------------------------------------------------------------------------|
| Your PC                    | Your house                                                                                 |
| Router (gateway)           | Your garage / driveway                                                                     |
| ISP                        | Neighbourhood streets (Starlink: a sky bridge or cable car)                                 |
| ISP hand-off               | The on-ramp                                                                                |
| Internet backbone          | The freeway                                                                                |
| Destination network        | The exit                                                                                   |
| Server                     | The building you are going to                                                              |
| DNS                        | Asking for the street address before you leave                                             |
| Each router                | A signpost at an intersection pointing to the next road                                     |

Live states map onto the scene: latency = traffic jam; loss = cars that do not arrive; down hop = road closure;
silent router = a signpost that will not answer questions but still points the way (explains "100% loss is not a
fault"). The verdict reads as a sentence: "The road from your neighbourhood to the freeway is closed."

Visuals: isometric ("not quite 2D") tiles laid along the path, drawn by Qt from a fixed asset set. Before generating
art (ComfyUI), fix the list of pieces and states so the set is made once, in one style. The DNSimple "How DNS works"
comic is inspiration for tone only; all art is original.

## 8. Open questions (settled, see 9)

- Outages tab: keep as is, or become a timeline strip under the path?
- How many light rows before compact mode turns on automatically?
- Should *Keep watching* persist across restarts (watch this program whenever it runs)?
- Elevation: run the whole app elevated, or a small elevated helper only for UDP observation?

## 9. As built

- **After a break, everything past it is grey.** Once nothing beyond the failed hop answers on any path, those hops and
  rows read CUT OFF in grey, with the last good latency. Only the hop that failed is red. One reply from further on is
  enough to call it a quiet router instead.
- **Two tabs**: Path and Outages. The outage log stays a tab. Settings, screenshots, CSV and the report moved into the
  top right corner of the Path page and its Copy report menu, so the icon dock is gone.
- **Views** are chosen by hand (Technical, Compact, Simple) and remembered. Nothing switches by itself.
- **Limits**: 5 traced paths (the main one included), 40 destinations, 12 rows in use per program. Closed rows do not count; the 20 newest per program are kept.
- **A failing ping-only row shows its hops by itself**, unless the whole connection is in trouble. That choice is not saved.
- **Programs**: a watched program is remembered across restarts. With several servers, its rows stand
  under one heading and are named by their role (from the reverse name) or else their address. Servers that were unticked or removed do not come back. Addresses on your own network are not added.
- **Closed connections** (`core/rc/progwatch.py`, `core/rc/rowgroups.py`): the row stays, grey, with "closed 2 min ago". It is
  not pinged and not judged, and continues with its history when the program reconnects; losses from before are not judged
  again. After 10 minutes it folds into one line per program, except when pinned or when the user asked for its hops. When
  the program exits all its rows close at once and the heading says so. A TCP connection counts as closed 10 seconds after it
  ended, UDP after 60 seconds of silence, or 180 while the program still holds the port. Each time a row comes back after
  going quiet its limit doubles (10 minutes at most), so it does not flicker. Without the UDP helper only the port decides.
  The limits are settings. "Hide stale traffic" only hides closed rows; "Automatically remove stale traffic" (off at first)
  deletes them with their history. Neither touches pinned rows or rows whose hops the user asked for.
- **UDP**: a small separate helper (`core/rc/udptrace.py`) listens to the Windows kernel's network events as administrator,
  after the normal Windows prompt, once per run of NetPulse. NetPulse itself never runs elevated. The helper reads process
  id, address and ports, never contents, and ends with NetPulse.
- **Basics by default (E1)**: this PC's DNS servers are rows; the hand-off is marked when hop owners are known, which
  needs lookups to be allowed.
- **Hand-off and owners use one consent switch** and private addresses are never sent, also in a full lookup.
- **Simple view (E2)** is drawn in code (isometric shapes), without image assets.
