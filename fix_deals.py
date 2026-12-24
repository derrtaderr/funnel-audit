#!/usr/bin/env python3
"""fix_deals: attach the people the leak report found to the Salesforce deal they belong on.

Standard library only. Unlike funnel_audit.py, this script connects to Salesforce.
"""
import json
import os
import re
import urllib.parse
import urllib.request

API = "68.0"
TIMEOUT = 60  # seconds to wait for one answer
LOCAL = ("127.0.0.1", "localhost", "::1")


class SalesforceError(Exception):
    """Something Salesforce, or the connection to it, would not do. The text is ready to show a person."""


class Salesforce:
    def __init__(self, url, token):
        self.url, self._token = url, token
        self._open = urllib.request.build_opener().open

    def _send(self, method, path, body=None, headers=None):
        req = urllib.request.Request(self.url + path, data=body, method=method,
                                     headers={"Authorization": f"Bearer {self._token}", **(headers or {})})
        with self._open(req, timeout=TIMEOUT) as r:
            return r.read()

    def query(self, soql):
        """Every row of a query, across all its pages."""
        path = f"/services/data/v{API}/query?" + urllib.parse.urlencode({"q": soql})
        while path:
            page = json.loads(self._send("GET", path))
            yield from page["records"]
            path = page.get("nextRecordsUrl")


def connect():
    """Read the address and the token from the environment."""
    url = os.environ.get("SF_INSTANCE_URL", "").strip().rstrip("/")
    token = os.environ.get("SF_ACCESS_TOKEN", "").strip()
    if not url:
        raise SalesforceError("Set SF_INSTANCE_URL to your Salesforce address, like https://yourcompany.my.salesforce.com")
    if not token:
        raise SalesforceError("Set SF_ACCESS_TOKEN to a Salesforce access token.")
    if re.search(r"[^\x21-\x7e]", token):
        raise SalesforceError("SF_ACCESS_TOKEN has a space or line break inside it. Copy it again.")
    p = urllib.parse.urlsplit(url)
    if p.scheme != "https" and not (p.scheme == "http" and p.hostname in LOCAL):
        raise SalesforceError("SF_INSTANCE_URL has to start with https://, so your token is never sent in the clear.")
    if not p.hostname or p.username or p.path or p.query or p.fragment:
        raise SalesforceError("SF_INSTANCE_URL should be only the address, like https://yourcompany.my.salesforce.com")
    if p.hostname.endswith(".lightning.force.com"):
        raise SalesforceError("SF_INSTANCE_URL is the browser address. Use the one that ends in my.salesforce.com")
    return Salesforce(url, token)
