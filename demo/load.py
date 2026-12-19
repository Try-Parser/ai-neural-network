"""DEMO ONLY: run N concurrent exchanges from this member with its seeds (the hub's resource measurement)."""
import sys
import threading
import time

sys.path.insert(0, '/data/.local/share/peer-node/app')
from peernode import client, identity, node   # noqa: E402

member = node.Node(identity.default_folder())
count = int(sys.argv[1]) if len(sys.argv) > 1 else 2
results = [None] * count


def run(index):
    try:
        results[index] = client.ask(member)['contacted']
    except Exception as error:   # Report, never crash the measurement.
        results[index] = type(error).__name__


started = time.monotonic()
threads = [threading.Thread(target=run, args=(index,)) for index in range(count)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
print('exchanges', results, 'seconds %.2f' % (time.monotonic() - started))
