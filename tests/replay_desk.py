"""Serve the original reading desk with a local, three-turn /ask recording."""

import argparse
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import token_hex
from socketserver import TCPServer
from threading import Lock, Thread
from urllib.parse import parse_qsl, urlsplit

LABEL = "离线回放·预设回答"
STATIC = Path(__file__).resolve().parents[1] / "static"
STYLES = "notebook clips desk dialogs preferences reading sidebar workspace workbench answer"
SCRIPTS = (
    "account-stream passage-history app auth chat-render chat-stream chat desk evidence illustrations layout library "
    "markdown model-settings credentials notes journal notebook collect note-links note-context note-navigation select-turns page-layout page-preview position reader rounds scope sessions state upload "
    "docking reading-layout clips reading-view split-layout workbench answer relations evidence-model"
)
ANSWER_ASSETS = frozenset({
    "answer-NM6U7OPI.js", "evidence-model.js", "manifest.json",
    "NOTICES.txt", "part-AYHZPDM5.js", "part-MBUL5SJA.js",
})
SSE = "text/event-stream; charset=utf-8"


def static_files():
    files = {"/": ("index.html", "text/html")}
    for name in ["tokens", "app", *("css/" + s for s in STYLES.split())]:
        files[f"/static/{name}.css"] = (name + ".css", "text/css")
    for name in SCRIPTS.split():
        files[f"/static/js/{name}.js"] = (f"js/{name}.js", "text/javascript")
    for name in ANSWER_ASSETS:
        mime = "text/javascript" if name.endswith(".js") else "application/json" if name.endswith(".json") else "text/plain"
        files["/static/answer/" + name] = ("answer/" + name, mime)
    assets = {}
    for route, (name, mime) in files.items():
        path = STATIC / name
        if name.startswith("answer/") and not path.exists():
            continue
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"页面资源缺失或不是普通文件：{name}")
        assets[route] = (200, mime + "; charset=utf-8", path.read_bytes())
    return assets


def require(valid, message):
    if not valid:
        raise ValueError(message)


def frame(event, data):
    if not isinstance(data, str):
        data = json.dumps(data, ensure_ascii=False)
    lines = data.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return (f"event: {event}\n" + "".join(f"data: {line}\n" for line in lines) + "\n").encode()


def error_stream(message):
    return 200, SSE, frame("token", f"{LABEL}。{message}") + frame("done", "error")


def reply(status=200, **body):
    return status, "application/json; charset=utf-8", json.dumps(body, ensure_ascii=False).encode()


def verify_sources(turn, hits, books, excerpts):
    require(isinstance(hits, list) and len(hits) == turn["source_count"], "来源数量不符")
    for hit in hits:
        doc, page, cid = hit["doc_id"], hit["page"], hit["id"]
        require(doc in turn["scope_doc_ids"] and cid and type(page) is int and page > 0, "来源范围或页码无效")
        require(isinstance(hit["text"], str), "缺少来源短摘")
        if hit["text"]:
            require(page == books[doc]["source_page"], "短摘与原表页码不符")
            prior = excerpts.setdefault(doc, hit["text"])
            require(prior == hit["text"], "同一原表的短摘不一致")
    cites = turn["citations"]
    require(isinstance(cites, list), "缺少引证列表")
    for cite in cites:
        rank = cite["source_position"]
        require(type(rank) is int and 1 <= rank <= len(hits), "引证序号无效")
        source = hits[rank - 1]
        require(all(source[k] == cite[k] for k in ("id", "doc_id", "page")), "引证与来源不匹配")
        require(cite["quote"] and cite["quote"] == source["text"], "引证短摘不匹配")
        require(cite["page_url"] == books[cite["doc_id"]]["page_url"], "引证原表链接不匹配")
        require(cite["marker"] == f"[{cite['id']} p.{cite['page']}]", "引证标记不匹配")
    markers = re.findall(r"\[[^\]\n]+ p\.\d+\]", turn["assistant_text"])
    require(markers == [c["marker"] for c in cites], "回答与引证不匹配")


def verify_turn(turn, index, books, excerpts):
    response = turn["response"]
    events = response["events"]
    names = [e["event"] for e in events]
    require(response["status"] == 200 and response["done"] == "ok", "缺少成功记录")
    require(names[:4] == ["rewrite", "sources", "phase", "phase"] and len(names) >= 6
            and set(names[4:-1]) == {"token"} and names[-1] == "done" and events[-1]["data"] == "ok",
            "事件顺序或结束状态不完整")
    require([e["data"]["phase"] for e in events[2:4]] == ["thinking", "answering"], "缺少回答阶段")
    require(events[0]["data"]["retrieve_query"] and events[0]["data"]["method"], "缺少检索记录")
    answer = "".join(e["data"] for e in events[4:-1])
    require(answer and answer == turn["assistant_text"], "正文与记录不匹配")
    hits = events[1]["data"]
    verify_sources(turn, hits, books, excerpts)
    user, assistant = turn["history"]["appended"]
    require(turn["history"]["before_count"] == 2 * index and user["role"] == "user"
            and user["content"] == turn["question"] and assistant["role"] == "assistant"
            and assistant["content"] == answer and assistant["source_ids"] == [h["id"] for h in hits],
            "历史消息或出处不匹配")
    return b"".join(frame(e["event"], e["data"]) for e in events), [user, {**assistant, "hits": hits}]


class Replay:
    def __init__(self, data):
        self.sessions = {}
        self.excerpts = {}
        self.locations = {}
        self.rounds = []
        try:
            self._load(data)
        except (KeyError, TypeError, IndexError, AttributeError) as exc:
            raise ValueError("附件缺少必要字段或格式不符，请使用完整的三轮回放 JSON。") from exc
        self.assets = static_files()

    def _load(self, data):
        current = data["variants"]["current"]
        self.books = {b["doc_id"]: b for b in data["books"]}
        turns = current["turns"]
        require(len(self.books) == len(data["books"]) == 2 and len(turns) == 3, "需要两本书和三轮记录")
        for doc, book in self.books.items():
            require(doc and book["name"] and book["title"] and "," not in doc, "缺少书目信息")
            url = urlsplit(book["page_url"])
            require(url.scheme == "https" and url.netloc and url.fragment == f"page={book['source_page']}",
                    "原表链接或页码无效")
        self.primary = turns[0]["request"]["params"]["doc_id"]
        require(self.primary in self.books and current["session_id"], "主书或原始会话缺失")
        self.extra = next(d for d in self.books if d != self.primary)
        rids = set()
        for i, turn in enumerate(turns):
            req = turn["request"]
            params = req["params"]
            scope = [self.primary, self.extra] if i == 1 else [self.primary]
            expected = dict(problem=turn["question"], doc_id=self.primary)
            if i == 1:
                expected["doc_ids"] = ",".join(scope)
            require(req["method"] == "GET" and req["path"] == "/ask" and turn["question"].strip()
                    and params["rid"] and params["rid"] not in rids and turn["scope_doc_ids"] == scope
                    and params == dict(expected, session_id=current["session_id"], rid=params["rid"]),
                    f"第 {i+1} 轮的原题、请求、会话或范围不符")
            rids.add(params["rid"])
            stream, messages = verify_turn(turn, i, self.books, self.excerpts)
            self.rounds.append((expected, stream, messages))
        require(self.excerpts.keys() == self.books.keys(), "缺少公开短摘")
        for _, _, messages in self.rounds:
            for h in messages[1]["hits"]:
                if h["text"]:
                    self.locations[h["doc_id"], h["id"]] = h["page"]

    def _book(self, path, doc, chunk):
        book = self.books[doc]
        if path == "/book/pages":
            return reply(ok=True, pages=0)
        prefix = f"{LABEL}\n{book['title']}\n原表第 {book['source_page']} 页 · 节选\n\n"
        text = prefix + self.excerpts[doc]
        if path == "/book/text":
            return reply(ok=True, doc_id=doc, text=text, char_count=len(text))
        page = self.locations.get((doc, chunk))
        if not page:
            return reply(404, ok=False, error="该位置没有对应的公开节选，请点回答中的引证。")
        return reply(ok=True, doc_id=doc, chunk_id=chunk, page=page,
                     start=len(prefix.encode("utf-16-le")) // 2, end=len(text.encode("utf-16-le")) // 2)

    def _ask(self, params):
        session = self.sessions.get(params.pop("session_id", ""))
        if session is None:
            return error_stream("会话不存在，请在主书下新建会话。")
        rid = params.pop("rid", "")
        if not rid.strip() or any(rid in s["rids"] for s in self.sessions.values()):
            return error_stream("请求缺号或已使用，请重新发送。")
        index = len(session["rids"])
        if index == len(self.rounds):
            return error_stream("三问已结束。点问答区的「新建会话」可从头重演。")
        expected, stream, messages = self.rounds[index]
        if session["doc"] != self.primary or params.get("doc_id") != self.primary:
            return error_stream(f"请在书库选择 {self.primary}，再打开问答。")
        # The inline book mention precedes the question in the current composer.
        if index == 1 and params.get("problem") == f"#《{self.extra}》" + expected["problem"]:
            params["problem"] = expected["problem"]
        if params.get("problem") != expected["problem"]:
            return error_stream(f"请按顺序粘贴终端列出的第 {index+1} 问原文。")
        if params != expected:
            tip = f"请用「本轮加书」选 {self.extra}" if index == 1 else "只选主书，请移除额外书籍"
            return error_stream(f"第 {index+1} 问范围不符。{tip}，不要划词。")
        session["rids"].append(rid)
        session["messages"].extend(messages)
        return 200, SSE, stream

    def handle(self, method, target):
        path, _, query = target.partition("?")
        get = method == "GET"
        if get and path in self.assets:
            return self.assets[path]
        try:
            pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=10, errors="strict")
            params = dict(pairs)
            require(len(params) == len(pairs), "重复参数")
        except ValueError:
            if get and path == "/ask":
                return error_stream("请求参数重复或无效，请按终端提示重试。")
            return reply(400, ok=False, error="参数无效")
        doc = params.get("doc_id", "")
        if method == "POST" and path == "/sessions/new" and doc in self.books:
            sid = token_hex(16)
            self.sessions[sid] = {"doc": doc, "rids": [], "messages": []}
            return reply(ok=True, session_id=sid)
        if get:
            if path == "/ask":
                return self._ask(params)
            if path == "/tutor":
                return error_stream("请关闭导师和费曼模式后重试。")
            if path == "/auth/me":
                return reply(user={"username": LABEL})
            if path == "/notes":
                return reply(notes=[])
            if path == "/library":
                return reply(books=[{"name": d, "suffix": f"{self.books[d]['name']}节选 · {LABEL}"}
                                    for d in (self.extra, self.primary)])
            if path in ("/book/text", "/book/locate", "/book/pages") and doc in self.books:
                return self._book(path, doc, params.get("chunk_id"))
            if path == "/sessions" and doc in self.books:
                return reply(ok=True, sessions=[
                    dict(session_id=sid, title=f"{LABEL} · {len(s['rids'])}/3", messages=len(s["messages"]))
                    for sid, s in reversed(self.sessions.items()) if s["doc"] == doc
                ])
            if path == "/sessions/messages":
                session = self.sessions.get(params.get("session_id"))
                if session and session["doc"] == doc:
                    return reply(ok=True, messages=session["messages"])
        return reply(404, ok=False, error="离线回放不提供此操作或内容。")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        host = self.server.host
        if (self.headers.get("Host") != host or self.headers.get("Origin", "http://" + host) != "http://" + host
                or self.headers.get("Sec-Fetch-Site", "none") not in {"none", "same-origin"}):
            self.send_error(403)
            return
        with self.server.lock:
            status, mime, body = self.server.replay.handle(self.command, self.path)
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except ConnectionError:
            pass

    do_POST = do_GET


class DeskServer(ThreadingHTTPServer):
    server_bind = TCPServer.server_bind

    def __init__(self, replay):
        self.lock = Lock()
        self.replay = replay
        super().__init__(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server_address[1]}"


def interactive(server):
    worker = Thread(target=server.serve_forever)
    worker.start()
    try:
        input("回到此终端按回车退出并清空内存。")
    finally:
        server.shutdown()
        worker.join()


def main():
    parser = argparse.ArgumentParser(description=LABEL)
    parser.add_argument("recording", type=Path, help="三轮接口回放 JSON")
    path = parser.parse_args().recording
    try:
        require(path.suffix.lower() == ".json" and path.is_file(), "请传入本机 JSON 文件。")
        app = Replay(json.loads(path.read_bytes()))
    except OSError:
        parser.error("无法读取回放或原页面，请核对文件位置。")
    except ValueError as exc:
        parser.error(f"回放无效：{exc}")
    with DeskServer(app) as server:
        print(f"{LABEL}，不连接模型。打开 http://{server.host}/")
        print(f"在书库选 {app.primary}，进入「问答」。逐条粘贴原题，保持导师和费曼关闭。")
        for i, (params, _, _) in enumerate(app.rounds, 1):
            print(f"\n第 {i} 问 · " + (f"先点「本轮加书」，选 {app.extra}" if i == 2 else "仅主书"))
            print(params["problem"])
        print("\n第二问分别点击两枚引证，每次看完回「问答」。第三问无需加书。")
        print("只提供原表节选。以下链接供另行人工核对：")
        for book in app.books.values():
            print(book["doc_id"], book["name"], book["page_url"])
        print("刷新可续看。点问答区「新建会话」从头重演。", flush=True)
        try:
            if sys.stdin.isatty():
                interactive(server)
            else:
                print("按 Ctrl+C 退出并清空内存。", flush=True)
                server.serve_forever()
        except (KeyboardInterrupt, EOFError):
            pass


if __name__ == "__main__":
    main()
