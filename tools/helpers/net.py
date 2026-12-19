# Copyright 2023 Maximilian Wende
# SPDX-License-Identifier: GPL-3.0-or-later

import tools.helpers.lxc
import tools.helpers.run
import logging
from contextlib import suppress
from pathlib import Path
from shutil import which

def adb_connect(args):
    """
    Creates an android debugging connection from the host system to the
    Waydroid device, if ADB is found on the host system and the device
    has booted.
    """
    # Check if adb exists on the system.
    if not which("adb"):
        raise RuntimeError("Could not find adb")

    # Start and 'warm up' the adb server
    tools.helpers.run.user(args, ["adb", "start-server"])

    ip = get_device_ip_address(args)
    if not ip:
        raise RuntimeError("Unknown container IP address. Is Waydroid running?")

    tools.helpers.run.user(args, ["adb", "connect", ip])
    logging.info("Established ADB connection to Waydroid device at {}.".format(ip))

def adb_disconnect(args):
    if not which("adb"):
        raise RuntimeError("Could not find adb")

    ip = get_device_ip_address(args)
    if not ip:
        raise RuntimeError("Unknown container IP address. Was Waydroid ever running?")

    tools.helpers.run.user(args, ["adb", "disconnect", ip])

def get_device_ip_address(args):
    # The IP address is queried from the DHCP lease file.
    mac = args.instance.mac
    if not args.instance.named:
        mac = tools.helpers.lxc.config_value(
            Path(args.work, "lxc", "waydroid", "config"),
            ("lxc.network.hwaddr", "lxc.net.0.hwaddr"),
            mac,
        ).lower()
    with suppress(OSError):
        with open("/var/lib/misc/dnsmasq.waydroid0.leases") as f:
            for line in f:
                fields = line.split()
                if len(fields) >= 3 and fields[1].lower() == mac:
                    return fields[2]
    return None
