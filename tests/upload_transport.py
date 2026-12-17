"""单机内存队列。按命令注错，结算每条真实投递的确认次数。"""

import json
from collections import Counter
from pathlib import Path

from redis.exceptions import ResponseError, WatchError

from job_queue import PROCESSING_KEY, QUEUE_KEY


class Transaction:
    def __init__(self, db):
        self.db = db
        self.actions = []
        self.pending = False
        self.versions = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def watch(self, *keys):
        for key in keys:
            self.versions.setdefault(key, self.db.version(key))

    def multi(self):
        self.pending = True

    def __getattr__(self, name):
        method = getattr(self.db, name)
        if not self.pending:
            return method

        def add(*args, **kwargs):
            self.actions.append((method, args, kwargs))
        return add

    def execute(self, raise_on_error=True):
        if self.db.race:
            hook, self.db.race = self.db.race, None
            hook()
        watched, self.versions = self.versions, {}
        actions, self.actions = self.actions, []
        self.pending = False
        if any(self.db.version(k) != v for k, v in watched.items()):
            raise WatchError
        results = []
        for fn, args, kwargs in actions:
            try:
                results.append(fn(*args, **kwargs))
            except ResponseError as error:
                results.append(error)
        if raise_on_error:
            for result in results:
                if isinstance(result, ResponseError):
                    raise result
        return results


class Queue:
    def __init__(self, *, reserve=True):
        self.reserve = reserve
        self.jobs = {}
        self.items = []
        self.inflight = []
        self.pending = []
        self.versions = Counter()
        self.acks = Counter()
        self.calls = Counter()
        self.expiry = {}
        self.now = 10000
        self.lost = False
        self.race = None
        self.faults = {}

    def fault(self, command):
        self.calls[command] += 1
        if command in self.faults:
            raise self.faults[command]

    def time(self):
        return self.now, 0

    def pipeline(self, **kwargs):
        return Transaction(self)

    def version(self, key):
        if self.expiry.get(key, self.now + 1) <= self.now:
            self.expiry.pop(key)
            self.jobs.pop(key, None)
            self.versions[key] += 1
        return self.versions[key]

    def _list(self, key):
        self.version(key)
        if key in self.jobs:
            raise ResponseError("WRONGTYPE")
        return {QUEUE_KEY: self.pending, PROCESSING_KEY: self.inflight}[key]

    def _hash(self, key):
        self.version(key)
        current = self.jobs.get(key, {})
        if not isinstance(current, dict) or (key == QUEUE_KEY and self.pending) or (key == PROCESSING_KEY and self.inflight):
            raise ResponseError("WRONGTYPE")
        return current

    def hset(self, key, mapping):
        status = mapping.get("status", "marker")
        self.fault(status)
        row = self._hash(key)
        added = len(mapping.keys() - row.keys())
        row.update({k: str(v) for k, v in mapping.items()})
        self.jobs[key] = row
        self.versions[key] += 1
        self.fault(status + "-reply")
        return added

    def expire(self, key, seconds):
        self.fault("expire")
        self.version(key)
        if key not in self.jobs:
            return False
        self.expiry[key] = self.now + seconds
        self.versions[key] += 1
        return True

    def persist(self, key):
        self.version(key)
        if self.expiry.pop(key, None) is None:
            return False
        self.versions[key] += 1
        return True

    def hgetall(self, key):
        self.fault("read")
        return self._hash(key).copy()

    def lpush(self, key, raw):
        self.fault("push")
        source = self._list(key)
        source.insert(0, raw)
        length = len(source)
        self.versions[key] += 1
        try:
            payload = json.loads(raw)
        except (ValueError, RecursionError):
            payload = None
        self.items.append(dict(payload, _raw=raw) if isinstance(payload, dict) else {"_raw": raw})
        if self.reserve:
            self._move(key, PROCESSING_KEY, "RIGHT", "LEFT")
        if self.lost:
            raise TimeoutError
        return length

    def _move(self, first, second, src, dest):
        source = self._list(first)
        if not source:
            return None
        target = self._list(second)
        if src not in ("LEFT", "RIGHT") or dest not in ("LEFT", "RIGHT"):
            raise ResponseError("syntax error")
        value = source.pop(0 if src == "LEFT" else -1)
        target.insert(0 if dest == "LEFT" else len(target), value)
        self.versions.update([first, second])
        return value

    def blmove(self, first, second, timeout, src="LEFT", dest="RIGHT"):
        self.fault("block")
        return self._move(first, second, src, dest)

    def lmove(self, first, second, src="LEFT", dest="RIGHT"):
        self.fault("recover")
        return self._move(first, second, src, dest)

    def lpos(self, key, raw):
        members = self._list(key)
        return members.index(raw) if raw in members else None

    def lrem(self, key, count, raw):
        self.fault("ack")
        assert count == 1
        members = self._list(key)
        if raw not in members:
            return 0
        members.remove(raw)
        self.versions[key] += 1
        self.acks[raw] += 1
        self.fault("ack-reply")
        return 1

    def eval(self, script, numkeys, job, marker, processing, *args):
        """按命令边界模拟租约变更，不执行 Lua。"""
        from job_lease import _TRANSITION

        assert script == _TRANSITION
        assert numkeys == 3
        action, raw, binding, name, status, owner, number, phase, deadline, candidate, duration = args
        self.fault(action)
        row = self._hash(job)
        identity = ("doc_id", "filename", "status", "owner", "attempt", "phase", "lease_until")
        expected = (name, name, status, owner, number, phase, deadline)
        if tuple(row.get(k, "") for k in identity) != expected:
            return 0
        if action == "legacy":
            if "binding" in row or status != "queued" or marker in self.jobs:
                return 0
        elif row.get("binding") != binding or self._hash(marker).get("binding") != binding:
            return 0
        if self.lpos(processing, raw) is None:
            return 0
        now = self.now
        fields = {"updated_at": now, "status": "running"}
        if action == "publish":
            if not owner or owner != candidate or not number:
                return 0
            if status != "running" or phase != "working" or now >= int(deadline):
                return 0
            fields["phase"] = "publishing"
        else:
            assert action in ("claim", "legacy")
            if status == "running":
                if phase not in ("working", "retry") or now < int(deadline):
                    return 0
            elif status not in ("queued", "dispatching"):
                return 0
            fields.update(owner=candidate, attempt=int(number or 0) + 1, binding=binding,
                          lease_until=now + int(duration), phase="working")
            if action == "legacy":
                self.hset(marker, {"binding": binding})
                self.persist(job)
        self.hset(job, fields)
        self.fault(action + "-reply")
        return 1

    def register_old(self, job_id, filename):
        self.jobs["finrag:upload:job:" + job_id] = dict(
            status="queued", doc_id=filename, filename=filename, updated_at="1", created_at="1"
        )
        self.inflight.append(job_id)


def isolate_receipts(files, monkeypatch, root):
    """让封存区有单独的全量清单，保留原件区全部观测。"""
    archive = {}
    opened = Path.open
    info = Path.stat
    exists = Path.exists

    def private(p):
        return root / "previews" / "jobs" in p.parents

    def read_stat(p, **kwargs):
        if not private(p) or p not in archive:
            return info(p, **kwargs)
        from types import SimpleNamespace
        return SimpleNamespace(st_size=len(archive[p]), st_mode=0o100600, st_ino=1, st_mtime_ns=1)

    def io_for(p, mode="r", **kw):
        if not private(p):
            return opened(p, mode, **kw)
        import io
        if mode == "rb":
            if p not in archive:
                raise FileNotFoundError
            return io.BytesIO(archive[p])
        assert mode == "xb"
        if p in archive:
            raise FileExistsError

        class Sink(io.BytesIO):
            def close(self):
                if not self.closed:
                    archive[p] = self.getvalue()
                super().close()
        return Sink()

    monkeypatch.setattr(Path, "open", io_for)
    monkeypatch.setattr(Path, "stat", read_stat)
    monkeypatch.setattr(Path, "exists", lambda p: p in archive if private(p) else exists(p))
    files.archive = archive
