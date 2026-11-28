from redis.exceptions import RedisError
from sqlalchemy.exc import OperationalError

from src.config.resources import cache, engine
from src.services import cases, handover, runs, reviews

DEADLOCK = 1213
LOCK_WAIT_TIMEOUT = 1205
ATTEMPTS = 4


def new_case(data, user):
    with engine.begin() as db:
        return cases.create(db, data, user["username"])


def new_run(case_id, data, user):
    with engine.begin() as db:
        run = runs.enqueue(db, case_id, data.parameter, user["username"])
    try:
        cache.lpush("workbench:wake", str(run["id"]))
        cache.ltrim("workbench:wake", 0, 99)
    except RedisError:
        # The database holds the durable queue. The worker also polls it.
        pass
    return run


def new_review(run_id, data, user):
    with engine.begin() as db:
        return reviews.sign(db, run_id, data, user["username"])


def new_transfer(run_id, data, user):
    # InnoDB may pick a concurrent transfer as the deadlock victim. The whole
    # transaction is safe to replay: a receipt already committed under our key
    # is returned instead of moving the tickets a second time.
    for attempt in range(ATTEMPTS):
        try:
            with engine.begin() as db:
                return handover.transfer(db, run_id, data, user["username"])
        except OperationalError as exc:
            code = exc.orig.args[0] if exc.orig and exc.orig.args else None
            if code not in (DEADLOCK, LOCK_WAIT_TIMEOUT) or attempt == ATTEMPTS - 1:
                raise
    raise AssertionError("unreachable")
