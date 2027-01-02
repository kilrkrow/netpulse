# NetPulse

Windows tray tool that tells you which hop is breaking your connection — instantly, in plain English.

![NetPulse during a Starlink outage: the dish is marked FAULT STARTS HERE and everything past it is greyed out](docs/screenshots/hero.png)

When your internet goes down, you can't tell whether it's your router, your dish, your ISP, or the destination. NetPulse probes every hop on the path to a stable target continuously and surfaces a plain-English verdict with the evidence — no guessing, no manual traceroutes.

## What it does

- **One view, many destinations** - watch game servers, calls and sites side by side. The hops they share are drawn once; each destination has its own row after the split
- **Path map** - live latency, loss, jitter and a 60-second trace per hop. When something breaks, only the failed hop is red and everything past it is greyed out
- **Verdict** - a plain-English diagnosis ("Dish is down: your router is fine, the Starlink link is not") with its evidence. It compares destinations, so it can also say "That server is losing packets. Your connection is fine." It says "Can't tell" instead of guessing when data is thin
- **Add a program** - type or pick a program and NetPulse shows the servers it talks to and watches them, including ones that appear later
- **Outage log** — every disconnect is stored in a local SQLite database with start time, duration and failing segment; survives restarts
- **Copy report** — one click puts a plain-text summary on the clipboard for support calls
- **Everything else is a right-click away** - look up a host (DNS, WHOIS, owner), trace now, copy as traceroute text, export CSV, alert me about this path, pause
- **Simple view** - the same facts as a little city: your house, your garage, the sky bridge, and roads to the buildings you visit
- **Runs unprivileged** - uses the Windows ICMP API directly; no raw sockets, no router login. Only *Include game and call traffic (UDP)* needs administrator rights: Windows then asks for permission for a small separate helper, and NetPulse itself stays unprivileged

## Quick start
Dish detection: CGNAT addresses (100.64.0.0/10), the dish at `192.168.100.1` when reachable, and hops whose owner is Starlink (AS14593, only after you allow lookups).

### Tray

Right-click the tray icon for the current status, **Copy report**, **Start with Windows**, **Add to Start menu**, **Settings...**, **About** and **Exit**. Closing the window keeps NetPulse running in the tray; **Exit NetPulse** quits it completely. `NetPulse.exe --background` starts hidden in the tray (this is what **Start with Windows** registers).

### Where data lives

`%LOCALAPPDATA%\NetPulse\` holds `netpulse.db` (outage log and lookup cache) and `settings.json`. Hosts typed into versions up to 1.4 (`%APPDATA%\NetPulse\history.json`) are offered in the Add box. Nothing is written to the program folder.

Location in a full lookup comes from the **Location source** in Settings, and only while *Allow IP lookups* is on. It is **Off** by default. The choices are: IP2Location LITE (a local DB5 BIN file, plus an optional ASN LITE BIN, that you download yourself after signing up at https://www.ip2location.com/register?id=lite; nothing leaves the PC, and Settings warns when a file is more than 31 days old), IP2Location.io over HTTPS (keyless 1,000 lookups a day, or a free key for 50,000 a month), or a Custom HTTPS JSON service with dotted-path field mappings. Keys and header values are kept in the OS secure store (Windows Credential Manager), never in settings.json. Plain http:// sources are refused.

## Using it

- **Add** (top right): a host name, an address or a program. For a program, type a few letters and pick it from the list of running ones. The magnifier in the box looks something up without watching it.
- **Technical / Compact / Simple**: three drawings of the same data. Compact is a table; ticked rows are drawn together on the graph.
- **Show hops** on a row traces its whole path (up to 5 paths at once). A row that starts failing shows its hops by itself.
- **When a program closes a connection**, its row turns grey, is no longer pinged and no longer counts in the verdict. It goes on with its history when the program connects again. After ten minutes closed rows fold into one line per program; click it to open them. Rows you pin (right-click) or whose hops you show stay in view. UDP never says that it ended, so it counts as closed after a minute of silence, or three while the program still holds the port. **Hide stale traffic**, beside the confidence line, leaves closed rows out; Settings can remove them for good after a time you choose, and has the other limits too.
- **Right-click** this PC, a hop, a stretch or a row for its actions; the inspector at the bottom right has the same ones as buttons.
- **Copy report** has a small menu with the screenshot, CSV and alert-rule actions.
- **Settings**: ping interval, timeout and graph length, watched programs, DNS watching, lookups and alert rules.

NetPulse pings the address of a server. It lists ports but never connects to them, and a server that ignores pings is shown as "does not answer pings", not as down.

## Run from source

```bash
pip install -r requirements.txt
python main.py
```

Python 3.10 or later on Windows. The tray icon appears in the system tray; right-click it for the menu.

To try the full UI without touching your real network:

```bash
python main.py --simulate game-loss
python main.py --simulate starlink-drop
```

Other scenarios: `many-paths`, `healthy`, `dish-outage`, `gateway-outage`, `internet-outage`, `cant-tell`, `loss`, `latency`.

## Screenshots

![Path view with six destinations where only one game server loses packets](docs/screenshots/feature-paths.png)

*One server is losing packets; the others cross the same connection without trouble.*

![Simple view drawing the connection as a city](docs/screenshots/feature-simple.png)

*The simple view of the same moment.*

![Outage log showing a single simulated Starlink outage entry](docs/screenshots/feature-outages.png)

*The Disconnect Log — every outage is stored locally with start time, duration and which segment failed.*

## Build the executable

```bash
build.bat
```

Wraps PyInstaller with `NetPulse.spec` and writes `%TEMP%\NetPulse-dist\NetPulse\NetPulse.exe`.

It also fills `release\`: the app folder, a portable zip and, when [Inno Setup 6](https://jrsoftware.org/isinfo.php) is installed, `NetPulse-<version>-setup.exe`. The installer is per user, needs no administrator permission, upgrades an existing copy in `%LOCALAPPDATA%\Programs\NetPulse` and keeps your settings and history.

## Tests

```bash
python -m pytest
```

## License

[GPL-3.0](LICENSE)

## Feedback

Questions, ideas and bug reports are welcome in [Issues](https://github.com/kilrkrow/netpulse/issues).

---

Built by kilrkrow · [Fox & Dove](https://foxanddoveconsulting.com) · more tools at [github.com/kilrkrow](https://github.com/kilrkrow)
