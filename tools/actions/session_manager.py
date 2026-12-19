# Copyright 2021 Erfan Abdi
# SPDX-License-Identifier: GPL-3.0-or-later
from contextlib import ExitStack
import logging
import os
import signal
import sys
import tools.config
import tools.helpers.ipc
from tools import services
import dbus
import dbus.service
import dbus.exceptions
from gi.repository import GLib
import copy

class DbusSessionManager(dbus.service.Object):
    def __init__(self, looper, bus, object_path, args):
        self.args = args
        self.looper = looper
        dbus.service.Object.__init__(self, bus, object_path)

    @dbus.service.method("id.waydro.SessionManager", in_signature='', out_signature='')
    def Stop(self):
        stop_container(self.args, quit_session=False)
        self.looper.quit()

def handle_disconnect(args, looper):
    looper.quit()
    stop_container(args, quit_session=False)

def service(args, looper, session, unlocked_cb):
    bus = dbus.SessionBus()
    bus.set_exit_on_disconnect(False)
    bus.add_signal_receiver(lambda: handle_disconnect(args, looper),
                            signal_name='Disconnected',
                            dbus_interface='org.freedesktop.DBus.Local')
    with ExitStack() as resources:
        session_manager = DbusSessionManager(looper, bus, '/SessionManager', args)
        resources.callback(session_manager.remove_from_connection)
        bus_name = dbus.service.BusName(args.instance.session_bus, bus, do_not_queue=True)
        resources.callback(bus_name.get_name)
        services.user_manager.start(args, session, unlocked_cb, resources)
        services.clipboard_manager.start(args, resources)
        if not args.instance.named:
            services.notification_manager.start(args, session, resources)
        looper.run()

def start(args, unlocked_cb=None, background=True):
    if dbus.SessionBus().name_has_owner(args.instance.session_bus):
        logging.error("Session is already running")
        if unlocked_cb:
            unlocked_cb()
        return

    session = copy.copy(tools.config.session_defaults)

    # TODO: also support WAYLAND_SOCKET?
    wayland_display = session["wayland_display"]
    if wayland_display == "None" or not wayland_display:
        logging.warning('WAYLAND_DISPLAY is not set, defaulting to "wayland-0"')
        wayland_display = session["wayland_display"] = "wayland-0"

    if os.path.isabs(wayland_display):
        wayland_socket_path = wayland_display
    else:
        xdg_runtime_dir = session["xdg_runtime_dir"]
        if xdg_runtime_dir == "None" or not xdg_runtime_dir:
            logging.error("XDG_RUNTIME_DIR is not set; please don't start a Waydroid session with 'sudo'!")
            sys.exit(1)
        wayland_socket_path = os.path.join(xdg_runtime_dir, wayland_display)
    if not os.path.exists(wayland_socket_path):
        logging.error(f"Wayland socket '{wayland_socket_path}' doesn't exist; are you running a Wayland compositor?")
        sys.exit(1)

    if not args.instance.named:
        waydroid_data = session["waydroid_data"]
        if not os.path.isdir(waydroid_data):
            os.makedirs(waydroid_data)
    else:
        session["waydroid_data"] = args.instance.data_path(session["xdg_data_home"])
        session["waydroid_user_state"] = os.path.dirname(session["waydroid_data"])

    dpi = tools.helpers.props.host_get(args, "ro.sf.lcd_density")
    if dpi == "":
        dpi = os.getenv("GRID_UNIT_PX")
        if dpi is not None:
            dpi = str(int(dpi) * 20)
        else:
            dpi = "0"
    session["lcd_density"] = dpi

    session["background_start"] = "true" if background else "false"

    mainloop = GLib.MainLoop()

    def sigint_handler(data):
        mainloop.quit()
        stop_container(args, quit_session=False)
        return GLib.SOURCE_REMOVE

    def sigusr_handler(data):
        mainloop.quit()
        return GLib.SOURCE_REMOVE

    GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGHUP, sigint_handler, None)
    GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGINT, sigint_handler, None)
    GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGTERM, sigint_handler, None)
    GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGUSR1, sigusr_handler, None)
    try:
        tools.helpers.ipc.DBusContainerService(instance=args.instance).Start(session, timeout=120)
    except dbus.DBusException as e:
        logging.debug(e)
        if e.get_dbus_name().startswith("org.freedesktop.DBus.Python"):
            logging.error(e.get_dbus_message().splitlines()[-1])
        else:
            logging.error("WayDroid container is not listening")
        sys.exit(0)

    service(args, mainloop, session, unlocked_cb)

def stop(args):
    try:
        tools.helpers.ipc.DBusSessionService(instance=args.instance).Stop()
    except dbus.DBusException:
        stop_container(args, quit_session=True)

def stop_container(args, quit_session):
    try:
        tools.helpers.ipc.DBusContainerService(instance=args.instance).Stop(quit_session)
    except dbus.DBusException:
        pass
