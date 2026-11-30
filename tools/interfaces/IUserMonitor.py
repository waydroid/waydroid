from tools.interfaces import binder_service


INTERFACE = "lineageos.waydroid.IUserMonitor"
SERVICE_NAME = "waydroidusermonitor"

TRANSACTION_userUnlocked = 1
TRANSACTION_packageStateChanged = 2

PACKAGE_ADDED = 0
PACKAGE_REMOVED = 1
PACKAGE_UPDATED = 2

def add_service(args, userUnlocked, packageStateChanged, *, resources):
    def response_handler(reader, code, local_response):
        if code == TRANSACTION_userUnlocked:
            status, arg1 = reader.read_int32()
            userUnlocked(arg1)
            local_response.append_int32(0)
        elif code == TRANSACTION_packageStateChanged:
            status, arg1 = reader.read_int32()
            arg2 = reader.read_string16()
            status, arg3 = reader.read_int32()
            packageStateChanged(arg1, arg2, arg3)
            local_response.append_int32(0)
        else:
            return local_response, -99999 # Some error unknown to binder to force a RemoteException

        return local_response, 0

    binder_service.publish(args, INTERFACE, SERVICE_NAME, response_handler, resources, retry_initial=True)
