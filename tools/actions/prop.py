import tools.helpers.props
import tools.helpers.ipc


def get(args):
    with tools.helpers.ipc.running_session(args):
        value = tools.helpers.props.get(args, args.key)
        if value:
            print(value)


def set(args):
    with tools.helpers.ipc.running_session(args):
        tools.helpers.props.set(args, args.key, args.value)
