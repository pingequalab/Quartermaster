"""Run the real scan worker with local fakes in a fresh, isolated interpreter."""

import json
from pathlib import Path
import socket
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from quartermaster.radio import managed_scan as ms
from tests.test_managed_scan import setup


def main(fd, trace_fd):
    with socket.socket(fileno=trace_fd) as trace:
        trace.settimeout(3)

        def emit(value):
            trace.sendall(json.dumps(value).encode() + b"\n")

        class Trace:
            def append(self, value):
                emit(value)

        lease, system, journal, helper, _ = setup()
        system.order = helper.order = Trace()
        request = helper.request

        def block_scan(command, **args):
            if command == "exclusive_scan":
                assert journal.rows[0]["scan_sent"] is True
                emit({"state": "scan-entered", "scan_sent": True})
                threading.Event().wait(10)
            return request(command, **args)

        helper.request = block_scan
        journal.close = lambda: None
        system.close = lambda: None
        ms.ac.Journal = lambda _: journal
        ms.ac.System = lambda: system
        ms.Lease = lambda *_: lease
        try:
            ms.worker(fd)
        finally:
            emit({"managed": system.props["Managed"], "journal": journal.rows})


if __name__ == "__main__":
    main(int(sys.argv[1]), int(sys.argv[2]))
