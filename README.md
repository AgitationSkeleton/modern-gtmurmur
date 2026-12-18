# Modern GTMurmur

A small Python replacement for the legacy GTMurmur query service. It reads an
existing Mumble server through local ZeroC Ice and serves cached JSON or XML over
the raw TCP protocol used by GameTracker and GameDig. No web server, Qt frontend,
Mumble database access or server modification is needed.

This is a standalone compatible implementation, not an official Mumble or
GameTracker product. It is not an HTTP endpoint, browser viewer or JSONP service.
It does not include the old GTMurmur binaries/source, Mumble, Ice, certificates,
live configuration or a server watchdog.

## Requirements

- Python **3.11 or later**, with a supported Ice 3.7 Python package.
- **ZeroC Ice 3.7.11**, pinned in `requirements.txt`.
- A running Mumble server exposing its Ice API on **loopback only**.
- The `MumbleServer.ice` file matching the installed server. Tested with Mumble
  **1.5.939** and Python **3.13 on Windows x64**. Other versions/platforms are not
  claimed tested. Older `Murmur`-namespace Slice files are not supported by this
  release; neither is Ice 3.8 a drop-in replacement for the pinned SDK.

## Install

Download the source release or clone this small repository. Do not copy your
server's private data into it.

Windows PowerShell:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements.txt
Copy-Item query.config.example.json query.config.json
Copy-Item 'C:\Program Files\Mumble\server\MumbleServer.ice' .\MumbleServer.ice
```

Linux/macOS, where an appropriate wheel is available:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: -r requirements.txt
cp query.config.example.json query.config.json
```

Set `slice_path` to your installed server's matching `MumbleServer.ice`, or copy
that interface file beside the script. The example uses a working-directory
relative path; an absolute path is recommended for services. The interface file
is deliberately ignored by Git and not bundled here.

`--only-binary=:all:` prevents an unexpected large Ice source build. If there is
no wheel for your OS/Python, use a supported Python version or the official
[Ice 3.7 installation guidance](https://github.com/zeroc-ice/ice/tree/3.7/python).
Do not silently substitute a different Ice major/minor API.

## Enable Local Ice

In the active Mumble server INI, configure:

```ini
ice="tcp -h 127.0.0.1 -p 6502"
icesecretread=PUT_A_NEW_RANDOM_READ_SECRET_HERE
icesecretwrite=PUT_A_DIFFERENT_RANDOM_WRITE_SECRET_HERE
```

Generate two different strong random secrets, for example by running
`python -c "import secrets; print(secrets.token_urlsafe(32))"` twice. Restart
Mumble after changing its INI. Do not replace existing secrets used by other
administrative tools without coordinating those tools.

Put **only the read secret** into `ice_read_secret` in your local
`query.config.json`. Never forward port 6502 or copy the write secret into the
bridge. The script rejects non-loopback Ice hosts and empty/example read secrets.

The query config and INI must remain private. On Unix, restrict the config with
`chmod 600 query.config.json`; on Windows, restrict its NTFS permissions to the
service account and administrators.

## Configure

Edit `query.config.json`:

| Setting | Meaning |
| --- | --- |
| `bind` | Query listener address. Default loopback is safe for local tests; use the appropriate LAN address or wildcard only for deliberate public access. |
| `port` | Raw TCP query port, normally `27800`. |
| `ice_host`, `ice_port` | Local Mumble Ice endpoint. Keep the host loopback. |
| `ice_read_secret` | Your real, private Ice read secret. |
| `slice_path` | Matching installed `MumbleServer.ice`. |
| `server_id` | Mumble virtual server ID, normally `1`. |
| `server_name` | Hostname returned to GameTracker. Set it to your desired public server name. |
| `public_channel_ids` | Explicit allowlist, including root `0`. Child rooms need their own IDs and allowed ancestors. |
| `show_users` | Default `false`. Opt in to public player names/flags only when appropriate. Hidden rosters produce zero listed players in GameTracker. |
| `connect_url` | Public `mumble://` join URL, without account/password, query or fragment. |
| `connect_port` | Actual Mumble voice port, normally `64738`. |
| `max_users` | Public capacity metadata; does not change the Mumble server's limit. |
| `refresh_seconds` | Ice polling interval, `5` to `300` seconds. |

Only root `0` is public in the example. Add channel IDs explicitly to publish
additional rooms. Descriptions and comments are blanked; client addresses,
certificates, operating systems and plugin identities are never returned. See
[SECURITY.md](SECURITY.md) before enabling public access.

## Run And Check

Windows:

```powershell
.\.venv\Scripts\python.exe modern_gtmurmur.py --config query.config.json --check
.\.venv\Scripts\python.exe modern_gtmurmur.py --config query.config.json
```

On Unix use `.venv/bin/python` in place of the Windows Python path. `--check`
validates config and makes read-only Ice calls; it does not bind the query port,
start/restart Mumble or prove external reachability. `--version` needs no Ice SDK.
Stop the foreground listener with Ctrl+C.

For optional PM2 supervision, the included `ecosystem.config.cjs` uses the local
`.venv` interpreter, or an explicit `GTMURMUR_PYTHON` executable override:

```sh
pm2 start ecosystem.config.cjs
pm2 save
```

Configure PM2's platform-appropriate boot integration separately; saving the app
list alone does not install startup integration on Windows. Restart the bridge
after editing its config with `pm2 restart modern-gtmurmur`.

## Verify The TCP Feed

The client sends exactly `json` or `xml` and reads until the service closes the
connection. This is **not HTTP**, so a browser URL or `curl http://...` is not a
valid test. A local JSON test using Python's standard library:

```python
import json
import socket

with socket.create_connection(("127.0.0.1", 27800), timeout=3) as sock:
    sock.sendall(b"json")
    body = bytearray()
    while chunk := sock.recv(65536):
        body.extend(chunk)
print(json.loads(body))
```

Use the configured bind address if it is not loopback. Change the request to
`b"xml"` to receive XML. A stopped/unavailable Mumble instance returns a generic
`x_gtmurmur_error` response instead of stale or sensitive diagnostics.

## GameTracker And Ports

Add a **Mumble** server in GameTracker using the public host and actual Mumble
port, then set the separate **query port** to this listener's port.

| Purpose | Typical port | Public forwarding |
| --- | --- | --- |
| Mumble voice | `64738` TCP and UDP | As needed for voice clients |
| GTMurmur query | `27800` TCP | Yes, if GameTracker is outside your LAN |
| Ice administration | `6502` TCP | **Never**; loopback only |

Allow/forward the query TCP port to the machine running this service, and test
from outside your LAN. Local success does not verify router forwarding. Do not
proxy this raw TCP service through an ordinary HTTP reverse proxy.

For a GameTracker ownership claim, temporarily change `server_name` in the local
query config to the exact requested claim string and restart the **bridge**.
After claiming, restore the original value and restart the bridge again. This
does not rename Mumble's root room or modify its own INI/database.

## Tests And Limits

```sh
python -m unittest -v
```

Core tests need only Python's standard library and use fabricated users/channels
plus isolated loopback sockets. Optional Ice integration tests can use a matching
Slice file via `GTMURMUR_TEST_SLICE`; they run a fake Ice server, not your live one.

Snapshots are refreshed once per interval, not per query. Responses are capped
at 256 KiB; connections at 16; request reads/writes at two seconds; and the
per-source token bucket/history are bounded. Ice calls have bounded timeouts.
Only online/offline transitions are logged, not every querying address. These
limits reduce application load but are not upstream DDoS protection.

## References And Licensing

- [Mumble Channel Viewer Protocol](https://www.mumble.info/documentation/developer/channel-viewer-protocol/)
- [GameDig's raw TCP Mumble consumer](https://github.com/gamedig/node-gamedig/blob/master/protocols/mumble.js)
- [Mumble 1.5.939 Slice interface](https://github.com/mumble-voip/mumble/blob/v1.5.939/src/murmur/MumbleServer.ice)
- [Official ZeroC Ice 3.7.11 Python package](https://pypi.org/project/zeroc-ice/3.7.11/)

This repository's original code is MIT-licensed. Third-party dependencies have
their own terms, including ZeroC Ice's GPL/commercial licensing. No third-party
runtime or Mumble interface source is bundled; review dependency terms before
redistributing a combined application.
