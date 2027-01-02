# Copyright (c) 2026, Zeetech Soft Solution and Contributors
# See license.txt
"""Tests for the free month started in the chat (noviz_ai.free_month).

Run with `bench --site <site> run-tests --module noviz_ai.tests.test_free_month`.

Nothing is sent: the relay's answers are given here. While the relay is asked,
the site shows the hash of the code that was sent, and nothing before or after.
"""
import hashlib
import unittest
from types import SimpleNamespace
from unittest import mock

import frappe

from noviz_ai import free_month


class _Settings(SimpleNamespace):
	def get_password(self, field, raise_exception=True):
		return self.key

	def save(self):
		self.saved = True


def _settings(key=None, url=None):
	return _Settings(relay_base_url=url, key=key, api_key=None, flags=SimpleNamespace(), saved=False)


def _reply(status, body):
	return SimpleNamespace(ok=status < 400, status_code=status, json=lambda: body)


class TestFreeMonth(unittest.TestCase):
	def _start(self, settings, answer, allowed=True):
		self.sent = {}

		def post(url, json, timeout):
			self.sent = {"url": url, "json": json, "shown": free_month.proof()}
			return answer

		with mock.patch.object(free_month.frappe, "get_single", return_value=settings), mock.patch.object(
			free_month.frappe, "has_permission", side_effect=None if allowed else frappe.PermissionError
		), mock.patch.object(free_month.requests, "post", side_effect=post):
			return free_month.start(" Shop ", "ann@shop.com", "https://erp.shop.com")

	def test_the_key_is_kept_and_the_site_shows_the_hash_only_meanwhile(self):
		settings = _settings()
		self.assertIsNone(free_month.proof())
		out = self._start(settings, _reply(201, {"api_key": "tnt_x", "free_until": "2027-02-01"}))
		self.assertEqual(out, {"free_until": "2027-02-01"})
		self.assertEqual((settings.api_key, settings.saved, settings.relay_base_url), ("tnt_x", True, free_month.DEFAULT_RELAY_URL))
		self.assertEqual(self.sent["url"], free_month.DEFAULT_RELAY_URL + "/free-month/register")
		self.assertEqual(self.sent["json"]["company_name"], "Shop")
		self.assertEqual(self.sent["shown"], hashlib.sha256(self.sent["json"]["code"].encode()).hexdigest())
		self.assertIsNone(free_month.proof())

	def test_a_refusal_shows_the_relays_words_and_saves_nothing(self):
		settings = _settings()
		with self.assertRaisesRegex(frappe.ValidationError, "already registered"):
			self._start(settings, _reply(409, {"error": "This ERPNext site is already registered with Noviz AI."}))
		self.assertFalse(settings.saved)
		self.assertIsNone(free_month.proof())

	def test_a_site_with_a_key_asks_nothing(self):
		with self.assertRaises(frappe.ValidationError):
			self._start(_settings(key="tnt_old"), _reply(201, {}))
		self.assertEqual(self.sent, {})

	def test_only_an_administrator_of_noviz_ai_may_start_it(self):
		with self.assertRaises(frappe.PermissionError):
			self._start(_settings(), _reply(201, {}), allowed=False)
		self.assertEqual(self.sent, {})
