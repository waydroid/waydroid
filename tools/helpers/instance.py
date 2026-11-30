# SPDX-License-Identifier: GPL-3.0-or-later

from contextlib import contextmanager, suppress
import fcntl
import json
import logging
import os
from pathlib import Path
import pwd
import shutil

import dbus

import tools.config
from tools.config.instance import Instance
from tools import helpers

BINDER_NODES = ("binder", "vndbinder", "hwbinder")


def legacy_data_bind(work):
    path = Path(work, "lxc", "waydroid", "config")
    with suppress(OSError):
        return b"config_session" not in path.read_bytes()
    return False


def is_active(instance, work):
    if helpers.lxc.container_state(work, instance) != "STOPPED":
        return True
    dirs = ("rootfs", "binderfs") if instance.named else ("rootfs",)
    return any(helpers.mount.umount_all_list(str(Path(work, d))) for d in dirs)


@contextmanager
def image_lock(exclusive):
    base = Path(tools.config.defaults["work"])
    base.mkdir(mode=0o755, exist_ok=True)
    fd = os.open(base / ".images.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Stop named sessions before maintaining Waydroid images, or wait for maintenance to finish")
        if exclusive:
            for instance in registered_instances():
                if is_active(instance, instance.workdir(tools.config.defaults["work"])):
                    raise RuntimeError(f"Stop {instance.name} first: waydroid instance {instance.name} session stop")
        yield
    finally:
        os.close(fd)


def detach_binderfs(args, binderfs):
    # Lazy unmount: desktop Binder clients close their FDs after Stop replies.
    if helpers.mount.ismount(str(binderfs)):
        helpers.run.user(args, ["umount", "-l", str(binderfs)])


def mount_binderfs(args, binderfs, resources):
    binderfs.mkdir(exist_ok=True)
    if not helpers.drivers.isBinderfsLoaded(args):
        helpers.run.user(args, ["modprobe", "binder_linux"])
    helpers.run.user(args, ["mount", "-t", "binder", "binder", str(binderfs)])
    resources.callback(detach_binderfs, args, binderfs)
    helpers.drivers.allocBinderNodes(args, BINDER_NODES, str(binderfs / "binder-control"))
    for name in BINDER_NODES:
        (binderfs / name).chmod(0o666)


def init_config(args, *, rebuild_base=False):
    work = Path(args.work)
    cfg = tools.config.load(args)
    settings = cfg["waydroid"]
    devices = {name: str(work / "binderfs" / name) for name in BINDER_NODES}
    if any(settings.get(key) != path for key, path in devices.items()):
        if not Path(args.config).exists():
            installed = tools.config.load(args, Path(tools.config.defaults["work"], "waydroid.cfg"))["waydroid"]
            image_keys = ("arch", "images_path", "vendor_type", "system_ota", "vendor_ota", "system_datetime", "vendor_datetime")
            settings.update({key: installed[key] for key in image_keys if key in installed})
        settings.update(devices)
        tools.config.save(args, cfg)

    if rebuild_base or not (work / "waydroid_base.prop").exists():
        logging.info("Generating %s/waydroid_base.prop from %s", work, args.config)
        helpers.lxc.make_base_props(args)
    return cfg


def _work(instance):
    if not instance.named:
        raise ValueError("The default Android is managed by waydroid init")
    return Path(instance.workdir(tools.config.defaults["work"]))


def _read_registration(work):
    if work.is_symlink() or not work.is_dir():
        raise FileNotFoundError(work)
    record_file = work / "instance.json"
    try:
        record = json.loads(record_file.read_text())
    except FileNotFoundError:
        raise ValueError(f"Existing directory is not a registered instance: {work}") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid instance registration in {record_file}: {exc}") from exc
    if not isinstance(record, dict) or type(record.get("uid")) is not int or not isinstance(record.get("data"), str):
        raise ValueError(f"Invalid instance registration: {work}")
    prefix = Path(tools.config.defaults["work"]).name + "."
    instance = Instance(work.name[len(prefix):], record["uid"])
    if not instance.named or not Path(record["data"]).is_absolute():
        raise ValueError(f"Invalid data directory in {work}")
    return instance, record


def _owned_record(instance):
    registered_instance, record = _read_registration(_work(instance))
    if registered_instance != instance:
        raise PermissionError("This instance name belongs to another user")
    return record


def owner_uid(name):
    work = Path(f"{tools.config.defaults['work']}.{name}")
    try:
        registered_instance, _ = _read_registration(work)
    except FileNotFoundError:
        return None
    return registered_instance.uid


def registered(instance):
    try:
        _owned_record(instance)
    except FileNotFoundError:
        return False
    return True


def registered_instances():
    base = Path(tools.config.defaults["work"])
    prefix = base.name + "."
    for work in base.parent.iterdir():
        if not work.name.startswith(prefix) or work.is_symlink() or not work.is_dir():
            continue
        if not (work / "instance.json").exists():
            continue
        try:
            instance, _ = _read_registration(work)
        except (OSError, ValueError) as exc:
            logging.warning("Skipping instance registration %s: %s", work, exc)
            continue
        yield instance


def _user_data_home(uid):
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg and os.path.isabs(xdg):
        return xdg
    return os.path.join(pwd.getpwuid(uid).pw_dir, ".local", "share")


def create(args, data_home=None):
    instance = args.instance
    work = _work(instance)
    data = Path(instance.data_path(_user_data_home(instance.uid) if data_home is None else data_home))
    if not data.is_absolute():
        raise ValueError("XDG_DATA_HOME must be absolute")
    try:
        work.mkdir(mode=0o755)
    except FileExistsError:
        raise FileExistsError(f"Instance already exists: {instance.name}") from None

    created_dirs = []
    try:
        work.chmod(0o755)
        gid = pwd.getpwuid(instance.uid).pw_gid
        cur = data
        missing = []
        while not cur.exists():
            missing.append(cur)
            if cur.parent == cur:
                break
            cur = cur.parent
        for path in reversed(missing):
            path.mkdir(mode=0o700)
            if os.geteuid() == 0:
                os.chown(path, instance.uid, gid)
            created_dirs.append(path)
        init_config(args)
        record_file = work / "instance.json"
        record_file.write_text(json.dumps({"uid": instance.uid, "data": str(data)}))
        record_file.chmod(0o600)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        for path in reversed(created_dirs):
            with suppress(OSError):
                path.rmdir()
        raise


def prepare(args, session, resources):
    record = _owned_record(args.instance)
    data = Path(record["data"])
    if not data.is_dir():
        raise FileNotFoundError(f"Android data directory not found: {data}")
    cfg = init_config(args)
    args.vendor_type = cfg["waydroid"]["vendor_type"]
    if args.vendor_type != "MAINLINE":
        raise RuntimeError("Secondary instances currently require MAINLINE vendor images")

    mount_binderfs(args, Path(args.work) / "binderfs", resources)
    helpers.drivers.loadBinderNodes(args)
    helpers.lxc.set_lxc_config(args)

    session["waydroid_data"] = str(data)
    session["waydroid_user_state"] = str(data.parent)


def remove(args, instance):
    work = _work(instance)
    with image_lock(exclusive=False):
        record = _owned_record(instance)
        with suppress(dbus.DBusException):
            if helpers.ipc.DBusContainerService(instance=instance).GetSession():
                raise RuntimeError("Stop the instance before removing its data")
        data = Path(record["data"])
        if is_active(instance, work) or helpers.mount.umount_all_list(str(data)):
            raise RuntimeError("Stop the instance before removing its data")
        if data.exists():
            shutil.rmtree(data)
            with suppress(OSError):
                data.parent.rmdir()
        shutil.rmtree(work)
