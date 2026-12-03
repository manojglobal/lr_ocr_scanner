import json
import os
import socket
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, CURRENT_DIR)

import main


class TestEnvHostPortAndDiscovery(unittest.TestCase):
    def test_host_and_port_from_env(self):
        with patch.dict(os.environ, {"HOST": "0.0.0.0", "PORT": "8000"}, clear=False):
            with patch.object(sys, "argv", ["main.py"]):
                self.assertEqual(main.get_server_host(), "0.0.0.0")
                self.assertEqual(main.get_server_port(), 8000)

        with patch.dict(os.environ, {"HOST": "0.0.0.0", "PORT": "9015"}, clear=False):
            with patch.object(sys, "argv", ["main.py"]):
                self.assertEqual(main.get_server_host(), "0.0.0.0")
                self.assertEqual(main.get_server_port(), 9015)

        with patch.dict(os.environ, {"PORT": "invalid_port", "BACKEND_PORT": "9090"}, clear=False):
            with patch.object(sys, "argv", ["main.py"]):
                self.assertEqual(main.get_server_port(), 9090)

        with patch.dict(os.environ, {"PORT": "8000"}, clear=False):
            with patch.object(sys, "argv", ["main.py", "--port", "9015"]):
                self.assertEqual(main.get_server_port(), 9015)

    def test_public_server_url_and_health_check_port(self):
        with patch.dict(
            os.environ,
            {"PORT": "9015", "PUBLIC_SERVER_URL": "http://122.179.131.232:9015/"},
            clear=False,
        ):
            with patch.object(sys, "argv", ["main.py"]):
                self.assertEqual(main.get_public_server_url(), "http://122.179.131.232:9015")
                health = main.health_check()
                self.assertEqual(health["port"], 9015)

    def test_get_server_config_local_vs_production(self):
        # Local development (PORT=8000, no PUBLIC_SERVER_URL): dynamic LAN IP + port 8000
        with patch.dict(os.environ, {"PORT": "8000", "PUBLIC_SERVER_URL": "", "SERVER_URL": ""}, clear=False):
            with patch.object(sys, "argv", ["main.py"]):
                with patch.object(main, "get_local_ip", return_value="192.168.1.50"):
                    cfg = main.get_server_config()
                    self.assertEqual(cfg["server_url"], "http://192.168.1.50:8000")
                    self.assertEqual(cfg["websocket_url"], "ws://192.168.1.50:8000/ws")

        # Production server (PORT=9015 + PUBLIC_SERVER_URL): exact configured server URL
        with patch.dict(
            os.environ,
            {"PORT": "9015", "PUBLIC_SERVER_URL": "http://122.179.131.232:9015/"},
            clear=False,
        ):
            with patch.object(sys, "argv", ["main.py"]):
                cfg = main.get_server_config()
                self.assertEqual(cfg["server_url"], "http://122.179.131.232:9015")
                self.assertEqual(cfg["websocket_url"], "ws://122.179.131.232:9015/ws")

        # Server with PORT=9015 and empty PUBLIC_SERVER_URL preserves server_config.json
        with patch.dict(os.environ, {"PORT": "9015", "PUBLIC_SERVER_URL": "", "SERVER_URL": ""}, clear=False):
            with patch.object(sys, "argv", ["main.py"]):
                cfg = main.get_server_config()
                self.assertEqual(cfg["server_url"], "http://122.179.131.232:9015")

    def test_discover_endpoint_and_udp_round_trip(self):
        fake_req = SimpleNamespace(url=SimpleNamespace(port=8000))
        with patch.dict(os.environ, {"PORT": "8000", "PUBLIC_SERVER_URL": ""}, clear=False):
            payload = main.discover_server(fake_req)
            self.assertEqual(payload["service"], "ocr_to_excel")
            self.assertEqual(payload["port"], 8000)

        main.stop_lan_discovery_responder()
        bound_port = main.start_lan_discovery_responder(udp_port=0)
        self.assertIsNotNone(bound_port)
        try:
            with patch.dict(os.environ, {"PORT": "9015"}, clear=False):
                with patch.object(sys, "argv", ["main.py"]):
                    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    client.settimeout(2.0)
                    try:
                        client.sendto(main.DISCOVERY_MAGIC.encode("utf-8"), ("127.0.0.1", bound_port))
                        data, _ = client.recvfrom(2048)
                    finally:
                        client.close()
            decoded = json.loads(data.decode("utf-8"))
            self.assertEqual(decoded["service"], "ocr_to_excel")
            self.assertEqual(decoded["port"], 9015)
        finally:
            main.stop_lan_discovery_responder()


if __name__ == "__main__":
    unittest.main()
