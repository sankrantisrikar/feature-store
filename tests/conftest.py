import threading

import pytest


@pytest.fixture()
def link():
    """A fresh demo server on a free port. It is already listening when the test starts."""
    from featurestore.server import start
    server = start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()
    server.server_close()
    server.demo.store.close()
