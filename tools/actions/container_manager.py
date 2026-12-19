# Copyright 2021 Erfan Abdi
# SPDX-License-Identifier: GPL-3.0-or-later

import copy
import logging
import os
import glob
import signal
import subprocess
from contextlib import ExitStack, nullcontext, suppress
from pathlib import Path
from shutil import which

import dbus
import dbus.service
import dbus.exceptions
from gi.repository import GLib

import tools.config
from tools import actions, helpers, services
from tools.config.instance import Instance
from tools.helpers import instance as runtime


class DbusContainerManager(dbus.service.FallbackObject):
    def __init__(self, looper, bus, object_path, args):
        self.args = args
        self.sessions = {}
        self.host = HostResources()
        self.looper = looper
        super().__init__(bus, object_path)

    def target(self, path, sender, conn):
        info = dbus.Interface(conn.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus", False),
                              "org.freedesktop.DBus")
        uid = int(info.GetConnectionUnixUser(sender))
        return Instance.from_path(path, uid), uid, info

    def context(self, instance):
        args = copy.copy(self.args)
        args.cache = {}
        args.instance = instance
        args.work = instance.workdir(tools.config.defaults["work"])
        args.config = os.path.join(args.work, "waydroid.cfg")
        return args

    def owned_session(self, instance, uid):
        guest = self.sessions.get(instance)
        if guest and uid not in (0, int(guest.session["user_id"])):
            raise PermissionError("This session belongs to another user")
        return guest

    @helpers.logging.log_exceptions
    @dbus.service.method("id.waydro.ContainerManager", in_signature='a{ss}', out_signature='',
                         sender_keyword="sender", connection_keyword="conn", rel_path_keyword="path")
    def Start(self, session, sender, conn, path):
        instance, uid, info = self.target(path, sender, conn)
        if uid not in (0, int(session["user_id"])) or (instance.named and instance.uid != int(session["user_id"])):
            raise PermissionError("Cannot start a session on behalf of another user")
        if instance in self.sessions:
            raise RuntimeError(f"Already tracking a session for {instance.lxc_name}")
        if instance.named and not runtime.registered(instance):
            raise RuntimeError(f'Instance "{instance.name}" is not created, run "sudo waydroid instance create {instance.name}"')
        guest = GuestSession(self.context(instance), session, self.host, lambda: self.sessions.pop(instance, None))
        self.sessions[instance] = guest
        try:
            guest.watch(sender, uid, info, conn, lambda: self.sessions.get(instance) is guest and guest.stop(False))
        except BaseException:
            guest.close()
            raise
        guest.start()

    @helpers.logging.log_exceptions
    @dbus.service.method("id.waydro.ContainerManager", in_signature='b', out_signature='',
                         sender_keyword="sender", connection_keyword="conn", rel_path_keyword="path")
    def Stop(self, quit_session, sender, conn, path):
        instance, uid, _ = self.target(path, sender, conn)
        guest = self.owned_session(instance, uid)
        if guest:
            guest.stop(quit_session)
        elif instance.named and runtime.registered(instance) or not instance.named and uid == 0:
            stop(self.context(instance), self.host)

    @helpers.logging.log_exceptions
    @dbus.service.method("id.waydro.ContainerManager", in_signature='', out_signature='',
                         sender_keyword="sender", connection_keyword="conn", rel_path_keyword="path")
    def Freeze(self, sender, conn, path):
        instance, uid, _ = self.target(path, sender, conn)
        guest = self.owned_session(instance, uid)
        if guest:
            freeze(guest.args)

    @helpers.logging.log_exceptions
    @dbus.service.method("id.waydro.ContainerManager", in_signature='', out_signature='',
                         sender_keyword="sender", connection_keyword="conn", rel_path_keyword="path")
    def Unfreeze(self, sender, conn, path):
        instance, uid, _ = self.target(path, sender, conn)
        guest = self.owned_session(instance, uid)
        if guest:
            unfreeze(guest.args)

    @helpers.logging.log_exceptions
    @dbus.service.method("id.waydro.ContainerManager", in_signature='', out_signature='a{ss}',
                         sender_keyword="sender", connection_keyword="conn", rel_path_keyword="path")
    def GetSession(self, sender, conn, path):
        instance, _, _ = self.target(path, sender, conn)
        guest = self.sessions.get(instance)
        if not guest:
            return {}
        return dict(guest.session, state=helpers.lxc.status(guest.args))

    @dbus.service.method("id.waydro.ContainerManager", in_signature='', out_signature='a(ss)',
                         sender_keyword="sender", connection_keyword="conn")
    def ListInstances(self, sender, conn):
        _, uid, _ = self.target("/", sender, conn)
        named = ({i for i in runtime.registered_instances() if i.uid == uid}
                 | {i for i in self.sessions if i.named and i.uid == uid})
        instances = [Instance("default", 0), *sorted(named, key=lambda i: i.name)]
        result = []
        for inst in instances:
            work = inst.workdir(tools.config.defaults["work"])
            result.append((inst.name, helpers.lxc.container_state(work, inst)))
        return result

    def shutdown(self):
        for guest in list(self.sessions.values()):
            with suppress(Exception):
                guest.stop(True)
        self.looper.quit()


def set_permissions(args, perm_list=None, mode="777"):
    def chmod(path, mode):
        if os.path.exists(path):
            command = ["chmod", mode, "-R", path]
            tools.helpers.run.user(args, command, check=False)

    # Nodes list
    if not perm_list:
        perm_list = [
            "/dev/ashmem",

            # sw_sync for HWC
            "/dev/sw_sync",
            "/sys/kernel/debug/sync/sw_sync",

            # Media
            "/dev/Vcodec",
            "/dev/MTK_SMI",
            "/dev/mdp_sync",
            "/dev/mtk_cmdq",

            # Graphics
            "/dev/graphics",
            "/dev/pvr_sync",
            "/dev/ion",
        ]

        # DRM render nodes
        perm_list.extend(glob.glob("/dev/dri/renderD*"))
        # Framebuffers
        perm_list.extend(glob.glob("/dev/fb*"))
        # Videos
        perm_list.extend(glob.glob("/dev/video*"))
        # DMA-BUF Heaps
        perm_list.extend(glob.glob("/dev/dma_heap/*"))

    for path in perm_list:
        chmod(path, mode)


def start(args):
    mainloop = GLib.MainLoop()

    def sigint_handler(data):
        _container_manager.shutdown()
        return GLib.SOURCE_REMOVE

    GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGINT, sigint_handler, None)
    GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGTERM, sigint_handler, None)

    initializer = actions.initializer.DbusInitializer(mainloop, dbus.SystemBus(), '/Initializer', args)
    _container_manager = DbusContainerManager(mainloop, dbus.SystemBus(), '/ContainerManager', args)

    try:
        bus_name = dbus.service.BusName("id.waydro.Container", dbus.SystemBus(), do_not_queue=True)
    except dbus.exceptions.NameExistsException:
        logging.error("Container service is already running")
        return

    logging.debug("Serving %s", bus_name.get_name())
    mainloop.run()

    if initializer.worker_thread is not None:
        initializer.worker_thread.kill()
        initializer.worker_thread.join()


def prepare_default_drivers(args):
    cfg = tools.config.load(args)
    if cfg["waydroid"]["vendor_type"] == "MAINLINE":
        if helpers.drivers.probeBinderDriver(args) != 0:
            logging.error("Failed to load Binder driver")
        helpers.drivers.probeAshmemDriver(args)
    helpers.drivers.loadBinderNodes(args)
    set_permissions(args, [
        helpers.drivers.device_path(args.BINDER_DRIVER),
        helpers.drivers.device_path(args.VNDBINDER_DRIVER),
        helpers.drivers.device_path(args.HWBINDER_DRIVER),
    ], "666")


def bridge_name(args):
    if args.instance.named:
        return "waydroid0"
    return helpers.lxc.config_value(
        Path(args.work, "lxc", args.instance.lxc_name, "config"),
        ("lxc.net.0.link", "lxc.network.link"),
        "waydroid0",
    )


class HostResources:
    def __init__(self):
        self.users = set()
        self.network_users = set()

    def acquire(self, args, resources):
        if bridge_name(args) == "waydroid0":
            if not self.network_users:
                tools.helpers.run.user(args, [tools.config.tools_src + "/data/scripts/waydroid-net.sh", "start", "waydroid0"])
            self.network_users.add(args.instance)
            resources.callback(self.release_network, args)
        resources.callback(self.release_host, args)
        if not self.users:
            start_host(args)
        self.users.add(args.instance)

    def release_network(self, args):
        if not (self.network_users - {args.instance}):
            tools.helpers.run.user(args, [tools.config.tools_src + "/data/scripts/waydroid-net.sh", "stop", "waydroid0"], check=False)
        self.network_users.discard(args.instance)

    def release_host(self, args):
        if not (self.users - {args.instance}):
            stop_host(args)
        self.users.discard(args.instance)


def start_host(args):
    # Cgroup hacks
    if which("start"):
        command = ["start", "cgroup-lite"]
        tools.helpers.run.user(args, command, check=False)

    # Keep schedtune around in case nesting is supported
    if os.path.ismount("/sys/fs/cgroup/schedtune"):
        try:
            os.mkdir("/sys/fs/cgroup/schedtune/probe0")
            os.mkdir("/sys/fs/cgroup/schedtune/probe0/probe1")
        except OSError:
            command = ["umount", "-l", "/sys/fs/cgroup/schedtune"]
            tools.helpers.run.user(args, command, check=False)
        finally:
            if os.path.exists("/sys/fs/cgroup/schedtune/probe0/probe1"):
                os.rmdir("/sys/fs/cgroup/schedtune/probe0/probe1")
            if os.path.exists("/sys/fs/cgroup/schedtune/probe0"):
                os.rmdir("/sys/fs/cgroup/schedtune/probe0")

    #TODO: remove NFC hacks
    if which("stop"):
        command = ["stop", "nfcd"]
        tools.helpers.run.user(args, command, check=False)
    elif which("systemctl") and (tools.helpers.run.user(args, ["systemctl", "is-active", "-q", "nfcd"], check=False) == 0):
        command = ["systemctl", "stop", "nfcd"]
        tools.helpers.run.user(args, command, check=False)

    # Set permissions
    set_permissions(args)


def stop_host(args):
    if glob.glob("/sys/class/net/waydroid0/brif/*"):
        return
    #TODO: remove NFC hacks
    if which("start"):
        command = ["start", "nfcd"]
        tools.helpers.run.user(args, command, check=False)
    elif which("systemctl") and (tools.helpers.run.user(args, ["systemctl", "is-enabled", "-q", "nfcd"], check=False) == 0):
        command = ["systemctl", "start", "nfcd"]
        tools.helpers.run.user(args, command, check=False)


def stop_sensor(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def stop_lxc(args):
    if helpers.lxc.status(args) != "STOPPED":
        helpers.lxc.stop(args)
        helpers.lxc.wait_for_state(args, "STOPPED")


class GuestSession:
    def __init__(self, args, session, host, on_closed):
        self.args = args
        self.instance = args.instance
        self.session = dict(session)
        self.host = host
        self.on_closed = on_closed
        self.stopping = False
        self.closed = False
        self.lxc_started = False
        self.handles = ExitStack()
        self.resources = ExitStack()

    def watch(self, sender, uid, info, conn, disconnected):
        pid = int(self.session["pid"])
        if uid != 0 and int(info.GetConnectionUnixProcessID(sender)) != pid:
            raise PermissionError("Invalid session pid")
        if uid == int(self.session["user_id"]):
            watch = conn.watch_name_owner(sender, lambda live: None if live else disconnected())
            self.handles.callback(watch.cancel)

    def start(self):
        args, stack = self.args, self.resources
        try:
            with nullcontext() if self.instance.named else runtime.image_lock(False):
                if not actions.initializer.is_initialized(args):
                    raise RuntimeError("Waydroid is not initialized")
                logging.info("Starting %s", self.instance.lxc_name)
                if self.instance.named:
                    stack.enter_context(runtime.image_lock(False))
                    runtime.prepare(args, self.session, stack)
                else:
                    prepare_default_drivers(args)
                self.host.acquire(args, stack)
                if which("waydroid-sensord"):
                    proc = helpers.run.user(args, ["waydroid-sensord", helpers.drivers.device_path(args.HWBINDER_DRIVER)],
                                            output="background")
                    stack.callback(stop_sensor, proc)
                helpers.lxc.generate_session_lxc_config(args, self.session)
                if not self.instance.named and runtime.legacy_data_bind(args.work):
                    data_target = str(Path(args.work, "data"))
                    stack.callback(helpers.mount.umount_all, args, data_target)
                    helpers.mount.bind(args, self.session["waydroid_data"], data_target)
                cfg = tools.config.load(args)
                stack.callback(helpers.images.umount_rootfs, args)
                helpers.images.mount_rootfs(args, cfg["waydroid"]["images_path"], self.session)
                helpers.protocol.set_aidl_version(args)
                self.lxc_started = True
                helpers.lxc.start(args)
                services.hardware_manager.start(args, self.session, stack, stop_guest=self.stop,
                                                freeze_guest=lambda: freeze(args), stop_lxc=stop_lxc,
                                                stopping=lambda: self.stopping)
        except BaseException:
            self.stop(False)
            raise

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.handles.close()
        finally:
            self.on_closed()

    def stop(self, quit_desktop=True):
        if self.closed:
            return
        self.stopping = True
        try:
            if self.lxc_started:
                stop_lxc(self.args)
                self.lxc_started = False
            self.resources.close()
            if quit_desktop and self.session.get("pid"):
                with suppress(OSError):
                    os.kill(int(self.session["pid"]), signal.SIGUSR1)
        except Exception as exc:
            logging.debug("Error while stopping container: %s", exc)
        finally:
            self.close()


def stop(args, host=None):
    logging.info("Stopping %s", args.instance.lxc_name)
    try:
        stop_lxc(args)
        helpers.images.umount_rootfs(args)
        if not args.instance.named and runtime.legacy_data_bind(args.work):
            with suppress(Exception):
                helpers.mount.umount_all(args, str(Path(args.work, "data")))
        if args.instance.named:
            runtime.detach_binderfs(args, Path(args.work, "binderfs"))
        host = host or HostResources()
        host.release_host(args)
        if bridge_name(args) == "waydroid0":
            host.release_network(args)
    except Exception as exc:
        logging.debug("Error while stopping container: %s", exc)


def stop_for_maintenance(args):
    try:
        container = helpers.ipc.DBusContainerService()
        session = container.GetSession()
    except dbus.DBusException as exc:
        logging.debug(exc)
        if runtime.is_active(args.instance, args.work):
            logging.info("Stopping container")
            stop(args)
        return None, None
    if not session:
        return None, None
    logging.info("Stopping container")
    container.Stop(False, timeout=120)
    return container, session


def restart(args):
    status = helpers.lxc.status(args)
    if status == "RUNNING":
        stop_lxc(args)
        helpers.lxc.start(args)
    else:
        logging.error("WayDroid container is {}".format(status))


def freeze(args):
    status = helpers.lxc.status(args)
    if status == "RUNNING":
        helpers.lxc.freeze(args)
        helpers.lxc.wait_for_state(args, "FROZEN")
    else:
        logging.error("WayDroid container is {}".format(status))


def unfreeze(args):
    status = helpers.lxc.status(args)
    if status == "FROZEN":
        helpers.lxc.unfreeze(args)
        helpers.lxc.wait_for_state(args, "RUNNING")
    else:
        logging.error("WayDroid container is {}".format(status))
