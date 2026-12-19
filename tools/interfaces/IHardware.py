import logging
from tools.interfaces import binder_service


INTERFACE = "lineageos.waydroid.IHardware"
SERVICE_NAME = "waydroidhardware"

TRANSACTION_enableNFC = 1
TRANSACTION_enableBluetooth = 2
TRANSACTION_suspend = 3
TRANSACTION_reboot = 4
TRANSACTION_upgrade = 5
TRANSACTION_upgrade2 = 6
TRANSACTION_shutdownRequest = 7

def add_service(args, enableNFC, enableBluetooth, suspend, reboot, upgrade, shutdownRequest, *, resources, stopping):
    def response_handler(reader, code, local_response):
        if code == TRANSACTION_enableNFC:
            status, arg1 = reader.read_int32()
            ret = enableNFC(arg1 != 0)
            local_response.append_int32(0)
            local_response.append_int32(ret)
        elif code == TRANSACTION_enableBluetooth:
            status, arg1 = reader.read_int32()
            ret = enableBluetooth(arg1 != 0)
            local_response.append_int32(0)
            local_response.append_int32(ret)
        elif code == TRANSACTION_suspend:
            suspend()
            local_response.append_int32(0)
        elif code == TRANSACTION_reboot:
            reboot()
            local_response.append_int32(0)
        elif code in (TRANSACTION_upgrade, TRANSACTION_upgrade2):
            read_time = reader.read_int64 if code == TRANSACTION_upgrade2 else reader.read_int32
            system_zip = reader.read_string16()
            _, system_time = read_time()
            vendor_zip = reader.read_string16()
            _, vendor_time = read_time()
            try:
                upgrade(system_zip, system_time, vendor_zip, vendor_time)
            except Exception:
                logging.exception("Image update rejected or failed for %s", args.instance.lxc_name)
                return None, -1
            local_response.append_int32(0)
        elif code == TRANSACTION_shutdownRequest:
            arg1 = reader.read_string16()
            shutdownRequest(arg1)
            local_response.append_int32(0)
        else:
            return local_response, -99999 # Some error unknown to binder to force a RemoteException

        return local_response, 0

    binder_service.publish(args, INTERFACE, SERVICE_NAME, response_handler, resources, stopping=stopping)
