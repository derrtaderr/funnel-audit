import os
import unittest
from unittest import mock

import fix_deals as fd
from fix_case import FixCase


class SettingsTests(unittest.TestCase):
    def connect(self, url, token="t0ken"):
        with mock.patch.dict(os.environ, {"SF_INSTANCE_URL": url, "SF_ACCESS_TOKEN": token}):
            return fd.connect()

    def refused(self, *a):
        with self.assertRaises(fd.SalesforceError) as c:
            self.connect(*a)
        return str(c.exception)

    def test_missing_settings_are_named(self):
        self.assertIn("SF_INSTANCE_URL", self.refused(""))
        self.assertIn("SF_ACCESS_TOKEN", self.refused("https://x.my.salesforce.com", " "))

    def test_trailing_slash_is_fine(self):
        self.assertEqual(self.connect("https://x.my.salesforce.com/").url, "https://x.my.salesforce.com")

    def test_the_token_is_never_sent_in_the_clear(self):
        self.assertIn("https", self.refused("http://x.my.salesforce.com"))
        self.assertIn("https", self.refused("http://localhost.evil.com"))

    def test_the_browser_address_is_not_the_api_address(self):
        self.assertIn("my.salesforce.com", self.refused("https://x.lightning.force.com"))

    def test_an_address_with_more_than_a_host_is_refused(self):
        for url in ("https://x.my.salesforce.com/home", "https://user:pw@x.my.salesforce.com", "https://", "x.my.salesforce.com"):
            self.refused(url)

    def test_a_token_with_a_line_break_is_refused_without_showing_it(self):
        self.assertNotIn("abc", self.refused("https://x.my.salesforce.com", "abc\r\nX-Evil: 1"))


class QueryTests(FixCase):
    def test_reads_every_page(self):
        self.fake.page_size = 2
        for i in range(5):
            self.org.add("Account", Name=f"N{i}")
        rows = fd.connect().query("SELECT Name FROM Account ORDER BY Name")
        self.assertEqual([r["Name"] for r in rows], ["N0", "N1", "N2", "N3", "N4"])


if __name__ == "__main__":
    unittest.main()
