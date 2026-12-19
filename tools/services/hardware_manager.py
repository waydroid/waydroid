# Copyright 2021 Erfan Abdi
# SPDX-License-Identifier: GPL-3.0-or-later
import logging
from gi.repository import GLib
import tools.config
from tools.helpers.instance import image_lock
from tools import helpers
from tools.interfaces import IHardware

def start(args, session, resources, *, stop_guest, freeze_guest, stop_lxc, stopping):
    shutdown_source = None
    def enableNFC(enable):
        logging.debug("Function enableNFC not implemented")

    def enableBluetooth(enable):
        logging.debug("Function enableBluetooth not implemented")

    def suspend():
        cfg = tools.config.load(args)
        if cfg["waydroid"]["suspend_action"] == "stop":
            stop_guest()
        else:
            freeze_guest()

    def reboot():
        stop_lxc(args)
        helpers.lxc.start(args)

    def upgrade(system_zip, system_time, vendor_zip, vendor_time):
        if args.instance.named:
            raise PermissionError("Shared images must be upgraded from the default instance")
        with image_lock(exclusive=True):
            upgrade_images(system_zip, system_time, vendor_zip, vendor_time)

    def upgrade_images(system_zip, system_time, vendor_zip, vendor_time):
        stop_lxc(args)
        helpers.images.umount_rootfs(args)
        helpers.images.replace(args, system_zip, system_time,
                               vendor_zip, vendor_time)
        session["background_start"] = "false"
        helpers.images.mount_rootfs(args, tools.config.load(args)["waydroid"]["images_path"], session)
        helpers.protocol.set_aidl_version(args)
        helpers.lxc.start(args)

    def shutdownRequest(reason):
        nonlocal shutdown_source
        is_reboot = reason and reason.startswith("1")
        tries = 0

        def after_shutdown():
            nonlocal tries, shutdown_source
            if not stopping():
                try:
                    state = helpers.lxc.status(args)
                except RuntimeError:
                    state = "UNKNOWN"
                    if tries == 0:
                        logging.exception("Cannot observe shutdown of %s", args.instance.lxc_name)
                if state == "STOPPED":
                    shutdown_source = None
                    try:
                        if is_reboot:
                            helpers.lxc.start(args)
                        else:
                            stop_guest()
                    except Exception:
                        logging.exception("Failed to finish shutdown action for %s", args.instance.lxc_name)
                    return GLib.SOURCE_REMOVE
                tries += 1
                if tries < 30:
                    return GLib.SOURCE_CONTINUE
                logging.warning("%s did not confirm shutdown after 30 polls (last state %s)", args.instance.lxc_name, state)
            shutdown_source = None
            return GLib.SOURCE_REMOVE

        if not shutdown_source:
            shutdown_source = GLib.timeout_add_seconds(1, after_shutdown)

    def cancel_shutdown():
        nonlocal shutdown_source
        if shutdown_source is not None:
            GLib.source_remove(shutdown_source)
            shutdown_source = None

    resources.callback(cancel_shutdown)
    IHardware.add_service(args, enableNFC, enableBluetooth, suspend, reboot, upgrade, shutdownRequest,
                          resources=resources, stopping=stopping)
