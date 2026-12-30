import asyncio
from typing import Any

from app.core import failures
from app.core.pending import ENDED_MEMORY, PendingTable


def new_head() -> asyncio.Future[Any]:
    return asyncio.new_event_loop().create_future()


def test_the_same_id_on_two_epochs_is_two_requests() -> None:
    table = PendingTable()
    old = table.add(1, 1, new_head())
    new = table.add(2, 1, new_head())
    assert table.get(1, 1) is old and table.get(2, 1) is new


def test_head_resolution_is_once_and_a_second_answer_is_ignored() -> None:
    table = PendingTable()
    item = table.add(1, 1, new_head())
    assert table.resolve_head(item, failures.TIMEOUT)
    assert not table.resolve_head(item, failures.ORIGIN_ERROR)
    assert item.head.result() == failures.TIMEOUT


def test_a_stale_item_resolves_and_drops_nothing_of_its_successor() -> None:
    table = PendingTable()
    stale = table.add(1, 1, new_head())
    assert table.drop(stale) is None and not table.is_live(stale)
    successor = table.add(1, 1, new_head())  # the same key, a different request
    assert not table.resolve_head(stale, failures.ORIGIN_ERROR)
    assert table.drop(stale) is None
    assert table.is_live(successor) and not successor.head.done()


def test_drop_runs_release_once_and_hands_back_the_writer() -> None:
    table = PendingTable()
    released: list[int] = []
    item = table.add(1, 1, new_head())
    item.release = lambda: released.append(1)
    item.writer = "writer"
    assert table.drop(item) == "writer"
    assert table.drop(item) is None
    assert released == [1] and table.get(1, 1) is None


def test_failed_endings_are_remembered_once_and_the_oldest_is_evicted() -> None:
    async def scenario() -> None:
        table = PendingTable()
        loop = asyncio.get_running_loop()
        ids = []
        for n in range(ENDED_MEMORY + 1):
            item = table.add(1, n, loop.create_future())
            ids.append(table.watch(item))
            table.drop(item, "stalled")
        assert table.take_outcome(ids[0]) == ""  # evicted
        assert table.take_outcome(ids[1]) == "stalled"
        assert table.take_outcome(ids[1]) == ""  # answered once

    asyncio.run(scenario())


def test_a_normal_ending_is_not_remembered() -> None:
    async def scenario() -> None:
        table = PendingTable()
        item = table.add(1, 1, asyncio.get_running_loop().create_future())
        identity = table.watch(item)
        table.drop(item)
        assert table.take_outcome(identity) == ""

    asyncio.run(scenario())
