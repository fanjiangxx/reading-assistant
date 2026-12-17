"""真实 redis-py 管线与命令编码。替换连接的传输端，本地不启动 Redis。"""

from collections import Counter, deque

import pytest
import redis
from redis.driver_info import DriverInfo
from redis.exceptions import ConnectionError as Disconnected
from redis.exceptions import ResponseError, WatchError
from redis.exceptions import TimeoutError as Lost
from test_job_delivery import MARK, drive, send, status
from test_job_delivery import api as api
from test_upload_ownership import BACKUP, DEST, ROOT, upload
from test_upload_ownership import case as case

import job_queue as queue
import worker
from job_lease import _TRANSITION
from job_state import LEASE_SECONDS, Delivery
from upload_stage import UploadStage


def _text(value):
    return value.decode() if isinstance(value, bytes) else value


class Wire:
    def __init__(self, q, pool, calls, decode):
        self.q, self.calls, self.decode = q, calls, decode
        self.pending = deque()
        self.tx = q.pipeline()
        self.conn = pool.connection_class(**pool.connection_kwargs)
        assert self.conn.retry.get_retries() == 0
        self.encode = self.conn.pack_commands
        self.conn.pack_commands = self.pack
        self.conn.send_packed_command = self.transmit
        self.conn.send_command = self.request
        self.conn.read_response = self.reply

    def request(self, command, *args, **kwargs):
        self.calls[command] += 1
        if command == "WATCH":
            self.tx.watch(*args)
            value = "OK"
        elif command == "UNWATCH":
            self.tx = self.q.pipeline()
            value = "OK"
        elif command == "HGETALL":
            value = [x for pair in self.q.hgetall(*args).items() for x in pair]
        elif command == "TIME":
            value = list(map(str, self.q.time()))
        elif command == "LPOS":
            value = self.q.lpos(args[0], _text(args[1]))
        elif command == "BLMOVE":
            source, target, src, dest, timeout = args
            value = self.q.blmove(source, target, timeout, src, dest)
            if not self.decode and isinstance(value, str):
                value = value.encode()
        elif command == "LMOVE":
            value = self.q.lmove(*args)
        else:
            pytest.fail(f"unknown immediate command {command}")
        self.pending.append(value)

    def pack(self, commands):
        self.batch = list(commands)
        return self.encode(self.batch)

    def transmit(self, frames, **kwargs):
        assert self.batch[0] == ("MULTI",)
        assert self.batch[-1] == ("EXEC",)
        actions = self.batch[1:-1]
        self.tx.multi()
        for command, *args in actions:
            self.calls[command] += 1
            if command == "EVAL":
                assert len(actions) == 1
                assert _TRANSITION.encode() in b"".join(frames)
                args[6] = _text(args[6])
                self.tx.eval(*args)
            elif command == "HSET":
                self.tx.hset(args[0], dict(zip(args[1::2], args[2::2], strict=True)))
            elif command == "LREM":
                self.tx.lrem(*args[:2], _text(args[2]))
            elif command in {"LPUSH", "EXPIRE"}:
                getattr(self.tx, command.lower())(*args)
            else:
                pytest.fail(f"unknown queued command {command}")
        try:
            results = self.tx.execute(raise_on_error=False)
        except WatchError:
            results = None
        self.pending.extend(["OK", *(["QUEUED"] * len(actions)), results])

    def reply(self, **kwargs):
        return self.pending.popleft()


@pytest.fixture
def wire(api, case, monkeypatch):
    q = case.queue
    q.reserve = False
    calls = Counter()

    def offline(decode):
        client = redis.Redis.from_url("redis://synthetic.invalid/0", decode_responses=decode,
                                     driver_info=DriverInfo(lib_version=redis.__version__),
                                     socket_timeout=1 if decode else 10, socket_connect_timeout=1,
                                     health_check_interval=30)
        pool = client.connection_pool
        pool.get_connection = lambda *a, **kw: Wire(q, pool, calls, decode).conn
        pool.release = lambda c: None
        return client

    normal = offline(True)
    monkeypatch.setattr(queue.cache, "client", lambda: normal)
    monkeypatch.setattr(queue, "_blocking_conn", offline(False))
    return calls


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_wire_at_exec(api, wire, case, monkeypatch, delta):
    jid = send(api)
    q = case.queue
    item = queue.dequeue()
    assert isinstance(item["_raw"], bytes)
    add = case.index.add_documents
    seen = []

    def cross():
        q.now += delta + 1
        seen.append(q.now)

    def inject(**kw):
        add(**kw)
        q.now = int(q.jobs[queue.JOB_PREFIX + jid]["lease_until"]) - 1
        seen.append(q.now)
        q.race = cross

    with monkeypatch.context() as mp:
        mp.setattr(case.index, "add_documents", inject)
        worker.process(item)
    assert seen == [10899, 10900 + delta]
    assert wire["EVAL"] == 2
    assert q.calls["publish"] == 1
    if delta >= 0:
        assert case.files == {DEST: b"old", BACKUP: b"unrelated"}
        assert not case.files.publish
        assert not q.acks
        assert not case.index.rows
        assert queue.recover() == 1
        worker.process(queue.dequeue())
    assert status(api, jid).json()["job"]["status"] == "ready"
    assert len(case.files.publish) == 1
    assert sum(q.acks.values()) == 1


def test_wire_main_three_deliveries(api, wire, case, monkeypatch):
    q = case.queue
    ids = [send(api) for _ in range(3)]
    raw = list(reversed(q.pending))

    def fault(n, item):
        if n <= 2:
            case.files[UploadStage.resume(ROOT, item).path] = b"changed"
        if n == 2:
            q.faults["failed"] = ResponseError(MARK)
        if n == 3:
            q.faults["ready"] = ResponseError(MARK)

    assert drive(monkeypatch, q, fault, 3) == ids
    assert [q.calls["failed"], q.calls["ready"]] == [2, 1]
    assert [q.acks[x] for x in raw] == [1, 0, 0]
    assert [status(api, jid).status_code for jid in ids] == [200, 503, 503]
    assert status(api, ids[0]).json()["job"]["status"] == "failed"
    assert len(case.files.publish) == 1
    q.faults.clear()
    reads = q.calls["read"]
    q.faults["read"] = Lost(MARK)
    assert drive(monkeypatch, q, lambda *_: None, 2) == ids[1:]
    assert [status(api, jid).status_code for jid in ids] == [503, 503, 503]
    assert q.calls["read"] - reads == 5
    assert [q.acks[x] for x in raw] == [1, 0, 0]
    q.faults.clear()
    assert drive(monkeypatch, q, lambda *_: None, 2) == ids[1:]
    assert [status(api, jid).json()["job"]["status"] for jid in ids] == ["failed", "failed", "ready"]
    assert [q.acks[x] for x in raw] == [1, 1, 1]
    assert not q.inflight
    assert len(case.files.publish) == 1
    assert case.seen == [b"normal"]
    assert wire["EVAL"] == 4
    assert wire["LREM"] == 3


@pytest.mark.parametrize("bad", ["marker", "dispatching"])
def test_wire_partial_exec_not_accepted(api, wire, case, bad, caplog):
    q = case.queue
    q.faults[bad] = ResponseError(MARK)
    result = upload(b"partial")
    assert result.status_code == 503
    assert len(q.jobs) == 1
    assert wire["HSET"] == 2
    assert not wire["LPUSH"]
    assert not case.seen
    assert MARK not in result.body.decode() + caplog.text


@pytest.mark.parametrize(("point", "error", "phase"), [
    ("publish", Disconnected, "retry"),
    ("publish", ResponseError, "retry"),
    ("publish-reply", Lost, "publishing"),
])
def test_wire_unconfirmed_grant(api, wire, case, point, error, phase, caplog):
    q = case.queue
    jid = send(api)
    q.faults[point] = error(MARK)
    worker.process(queue.dequeue())
    assert wire["EVAL"] == 2
    assert q.calls[point] == 1
    message = "存储端拒绝执行" if error is ResponseError else "任务授权未获确认"
    assert message in caplog.text
    assert q.jobs[queue.JOB_PREFIX + jid]["phase"] == phase
    assert not q.acks
    assert not case.files.publish
    assert status(api, jid).status_code == 503
    assert list(case.files.archive.values()) == [b"normal"]
    q.faults.clear()
    q.now += LEASE_SECONDS
    assert queue.recover() == 1
    worker.process(queue.dequeue())
    if phase == "publishing":
        assert not q.acks
        assert not case.files.publish
        assert case.files == {DEST: b"old", BACKUP: b"unrelated"}
        assert status(api, jid).status_code == 503
    else:
        assert len(case.files.publish) == 1
        assert status(api, jid).json()["job"]["status"] == "ready"
    assert MARK not in caplog.text


def test_wire_claim_moves_at_deadline(api, wire, case):
    send(api)
    q = case.queue
    delivery = Delivery.identify(queue.dequeue())
    first = queue.claim(delivery)
    q.now += LEASE_SECONDS - 1
    q.race = lambda: setattr(q, "now", q.now + 1)
    second = queue.claim(delivery)
    assert second.number == 2
    assert first.owner != second.owner
    assert wire["EVAL"] == 2
    assert not q.acks
    assert not case.files.publish


@pytest.mark.parametrize("part", ["job", "admission", "list"])
def test_wire_wrongtype_before_transition(api, wire, case, part, caplog):
    jid = send(api)
    q = case.queue
    item = queue.dequeue()
    key = {"job": queue.JOB_PREFIX + jid, "admission": queue._ADMISSION + jid, "list": queue.PROCESSING_KEY}[part]
    q.jobs[key] = MARK
    snapshot = dict(case.files)
    worker.process(item)
    assert not wire["EVAL"]
    assert q.jobs[key] == MARK
    assert not q.acks
    assert not case.seen
    assert case.files == snapshot
    assert not case.files.archive
    if part != "list":
        assert status(api, jid).status_code == 503
    assert MARK not in caplog.text


@pytest.mark.parametrize("point", ["claim", "claim-reply"])
def test_wire_lost_claim_can_only_resume_with_new_grant(api, wire, case, point):
    jid = send(api)
    q = case.queue
    item = queue.dequeue()
    q.faults[point] = Lost(MARK)
    worker.process(item)
    assert q.calls[point] == 1
    assert not case.seen
    assert not q.acks
    q.faults.clear()
    if point == "claim-reply":
        worker.process(item)
        assert not case.seen
        q.now += LEASE_SECONDS
    worker.process(item)
    row = q.jobs[queue.JOB_PREFIX + jid]
    assert row["attempt"] == ("2" if point == "claim-reply" else "1")
    assert row["status"] == "ready"
    assert case.seen == [b"normal"]
    assert len(case.files.publish) == 1
    assert wire["LREM"] == 1
