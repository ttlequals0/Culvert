"""A D1 error on the listener or connect path answers 503 and carries only the exception class."""

import asyncio

from ops import FailingDatabase, Ops, run
from rig import TOKEN

from app.api.listener import handoff_for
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


def test_a_listener_answer_without_an_error_names_its_marker() -> None:
    ops = Ops()

    async def work() -> None:
        assert await handoff_for(ops.db, TOKEN) == (failures.NOT_FOUND, "")

    run(ops, work)


def test_a_database_error_at_registration_refuses_the_connect_with_503() -> None:
    ops = Ops()
    ops.db = FailingDatabase()  # type: ignore[assignment]

    async def work() -> None:
        result = await ops.connect(ops.core())
        assert result.refused == failures.DATABASE_UNAVAILABLE
        assert result.error == "RuntimeError" and MESSAGE not in result.error

    asyncio.run(work())
