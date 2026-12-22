"""Host registry (hosts.yaml): per host, its allowed sandboxes and the SHA-256 of its report key.
Keys themselves never live in the repo; only their hashes do."""
import hashlib
import hmac
from pathlib import Path

import yaml

from . import config


def key_hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


class Hosts:
    def __init__(self, path=None, data=None):
        self.path = Path(path or config.HOSTS_FILE)
        self.hosts = (data or {}).get("hosts") if data is not None else None

    def load(self):
        if self.hosts is None:
            self.hosts = (yaml.safe_load(self.path.read_text()) or {}).get("hosts") or {}
        return self

    def by_key(self, key):
        if not key:
            return None
        h = key_hash(key)
        for name, info in self.load().hosts.items():
            if info.get("key_sha256") and hmac.compare_digest(h, info["key_sha256"]):
                return name
        return None

    def get(self, name):
        return self.load().hosts.get(name)
