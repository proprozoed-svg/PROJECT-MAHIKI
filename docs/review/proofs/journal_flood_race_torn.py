import sys, tempfile, threading, socket, time; sys.path.insert(0, sys.argv[1])
from pathlib import Path
from mahiki.service import Service, ApiError
from mahiki.journal import verify, Journal
root = Path(tempfile.mkdtemp()); s = Service(root, models=None)
s.create_user("alice")
n=0
for i in range(300):
    try: s.login("alice","wrong","1.2.3.4")
    except ApiError as e: n+=1
lines = len((root/"auth.jsonl").read_text().splitlines())
print("300 bad logins from one address -> auth.jsonl lines:", lines)
# threaded journal race
j = Journal(root/"race.jsonl")
ts=[threading.Thread(target=lambda: [j.append("x","e") for _ in range(200)]) for _ in range(8)]
[t.start() for t in ts]; [t.join() for t in ts]
print("8 threads x200 appends verify:", verify(root/"race.jsonl"))
# torn last line blocks startup
p=root/"auth.jsonl"; p.write_text(p.read_text()+'{"seq": 99, "trunc')
try: Service(root, models=None); print("startup with torn journal: OK")
except Exception as e: print("startup with torn journal: CRASH", type(e).__name__)
# smuggling: GET with a body
from mahiki.api import make_server
root3=Path(tempfile.mkdtemp()); s3=Service(root3, models=None)
srv=make_server(s3, port=0); port=srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
inner=b"GET /api/v1/health HTTP/1.1\r\nHost: localhost\r\n\r\n"
req=b"GET /api/v1 HTTP/1.1\r\nHost: localhost\r\nContent-Length: %d\r\n\r\n" % len(inner) + inner
c=socket.create_connection(("127.0.0.1",port)); c.sendall(req); time.sleep(0.5)
data=c.recv(65536).decode(); print("responses to one GET-with-body request:", data.count("HTTP/1.1 "))
c2=socket.create_connection(("127.0.0.1",port))
c2.sendall(b"POST /api/v1/login HTTP/1.1\r\nHost: localhost\r\nX-Requested-With: mahiki\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n"+inner); time.sleep(0.5)
print("responses to chunked POST + trailing request:", c2.recv(65536).decode().count("HTTP/1.1 "))
