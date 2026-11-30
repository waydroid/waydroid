# SPDX-License-Identifier: GPL-3.0-or-later
import logging
from gi.repository import GLib
from tools import helpers


def publish(args, interface, name, dispatch, resources, *, stopping=lambda: False, retry_initial=False):
    manager = helpers.drivers.service_manager(args)

    def handle(req, code, flags):
        if response is None or stopping():
            return None, -1
        logging.debug("%s: Received transaction: %s", name, code)
        return dispatch(req.init_reader(), code, response.new_reply())

    response = manager.new_local_object(interface, handle)
    if response is None:
        raise RuntimeError(f"{args.instance.lxc_name}: cannot create local {name} Binder object")

    def release_objects():
        nonlocal response, manager
        # Let the LocalObject destructor unref; gbinder-python 1.3.1 drop()
        # double-unrefs without clearing its pointer.
        response = None
        manager = None

    resources.callback(release_objects)
    retry_source = None
    attempts = 0

    def register():
        if manager.is_present():
            status = manager.add_service_sync(name, response)
            if status:
                raise RuntimeError(f"{args.instance.lxc_name}: cannot register {name} (status {status})")

    def retry():
        nonlocal retry_source, attempts
        if response is not None and not stopping():
            try:
                register()
            except Exception:
                attempts += 1
                if attempts < 30:
                    return GLib.SOURCE_CONTINUE
                logging.exception("Registration retries exhausted for %s on %s", name, args.instance.lxc_name)
        retry_source = None
        return GLib.SOURCE_REMOVE

    def binder_presence():
        nonlocal retry_source, attempts
        if response is None or retry_source is not None or stopping():
            return
        try:
            register()
        except Exception:
            logging.exception("Retrying registration of %s on %s", name, args.instance.lxc_name)
            attempts = 0
            retry_source = GLib.timeout_add_seconds(2, retry)

    def cancel_retry():
        nonlocal retry_source
        if retry_source is not None:
            GLib.source_remove(retry_source)
            retry_source = None

    handler = manager.add_presence_handler(binder_presence)
    if not handler:
        raise RuntimeError(f"{args.instance.lxc_name}: cannot watch Binder service manager presence")
    resources.callback(manager.remove_handler, handler)
    resources.callback(cancel_retry)
    if retry_initial:
        binder_presence()
    else:
        register()
