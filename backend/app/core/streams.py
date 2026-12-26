"""One listener request on the instance socket: its state, ids and byte accounting. Sizes only."""

from collections import deque
from dataclasses import dataclass
from enum import StrEnum

from app.contract import MAX_STREAM_ID

CANCELLED_MEMORY = 256


class StreamState(StrEnum):
    OPEN = "open"  # req sent, no res yet
    HEADED = "headed"  # res received, no body frame yet
    BODY = "body"  # at least one binary frame received
    DRAINING = "draining"  # app ended; listener still has buffered bytes
    ENDED = "ended"


@dataclass
class Stream:
    id: int
    method: str
    state: StreamState = StreamState.OPEN
    status: int = 0  # the origin's status once `res` arrived
    received: int = 0  # payload bytes the app has sent
    drained: int = 0  # payload bytes written to the listener
    acked: int = 0  # payload bytes reported to the app in ack frames
    opened_at: float = 0.0  # when the stream opened, for the lifetime cap
    app_at: float = 0.0  # when the app last sent a frame for this stream
    window_at: float = 0.0  # start of the current stall window
    window_drained: int = 0  # `drained` when that window started

    @property
    def unacked(self) -> int:
        """Bytes the app has sent that no ack covers yet, as the app counts them."""
        return self.received - self.acked

    @property
    def unreported(self) -> int:
        """Bytes drained to the listener that no ack has reported."""
        return self.drained - self.acked


class StreamTable:
    """The streams open on the current socket. Ids start at 1 and rise on each socket."""

    def __init__(self, next_id: int = 1) -> None:
        self._streams: dict[int, Stream] = {}
        self._cancelled: deque[int] = deque(maxlen=CANCELLED_MEMORY)
        self.next_id = next_id

    def __len__(self) -> int:
        return len(self._streams)

    def __contains__(self, stream_id: int) -> bool:
        return stream_id in self._streams

    def get(self, stream_id: int) -> Stream | None:
        return self._streams.get(stream_id)

    def open(self, method: str) -> Stream:
        if self.next_id > MAX_STREAM_ID:
            raise OverflowError("stream ids exhausted on this socket")
        stream = Stream(self.next_id, method)
        self._streams[stream.id] = stream
        self.next_id += 1
        return stream

    def close(self, stream_id: int, cancelled: bool = False) -> None:
        """End a stream. A cancelled id is remembered so in-flight frames for it are dropped."""
        stream = self._streams.pop(stream_id, None)
        if stream is not None:
            stream.state = StreamState.ENDED
        if cancelled:
            self._cancelled.append(stream_id)

    def was_cancelled(self, stream_id: int) -> bool:
        return stream_id in self._cancelled

    def all(self) -> list[Stream]:
        return list(self._streams.values())

    def reset(self) -> None:
        """A new socket: drop every stream and restart the ids."""
        self._streams.clear()
        self._cancelled.clear()
        self.next_id = 1
