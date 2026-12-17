"""领取与发布资格在 Redis 内按同一时钟判定。"""

import logging
import uuid

from job_state import LEASE_SECONDS, Attempt, Delivery, Pending

logger = logging.getLogger(__name__)

_TRANSITION = """
local action, raw, binding, name, status, owner, attempt, phase, deadline, candidate, duration = unpack(ARGV)
local job, admission, processing = unpack(KEYS)
local row = redis.call('HMGET', job, 'doc_id', 'filename', 'status', 'binding',
                      'owner', 'attempt', 'phase', 'lease_until')
if row[1] ~= name or row[2] ~= name or row[3] ~= status or
   (row[5] or '') ~= owner or (row[6] or '') ~= attempt or
   (row[7] or '') ~= phase or (row[8] or '') ~= deadline then
    return 0
end
if action == 'legacy' then
    if row[4] or status ~= 'queued' or redis.call('EXISTS', admission) ~= 0 then return 0 end
elseif binding ~= row[4] or redis.call('HGET', admission, 'binding') ~= binding then
    return 0
end
if not redis.call('LPOS', processing, raw) then return 0 end

local now = tonumber(redis.call('TIME')[1])
if action == 'publish' then
    if status ~= 'running' or phase ~= 'working' or owner ~= candidate or
       owner == '' or attempt == '' or now >= tonumber(deadline) then return 0 end
    redis.call('HSET', job, 'status', 'running', 'phase', 'publishing', 'updated_at', now)
    return 1
end
if action ~= 'claim' and action ~= 'legacy' then return 0 end
if status == 'running' then
    if (phase ~= 'working' and phase ~= 'retry') or now < tonumber(deadline) then return 0 end
elseif status ~= 'queued' and status ~= 'dispatching' then
    return 0
end
local next_attempt = (tonumber(attempt) or 0) + 1
local expires = now + tonumber(duration)
if action == 'legacy' then
    redis.call('HSET', admission, 'binding', binding)
    redis.call('PERSIST', job)
end
redis.call('HSET', job, 'status', 'running', 'owner', candidate, 'attempt', next_attempt,
           'lease_until', expires, 'updated_at', now, 'phase', 'working', 'binding', binding)
return 1
"""


def transition(pipe, keys: tuple[str, str, str], delivery: Delivery, row: dict,
               publishing: Attempt | None = None) -> Attempt:
    from redis import exceptions as errors

    owner, number = row.get("owner", ""), row.get("attempt", "")
    if publishing is not None:
        if publishing.delivery != delivery:
            raise Pending
        action, result = "publish", publishing
        owner, number = publishing.owner, str(publishing.number)
    else:
        if "binding" not in row and not delivery.legacy:
            raise Pending
        action = "claim" if "binding" in row else "legacy"
        result = Attempt(delivery, uuid.uuid4().hex, int(row.get("attempt", 0)) + 1)
    pipe.multi()
    pipe.eval(
        _TRANSITION, len(keys), *keys, action, delivery.raw, delivery.binding, delivery.name,
        row["status"], owner, number, row.get("phase", ""),
        row.get("lease_until", ""), result.owner, LEASE_SECONDS,
    )
    try:
        granted, = pipe.execute()
    except errors.ResponseError:
        logger.warning("存储端拒绝执行任务授权")
        raise Pending from None
    except (errors.ConnectionError, errors.TimeoutError, errors.WatchError):
        logger.warning("任务授权未获确认，需核对原任务")
        raise Pending from None
    if granted != 1:
        raise Pending
    return result
