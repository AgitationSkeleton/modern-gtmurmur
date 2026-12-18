"""Small GTMurmur-compatible TCP JSON/XML service using read-only Mumble Ice calls."""
from __future__ import annotations

import argparse
import asyncio
from collections import OrderedDict
from functools import lru_cache
import importlib
import ipaddress
import json
import logging
from pathlib import Path
import threading
import time
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

LOG = logging.getLogger("modern-gtmurmur")
VERSION = "1.0.0"
MAX_RESPONSE = 262144
MAX_CLIENTS = 16
NS = "http://mumble.sourceforge.net/Channel_Viewer_Protocol"
ET.register_namespace("", NS)


def text(value, maximum=200):
    return "".join(char for char in str(value) if ord(char) >= 32)[:maximum]


def validate(config):
    if not ipaddress.ip_address(config.get("ice_host", "127.0.0.1")).is_loopback:
        raise ValueError("The Ice administrative endpoint must remain loopback-only")
    ipaddress.ip_address(config.get("bind", "127.0.0.1"))
    for key, default in (("port", 27800), ("ice_port", 6502), ("connect_port", 64738)):
        if not 1 <= int(config.get(key, default)) <= 65535:
            raise ValueError("Invalid port")
    if not config.get("public_channel_ids") or 0 not in config["public_channel_ids"]:
        raise ValueError("Explicitly list public channels including root 0")
    if not 5 <= float(config.get("refresh_seconds", 5)) <= 300:
        raise ValueError("Use a refresh interval between 5 and 300 seconds")
    if not config.get("ice_read_secret") or config["ice_read_secret"] == "REPLACE_WITH_YOUR_READ_SECRET":
        raise ValueError("Configure a nonempty Ice read secret")
    if "connect_url" in config:
        url = urlsplit(config["connect_url"])
        if url.scheme != "mumble" or not url.hostname or url.username is not None or url.password is not None or url.query or url.fragment:
            raise ValueError("Use a mumble:// connect URL without credentials, query or fragment")
    if not Path(config["slice_path"]).is_file():
        raise ValueError("Installed MumbleServer.ice file is missing")


def document(channels, users, config, version):
    allowed = {int(value) for value in config["public_channel_ids"]}
    public = {}
    for identity, channel in channels.items():
        if identity not in allowed:
            continue
        public[identity] = {
            "id": channel.id, "parent": channel.parent, "position": channel.position,
            "name": text(channel.name), "description": "", "temporary": channel.temporary,
            "links": [value for value in channel.links if value in allowed],
            "users": [], "channels": [],
        }
    if 0 not in public:
        raise ValueError("Mumble did not provide the root channel")
    connected = set()

    def branch(identity, ancestors):
        if identity in ancestors or len(ancestors) > 64:
            raise ValueError("Invalid channel hierarchy")
        node = public[identity]
        connected.add(identity)
        children = [item for item in public.values() if item["parent"] == identity and item["id"] != identity]
        children.sort(key=lambda item: (item["position"], item["name"], item["id"]))
        node["channels"] = [branch(item["id"], ancestors | {identity}) for item in children]
        return node

    root = branch(0, set())
    if config.get("show_users", False):
        for user in sorted(users.values(), key=lambda item: item.session):
            if user.channel not in connected:
                continue
            # Never serialize the Ice User object: it also contains IP, certificates and OS data.
            public[user.channel]["users"].append({
                "session": user.session, "userid": user.userid, "name": text(user.name),
                "channel": user.channel, "mute": user.mute, "deaf": user.deaf,
                "selfMute": user.selfMute, "selfDeaf": user.selfDeaf, "suppress": user.suppress,
                "comment": "", "onlinesecs": user.onlinesecs,
            })
    port = int(config.get("connect_port", 64738))
    return {
        "id": int(config.get("server_id", 1)), "name": text(config["server_name"]), "root": root,
        "x_connecturl": config.get("connect_url", f"mumble://localhost:{port}/"),
        "x_gtmurmur_connectport": port, "x_gtmurmur_max_users": int(config.get("max_users", 100)),
        "x_gtmurmur_server_version": text(version),
    }


def xml_document(value):
    def attributes(data, excluded=()):
        result = {}
        for key, field in data.items():
            if key in excluded:
                continue
            if isinstance(field, bool):
                field = str(field).lower()
            elif isinstance(field, list):
                field = " ".join(map(str, field))
            result[key] = str(field)
        return result

    root = ET.Element(f"{{{NS}}}server", {**attributes(value, {"root", "x_gtmurmur_error"}), "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance"})
    if "x_gtmurmur_error" in value:
        ET.SubElement(root, f"{{{NS}}}x_gtmurmur_error").text = value["x_gtmurmur_error"]
    if "root" in value:
        def add(parent, channel):
            node = ET.SubElement(parent, f"{{{NS}}}channel", attributes(channel, {"users", "channels"}))
            for user in channel["users"]:
                ET.SubElement(node, f"{{{NS}}}user", attributes(user))
            for child in channel["channels"]:
                add(node, child)
        add(root, value["root"])
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def encode(value):
    encoded = {"json": json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), "xml": xml_document(value)}
    if any(len(body) > MAX_RESPONSE for body in encoded.values()):
        raise ValueError("Query response exceeds the configured safety limit")
    return encoded


def error_response():
    return encode({"x_gtmurmur_error": "Mumble is offline or its read-only query is unavailable"})


@lru_cache(maxsize=4)
def load_api(slice_path):
    import Ice
    Ice.loadSlice(f'-I"{Ice.getSliceDir()}" "{Path(slice_path)}"')
    return Ice, importlib.import_module("MumbleServer")


class IceReader:
    def __init__(self, config):
        self.config = config
        self.Ice, self.api = load_api(config["slice_path"])
        props = self.Ice.createProperties()
        props.setProperty("Ice.ThreadPool.Client.Size", "1")
        props.setProperty("Ice.ThreadPool.Client.SizeMax", "1")
        props.setProperty("Ice.Override.ConnectTimeout", "1500")
        props.setProperty("Ice.RetryIntervals", "-1")
        props.setProperty("Ice.Warn.Connections", "0")
        data = self.Ice.InitializationData()
        data.properties = props
        self.communicator = self.Ice.initialize(data)
        self.meta = None

    def snapshot(self):
        try:
            if self.meta is None:
                host = self.config.get("ice_host", "127.0.0.1")
                port = int(self.config.get("ice_port", 6502))
                proxy = self.communicator.stringToProxy(f'Meta:tcp -h "{host}" -p {port} -t 1500').ice_invocationTimeout(1500)
                context = {"secret": self.config["ice_read_secret"]} if self.config.get("ice_read_secret") else {}
                self.meta = self.api.MetaPrx.checkedCast(proxy.ice_context(context))
                if self.meta is None:
                    raise ValueError("Mumble Ice interface did not match")
            server = self.meta.getServer(int(self.config.get("server_id", 1)))
            if server is None:
                raise ValueError("Virtual server does not exist")
            server = server.ice_invocationTimeout(1500).ice_context(self.meta.ice_getContext())
            if not server.isRunning():
                raise ValueError("Virtual server is stopped")
            version = self.meta.getVersion()[3]
            users = server.getUsers() if self.config.get("show_users", False) else {}
            return document(server.getChannels(), users, self.config, version)
        except Exception:
            self.meta = None
            raise

    def close(self):
        self.communicator.destroy()


class Snapshot:
    def __init__(self, max_age=20):
        self.data = error_response()
        self.updated = 0.0
        self.max_age = max_age

    def update(self, value):
        self.data = encode(value)
        self.updated = time.monotonic()

    def response(self, kind):
        return self.data[kind] if time.monotonic() - self.updated <= self.max_age else error_response()[kind]


def refresh(reader, cache, interval, stop):
    was_online = None
    while not stop.is_set():
        try:
            cache.update(reader.snapshot())
            online = True
        except Exception:
            # Do not expose Ice exceptions, host addresses, or secret contexts in query/log output.
            cache.data = error_response()
            cache.updated = time.monotonic()
            online = False
        if online != was_online:
            LOG.info("Mumble query source %s", "online" if online else "unavailable; will retry")
        was_online = online
        stop.wait(interval)


class QueryService:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.clients = 0
        self.recent = OrderedDict()

    def allow(self, host):
        now = time.monotonic()
        stamp, tokens = self.recent.pop(host, (now, 5.0))
        tokens = min(5.0, tokens + (now - stamp) / 2)
        allowed = tokens >= 1
        self.recent[host] = (now, max(0.0, tokens - 1) if allowed else tokens)
        while len(self.recent) > 1024:
            self.recent.popitem(last=False)
        return allowed

    async def handle(self, reader, writer):
        host = writer.get_extra_info("peername")[0]
        if self.clients >= MAX_CLIENTS or not self.allow(host):
            writer.close()
            return
        self.clients += 1
        try:
            async with asyncio.timeout(2):
                # Legacy GameTracker/GameDig send three/four raw bytes, not an HTTP request.
                token = await reader.readexactly(3)
                if token == b"xml":
                    kind = "xml"
                elif token == b"jso" and await reader.readexactly(1) == b"n":
                    kind = "json"
                else:
                    return
                writer.write(self.snapshot.response(kind))
                await writer.drain()
        except (TimeoutError, OSError, asyncio.IncompleteReadError):
            pass
        finally:
            self.clients -= 1
            writer.close()
            try:
                async with asyncio.timeout(1):
                    await writer.wait_closed()
            except (TimeoutError, OSError):
                pass


async def serve(config, cache):
    service = QueryService(cache)
    server = await asyncio.start_server(service.handle, config.get("bind", "127.0.0.1"), int(config.get("port", 27800)), limit=32, backlog=16)
    LOG.info("Modern GTMurmur ready; cached read-only JSON/XML, no query/IP announcements")
    async with server:
        await server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=f"Modern GTMurmur {VERSION}")
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("query.config.json"))
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8-sig"))
    validate(config)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    reader = IceReader(config)
    if args.check:
        try:
            result = reader.snapshot()
            print(json.dumps({"configuration_valid": True, "mumble_online": True, "server_name": result["name"], "query_bytes": len(encode(result)["json"])}))
        except Exception:
            print(json.dumps({"configuration_valid": True, "mumble_online": False, "note": "No Mumble server was started or changed"}))
        finally:
            reader.close()
        return
    interval = float(config.get("refresh_seconds", 5))
    cache, stop = Snapshot(max(20, 2 * interval)), threading.Event()
    worker = threading.Thread(target=refresh, args=(reader, cache, interval, stop), daemon=True, name="mumble-read-only")
    worker.start()
    try:
        asyncio.run(serve(config, cache))
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        worker.join(timeout=12)
        reader.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, ImportError) as error:
        print("Modern GTMurmur setup error:", type(error).__name__)
        raise SystemExit(1)
