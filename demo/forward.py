"""DEMO ONLY: relay this container's own address:PORT to the status page on 127.0.0.1:PORT (Host kept as sent)."""
import socket
import sys
import threading

PORT = int(sys.argv[1])


def pipe(source, target):
    try:
        while (data := source.recv(65536)):
            target.sendall(data)
    except OSError:
        pass
    finally:
        for end in (source, target):   # shutdown sends the close at once, even while the other thread reads.
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            end.close()


listener = socket.create_server((socket.gethostbyname(socket.gethostname()), PORT))
while True:
    client, _ = listener.accept()
    try:
        page = socket.create_connection(('127.0.0.1', PORT), timeout=5)
    except OSError:
        client.close()
        continue
    for pair in ((client, page), (page, client)):
        threading.Thread(target=pipe, args=pair, daemon=True).start()
