import asyncio
from dataclasses import dataclass, field

from fastapi import WebSocket


@dataclass
class Connection:
    participant_id: str
    display_name: str
    websocket: WebSocket


@dataclass
class _RoomState:
    connections: dict[str, Connection] = field(default_factory=dict)


class ConnectionManager:
    def __init__(self) -> None:
        self._rooms: dict[str, _RoomState] = {}
        self._lock = asyncio.Lock()

    async def join(
        self,
        room_id: str,
        participant_id: str,
        display_name: str,
        websocket: WebSocket,
        max_participants: int,
    ) -> list[Connection]:
        async with self._lock:
            state = self._rooms.setdefault(room_id, _RoomState())
            if len(state.connections) >= max_participants:
                raise RoomFullError
            existing = list(state.connections.values())
            state.connections[participant_id] = Connection(
                participant_id=participant_id,
                display_name=display_name,
                websocket=websocket,
            )
            return existing

    async def leave(self, room_id: str, participant_id: str) -> list[Connection]:
        async with self._lock:
            state = self._rooms.get(room_id)
            if state is None:
                return []
            state.connections.pop(participant_id, None)
            remaining = list(state.connections.values())
            if not state.connections:
                self._rooms.pop(room_id, None)
            return remaining

    async def peers(self, room_id: str, participant_id: str) -> list[Connection]:
        async with self._lock:
            state = self._rooms.get(room_id)
            if state is None:
                return []
            return [
                conn
                for pid, conn in state.connections.items()
                if pid != participant_id
            ]

    async def get(self, room_id: str, participant_id: str) -> Connection | None:
        async with self._lock:
            state = self._rooms.get(room_id)
            if state is None:
                return None
            return state.connections.get(participant_id)


class RoomFullError(Exception):
    pass


manager = ConnectionManager()
