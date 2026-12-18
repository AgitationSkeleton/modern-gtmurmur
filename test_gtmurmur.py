from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
import xml.etree.ElementTree as ET

import modern_gtmurmur as query


def fixture():
    def channel(identity, parent, name):
        return SimpleNamespace(id=identity, parent=parent, position=0, name=name,
                               temporary=False, links=[], description="PRIVATE_DESCRIPTION")

    def user(session, name, channel_id, userid=-1):
        return SimpleNamespace(session=session, userid=userid, name=name, channel=channel_id,
                               mute=False, deaf=False, selfMute=False, selfDeaf=False,
                               suppress=False, onlinesecs=10, address=tuple(range(16)),
                               comment="PRIVATE_COMMENT", identity="PRIVATE_IDENTITY",
                               os="PRIVATE_OS", certificate="PRIVATE_CERTIFICATE")

    channels = {0: channel(0, -1, "Root"), 1: channel(1, 0, "Public"),
                99: channel(99, 0, "PRIVATE_ROOM")}
    channels[1].links = [0, 99]
    users = {1: user(1, "Guest & Friend", 1), 2: user(2, "Member", 0, 3),
             3: user(3, "PRIVATE_PERSON", 99, 4)}
    config = {"server_name": "Example server", "public_channel_ids": [0, 1],
              "show_users": True, "connect_url": "mumble://mumble.example.com:64738/",
              "connect_port": 64738, "max_users": 100, "server_id": 1,
              "ice_host": "127.0.0.1", "ice_port": 6502,
              "ice_read_secret": "unit-test-read-secret", "refresh_seconds": 5}
    return channels, users, config


class SerializationTests(unittest.TestCase):
    def data(self):
        channels, users, config = fixture()
        return query.document(channels, users, config, "1.5.test")

    def test_json_shape_and_public_guest(self):
        value = self.data()
        self.assertEqual(value["name"], "Example server")
        self.assertEqual(value["x_gtmurmur_connectport"], 64738)
        self.assertEqual(value["root"]["channels"][0]["users"][0]["userid"], -1)
        self.assertEqual(len(value["root"]["channels"]), 1)

    def test_private_channels_and_fields_are_not_serialized(self):
        for body in query.encode(self.data()).values():
            for forbidden in (b"PRIVATE", b"address", b"certificate", b"identity", b"osversion"):
                self.assertNotIn(forbidden, body)
        self.assertEqual(self.data()["root"]["channels"][0]["links"], [0])

    def test_xml_is_namespaced_and_escaped(self):
        xml = query.encode(self.data())["xml"]
        self.assertIn(b"Guest &amp; Friend", xml)
        root = ET.fromstring(xml)
        self.assertEqual(root.tag, "{" + query.NS + "}server")
        self.assertEqual(len(root.findall(".//{" + query.NS + "}user")), 2)
        self.assertEqual(root.find(".//{" + query.NS + "}user").get("mute"), "false")

    def test_roster_is_opt_in(self):
        channels, users, config = fixture()
        config.pop("show_users")
        value = query.document(channels, users, config, "test")
        self.assertEqual(value["root"]["users"], [])
        self.assertEqual(value["root"]["channels"][0]["users"], [])

    def test_hidden_parent_hides_its_allowed_child(self):
        channels, users, config = fixture()
        channels[1].parent = 99
        value = query.document(channels, users, config, "test")
        self.assertEqual(value["root"]["channels"], [])

    def test_control_characters_and_names_are_bounded(self):
        self.assertEqual(query.text("a\x00\n\tb"), "ab")
        self.assertEqual(len(query.text("x" * 500)), 200)

    def test_response_size_is_bounded(self):
        with self.assertRaises(ValueError):
            query.encode({"name": "x" * query.MAX_RESPONSE})

    def test_missing_root_is_rejected(self):
        channels, users, config = fixture()
        del channels[0]
        with self.assertRaises(ValueError):
            query.document(channels, users, config, "test")

    def test_fallback_connect_url_is_generic(self):
        channels, users, config = fixture()
        config.pop("connect_url")
        self.assertEqual(query.document(channels, users, config, "test")["x_connecturl"],
                         "mumble://localhost:64738/")


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.slice = Path(self.temp.name) / "MumbleServer.ice"
        self.slice.touch()
        self.config = {**fixture()[2], "slice_path": str(self.slice)}

    def test_good_config(self):
        query.validate(self.config)

    def test_remote_ice_hosts_rejected(self):
        for host in ("0.0.0.0", "mumble.example.com", "::"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                query.validate({**self.config, "ice_host": host})

    def test_invalid_ports_rejected(self):
        for key in ("port", "ice_port", "connect_port"):
            for value in (0, 65536):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    query.validate({**self.config, key: value})

    def test_public_channel_allowlist_required(self):
        for ids in ([], [1]):
            with self.assertRaises(ValueError):
                query.validate({**self.config, "public_channel_ids": ids})

    def test_poll_interval_bounded(self):
        for seconds in (0, 4, 301):
            with self.assertRaises(ValueError):
                query.validate({**self.config, "refresh_seconds": seconds})

    def test_empty_and_example_read_secrets_rejected(self):
        for secret in (None, "", "REPLACE_WITH_YOUR_READ_SECRET"):
            with self.assertRaises(ValueError):
                query.validate({**self.config, "ice_read_secret": secret})

    def test_public_connect_url_cannot_leak_credentials(self):
        for url in ("https://mumble.example.com/", "mumble://member:example@localhost/",
                    "mumble://localhost/?password=example", "mumble://localhost/#example"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                query.validate({**self.config, "connect_url": url})

    def test_missing_slice_rejected(self):
        with self.assertRaises(ValueError):
            query.validate({**self.config, "slice_path": str(self.slice) + ".missing"})


class CacheTests(unittest.TestCase):
    def test_cache_goes_offline_when_stale(self):
        channels, users, config = fixture()
        cache = query.Snapshot()
        self.assertIn(b"x_gtmurmur_error", cache.response("json"))
        cache.update(query.document(channels, users, config, "test"))
        self.assertIn(b'"root"', cache.response("json"))
        cache.updated = time.monotonic() - 21
        self.assertIn(b"x_gtmurmur_error", cache.response("json"))

    def test_rate_limit_and_bounded_source_history(self):
        service = query.QueryService(query.Snapshot())
        self.assertEqual([service.allow("source") for _ in range(6)], [True] * 5 + [False])
        for number in range(1500):
            service.allow(str(number))
        self.assertEqual(len(service.recent), 1024)

    def test_error_response_contains_no_internal_details(self):
        value = json.loads(query.error_response()["json"])
        self.assertEqual(set(value), {"x_gtmurmur_error"})


class NetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        channels, users, config = fixture()
        self.snapshot = query.Snapshot()
        self.snapshot.update(query.document(channels, users, config, "test"))
        self.service = query.QueryService(self.snapshot)
        self.server = await asyncio.start_server(self.service.handle, "127.0.0.1", 0, limit=32)
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()

    async def request(self, parts):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        try:
            for part in parts:
                writer.write(part)
                await writer.drain()
                await asyncio.sleep(0)
            return await asyncio.wait_for(reader.read(), 4)
        except (ConnectionResetError, BrokenPipeError):
            return b""
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionResetError, BrokenPipeError):
                pass

    async def test_fragmented_json(self):
        result = json.loads(await self.request([b"j", b"s", b"o", b"n"]))
        self.assertEqual(result["name"], "Example server")

    async def test_xml(self):
        result = ET.fromstring(await self.request([b"xml"]))
        self.assertEqual(result.get("name"), "Example server")

    async def test_http_is_not_accepted(self):
        self.assertEqual(await self.request([b"GET"]), b"")

    async def test_excess_clients_are_rejected(self):
        self.service.clients = query.MAX_CLIENTS
        self.assertEqual(await self.request([b"json"]), b"")

    async def test_incomplete_request_does_not_hold_connection_indefinitely(self):
        self.assertEqual(await self.request([b"j"]), b"")

    async def test_stale_snapshot_returns_generic_error(self):
        self.snapshot.updated = 0
        result = json.loads(await self.request([b"json"]))
        self.assertEqual(set(result), {"x_gtmurmur_error"})


@unittest.skipUnless(os.environ.get("GTMURMUR_TEST_SLICE"), "Optional: set GTMURMUR_TEST_SLICE and install Ice 3.7")
class IceIntegrationTests(unittest.TestCase):
    def test_real_ice_transport_uses_only_read_calls(self):
        Ice, api = query.load_api(os.environ["GTMURMUR_TEST_SLICE"])
        channels, users, config = fixture()
        config["slice_path"] = os.environ["GTMURMUR_TEST_SLICE"]
        channels = {key: api.Channel(id=item.id, parent=item.parent, name=item.name,
                                    position=item.position, links=item.links)
                    for key, item in channels.items()}
        users = {key: api.User(session=item.session, userid=item.userid, name=item.name,
                              channel=item.channel, address=item.address, onlinesecs=item.onlinesecs,
                              identity=item.identity, comment=item.comment)
                 for key, item in users.items()}
        calls = []

        class Server(api.Server):
            def isRunning(self, current=None):
                calls.append(current.operation)
                return True

            def getChannels(self, current=None):
                calls.append(current.operation)
                return channels

            def getUsers(self, current=None):
                calls.append(current.operation)
                return users

        class Meta(api.Meta):
            def getServer(self, id, current=None):
                calls.append(current.operation)
                if current.ctx.get("secret") != config["ice_read_secret"]:
                    raise api.InvalidSecretException()
                return server_proxy

            def getVersion(self, current=None):
                calls.append(current.operation)
                return 1, 5, 939, "1.5.test"

        with Ice.initialize() as communicator:
            adapter = communicator.createObjectAdapterWithEndpoints("UnitTest", "tcp -h 127.0.0.1 -p 0")
            server_proxy = api.ServerPrx.uncheckedCast(adapter.add(Server(), Ice.stringToIdentity("server1")))
            proxy = adapter.add(Meta(), Ice.stringToIdentity("Meta"))
            adapter.activate()
            config["ice_port"] = proxy.ice_getEndpoints()[0].getInfo().port
            reader = query.IceReader(config)
            try:
                value = reader.snapshot()
                self.assertEqual(value["root"]["users"][0]["name"], "Member")
                self.assertEqual(set(calls), {"getServer", "getVersion", "isRunning", "getChannels", "getUsers"})
                calls.clear()
                reader.config["show_users"] = False
                self.assertEqual(reader.snapshot()["root"]["users"], [])
                self.assertNotIn("getUsers", calls)
            finally:
                reader.close()


if __name__ == "__main__":
    unittest.main()
