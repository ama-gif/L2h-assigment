import threading

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

POSTGRES_LOCK_ID = 80422177


class RunCoordinator:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.local_lock = threading.Lock()

    def acquire(self) -> Connection | None | bool:
        if self.engine.dialect.name == "postgresql":
            connection = self.engine.connect()
            acquired = connection.execute(
                text("SELECT pg_try_advisory_lock(:lock_id)"), {"lock_id": POSTGRES_LOCK_ID}
            ).scalar_one()
            if acquired:
                return connection
            connection.close()
            return False
        return None if self.local_lock.acquire(blocking=False) else False

    def release(self, lock: Connection | None | bool) -> None:
        if isinstance(lock, Connection):
            try:
                lock.execute(
                    text("SELECT pg_advisory_unlock(:lock_id)"), {"lock_id": POSTGRES_LOCK_ID}
                )
            finally:
                lock.close()
        elif lock is None:
            self.local_lock.release()
