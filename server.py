"""
Analyst.ai 채팅 서버 (클라우드 배포용, 단독 실행).

표준 라이브러리만 사용한다(설치할 의존성 없음). 무료 클라우드 호스트
(Render / Railway / Fly.io 등)에 올리면 사용자들이 자기 PC를 켜두지 않아도
어디서나 채팅할 수 있다.

로컬 테스트:
    python server.py            # http://127.0.0.1:8777 에서 동작
포트는 환경변수 PORT 로 지정된다(클라우드 호스트가 자동 주입).
데이터 저장 위치는 환경변수 CHAT_DATA_FILE 로 바꿀 수 있다(기본: ./chat_data.json).

주의(무료 티어): 무료 인스턴스는 일정 시간 미사용 시 잠들고, 재시작/재배포 시
디스크가 초기화될 수 있다 → 사용자/메시지가 사라질 수 있다. 영구 보관이 필요하면
호스트의 영구 볼륨(persistent disk)을 CHAT_DATA_FILE 경로에 마운트하라.
"""
import os
import json
import time
import uuid
import threading
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DATA_FILE = os.environ.get("CHAT_DATA_FILE", "chat_data.json")
PORT = int(os.environ.get("PORT", "8777"))


class ChatStore:
    """사용자/메시지 저장소. 평문 JSON 파일에 영속(친구끼리 쓰는 용도, 보안 없음)."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.data = {"users": {}, "messages": []}
        self._load()

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                self.data = json.load(f)
        except Exception:
            self.data = {"users": {}, "messages": []}
        self.data.setdefault("users", {})
        self.data.setdefault("messages", [])

    def _save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except Exception:
            traceback.print_exc()

    def register(self, name, pw):
        with self.lock:
            if not name or not pw:
                return False, "need_fields"
            if name in self.data["users"]:
                return False, "dup"
            self.data["users"][name] = {"pw": pw, "token": ""}
            self._save()
            return True, "ok"

    def login(self, name, pw):
        with self.lock:
            u = self.data["users"].get(name)
            if not u or u.get("pw") != pw:
                return None
            token = uuid.uuid4().hex
            u["token"] = token
            self._save()
            return token

    def user_by_token(self, token):
        if not token:
            return None
        for name, u in self.data["users"].items():
            if u.get("token") and u.get("token") == token:
                return name
        return None

    def search(self, q):
        q = (q or "").lower()
        with self.lock:
            return sorted(n for n in self.data["users"] if q in n.lower())

    def send(self, frm, to, text):
        with self.lock:
            if to not in self.data["users"]:
                return False
            msg = {"id": uuid.uuid4().hex, "frm": frm, "to": to,
                   "text": text, "ts": time.time()}
            self.data["messages"].append(msg)
            if len(self.data["messages"]) > 5000:
                self.data["messages"] = self.data["messages"][-5000:]
            self._save()
            return True

    def conversation(self, a, b, after_ts=0.0):
        with self.lock:
            return [m for m in self.data["messages"]
                    if ((m["frm"] == a and m["to"] == b)
                        or (m["frm"] == b and m["to"] == a))
                    and m["ts"] > after_ts]


store = ChatStore(DATA_FILE)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _read(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        if u.path in ("/", "/ping"):
            return self._json(200, {"ok": True, "service": "analyst-chat"})
        if u.path == "/search":
            return self._json(200, {"users": store.search(qs.get("q", [""])[0])})
        if u.path == "/poll":
            me = store.user_by_token(qs.get("token", [""])[0])
            if not me:
                return self._json(401, {"error": "auth"})
            peer = qs.get("peer", [""])[0]
            after = float(qs.get("after", ["0"])[0] or 0)
            return self._json(200, {"messages": store.conversation(me, peer, after)})
        return self._json(404, {"error": "not_found"})

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        body = self._read()
        if u.path == "/register":
            ok, why = store.register(body.get("name", "").strip(),
                                     body.get("pw", "").strip())
            return self._json(200 if ok else 400, {"ok": ok, "why": why})
        if u.path == "/login":
            token = store.login(body.get("name", "").strip(),
                                body.get("pw", "").strip())
            if not token:
                return self._json(401, {"ok": False})
            return self._json(200, {"ok": True, "token": token})
        if u.path == "/send":
            me = store.user_by_token(body.get("token", ""))
            if not me:
                return self._json(401, {"error": "auth"})
            ok = store.send(me, body.get("to", "").strip(), body.get("text", ""))
            return self._json(200 if ok else 400, {"ok": ok})
        return self._json(404, {"error": "not_found"})


def main():
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"Analyst.ai chat server listening on 0.0.0.0:{PORT} (data: {DATA_FILE})")
    httpd.serve_forever()


if __name__ == "__main__":
    main()
