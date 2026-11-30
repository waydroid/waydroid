# Copyright 2022 Alessandro Astone
# SPDX-License-Identifier: GPL-3.0-or-later

from contextlib import contextmanager
import dbus

UNAVAILABLE = ("org.freedesktop.DBus.Error.NameHasNoOwner", "org.freedesktop.DBus.Error.ServiceUnknown")

def DBusContainerService(object_path="/ContainerManager", intf="id.waydro.ContainerManager", *, instance=None):
    if instance is not None:
        object_path = instance.object_path
    return dbus.Interface(dbus.SystemBus().get_object("id.waydro.Container", object_path), intf)

def DBusSessionService(object_path="/SessionManager", intf="id.waydro.SessionManager", *, instance=None):
    return dbus.Interface(dbus.SessionBus().get_object(instance.session_bus if instance else "id.waydro.Session", object_path), intf)


class SessionStoppedError(RuntimeError):
    pass


@contextmanager
def running_session(args):
    try:
        container = DBusContainerService(instance=args.instance)
        session = container.GetSession()
    except dbus.DBusException:
        raise SessionStoppedError("WayDroid session is stopped") from None
    if not session:
        raise SessionStoppedError("WayDroid session is stopped")
    was_frozen = session["state"] == "FROZEN"
    if was_frozen:
        container.Unfreeze()
    try:
        yield session
    finally:
        if was_frozen:
            container.Freeze()
