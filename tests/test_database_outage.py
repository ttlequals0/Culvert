"""A D1 error on the listener or connect path answers 503 and carries only the exception class."""

import asyncio

from ops import FailingDatabase, Ops, run
from rig import TOKEN

from app.api.listener import handoff_for
from app.api.router import NOT_FOUND, classify
from app.core import failures

MESSAGE = FailingDatabase.MESSAGE


def test_the_503_has_no_marker_and_a_short_retry_after() -> None:
    answer = failures.DATABASE_UNAVAILABLE
    assert answer.status == 503
    assert answer.headers == {"retry-after": "30"}
    assert failures.error_class(answer) == ""


def test_a_database_error_on_the_listener_path_is_503_and_names_only_the_class() -> None:
    db = FailingDatabase()
    handoff, error = asyncio.run(handoff_for(db, TOKEN))
    assert handoff == failures.DATABASE_UNAVAILABLE  # an Answer, so no object is fetched
    assert error == "RuntimeError" and MESSAGE not in error and TOKEN not in error
    assert db.calls == 1


def test_a_listener_answer_logs_its_marker_as_the_error_class() -> None:
    ops = Ops()

    async def work() -> None:
        assert await handoff_for(ops.db, TOKEN) == (failures.UNKNOWN_TOKEN, "unknown_token")

    run(ops, work)


def test_only_an_unregistered_token_is_marked_unknown_token() -> None:
    assert failures.answer_headers(failures.UNKNOWN_TOKEN) == {
        "x-culvert": "unknown_token",
        "cache-control": "no-store",
    }
    assert failures.NOT_FOUND.headers == {}  # a path that is not a feed route stays bare
    assert classify("GET", f"/r/{TOKEN[:-1]}/x") == NOT_FOUND


def test_a_database_error_at_registration_refuses_the_connect_with_503() -> None:
    ops = Ops()
    ops.db = FailingDatabase()  # type: ignore[assignment]

    async def work() -> None:
        result = await ops.connect(ops.core())
        assert result.refused == failures.DATABASE_UNAVAILABLE
        assert result.error == "RuntimeError" and MESSAGE not in result.error

    asyncio.run(work())
