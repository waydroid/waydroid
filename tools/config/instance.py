# SPDX-License-Identifier: GPL-3.0-or-later

import hashlib
import os
import re
from dataclasses import dataclass


RESERVED_INSTANCE_NAMES = frozenset({"list", "create", "remove"})


def instance_name(value):
    if value in RESERVED_INSTANCE_NAMES:
        raise ValueError(f"reserved instance name: {value}")
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", value):
        raise ValueError("use 1–32 lowercase letters, digits or hyphens, starting with a letter")
    return value


@dataclass(frozen=True)
class Instance:
    name: str
    uid: int

    def __post_init__(self):
        instance_name(self.name)
        if not 0 <= self.uid < 2**32 - 1:
            raise ValueError("Invalid instance owner")
        if self.name == "default":
            object.__setattr__(self, "uid", 0)

    @property
    def named(self):
        return self.name != "default"

    @property
    def lxc_name(self):
        return f"waydroid-{self.uid}-{self.name}" if self.named else "waydroid"

    @property
    def mac(self):
        if not self.named:
            return "00:16:3e:f9:d3:03"
        digest = hashlib.sha256(self.lxc_name.encode()).digest()
        return "02:" + ":".join(f"{b:02x}" for b in digest[:5])

    @property
    def bus_suffix(self):
        return f".i{self.name.replace('-', '_')}" if self.named else ""

    @property
    def session_bus(self):
        return "id.waydro.Session" + self.bus_suffix

    @property
    def object_path(self):
        root = "/ContainerManager"
        return f"{root}/u{self.uid}/{self.name.replace('-', '_')}" if self.named else root

    @classmethod
    def from_path(cls, path, caller):
        if path == "/":
            return cls("default", 0)
        match = re.fullmatch(r"/u(0|[1-9][0-9]*)/([a-z][a-z0-9_]{0,31})", path)
        if not match or match[2] == "default":
            raise ValueError("Unknown session object")
        owner = int(match[1])
        if caller not in (owner, 0):
            raise PermissionError("This instance belongs to another user")
        return cls(match[2].replace("_", "-"), owner)

    def workdir(self, root):
        return f"{root}.{self.name}" if self.named else root

    @property
    def user_directory(self):
        return self.workdir("waydroid")

    def data_path(self, data_home):
        return os.path.join(data_home, self.user_directory, "data")
