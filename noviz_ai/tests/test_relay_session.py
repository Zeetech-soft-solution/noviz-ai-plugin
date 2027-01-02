# Copyright (c) 2026, Zeetech Soft Solution and Contributors
# See license.txt
"""Tests for the kept connection to the relay (noviz_ai.api._relay_session).

Run with `bench --site <site> run-tests --module noviz_ai.tests.test_relay_session`.

One session per worker thread, kept between messages; a call is retried only
when the connection fails before anything was sent.
"""
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from noviz_ai import api


class TestRelaySession(unittest.TestCase):
	def test_one_session_per_thread_kept_between_messages(self):
		with api._relay_session() as first:
			pass
		with api._relay_session() as second:
			pass
		self.assertIs(first, second)

		other = {}

		def in_other_thread():
			with api._relay_session() as session:
				other["session"] = session

		t = threading.Thread(target=in_other_thread)
		t.start()
		t.join()
		self.assertIsNot(other["session"], first)

	def test_retried_only_when_nothing_was_sent(self):
		with api._relay_session() as session:
			retry = session.get_adapter("https://relay.example").max_retries
		self.assertEqual((retry.total, retry.connect, retry.read, retry.status), (1, 1, 0, 0))

	def test_an_idle_connection_is_not_used_again(self):
		callers = []

		class Relay(BaseHTTPRequestHandler):
			protocol_version = "HTTP/1.1"

			def do_POST(self):
				self.rfile.read(int(self.headers["Content-Length"]))
				callers.append(self.client_address[1])
				self.send_response(200)
				self.send_header("Content-Length", "2")
				self.end_headers()
				self.wfile.write(b"{}")

			def log_message(self, *args):
				pass

		server = ThreadingHTTPServer(("127.0.0.1", 0), Relay)
		server.daemon_threads = True
		threading.Thread(target=server.serve_forever, daemon=True).start()
		url = f"http://127.0.0.1:{server.server_port}/"
		try:
			with api._relay_session() as session:
				session.post(url, json={}, timeout=5)
				session.post(url, json={}, timeout=5)
				with mock.patch.object(api, "RELAY_CONNECTION_IDLE_SECONDS", 0):
					session.post(url, json={}, timeout=5)
		finally:
			server.shutdown()
			server.server_close()
		self.assertEqual(callers[0], callers[1])
		self.assertNotEqual(callers[1], callers[2])


if __name__ == "__main__":
	unittest.main()
