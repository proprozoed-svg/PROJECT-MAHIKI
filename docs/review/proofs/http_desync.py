import sys, tempfile, threading, socket, time; sys.path.insert(0, sys.argv[1])
from pathlib import Path
from mahiki.service import Service
from mahiki.api import make_server
s3=Service(Path(tempfile.mkdtemp()), models=None)
srv=make_server(s3, port=0); port=srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
inner=b"GET /api/v1/health HTTP/1.1\r\nHost: localhost\r\n\r\n"
def go(req):
    c=socket.create_connection(("127.0.0.1",port)); c.settimeout(1.5); c.sendall(req); buf=b""
    try:
        while True:
            d=c.recv(65536)
            if not d: break
            buf+=d
    except socket.timeout: pass
    return buf.decode().count("HTTP/1.1 "), [l for l in buf.decode().split("\r\n") if l.startswith("{")]
print("GET+CL body:", go(b"GET /api/v1/health HTTP/1.1\r\nHost: localhost\r\nContent-Length: %d\r\n\r\n" % len(inner) + inner))
print("chunked POST:", go(b"POST /api/v1/login HTTP/1.1\r\nHost: localhost\r\nX-Requested-With: mahiki\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n"+inner))
print("pipelined:", go(inner+inner))
