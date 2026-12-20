"""An instance's identity in its two stores: the object's own storage and the D1 `instances` row.

The object's storage is authoritative for the secret hash and a tombstone. D1 is authoritative for
bans and limit overrides, which an operator sets. Each side heals the other, so losing one store
never opens a takeover window.
"""

from dataclasses import replace

from app.config import Secrets, Settings
from app.core import bans, failures, instances
from app.core.database import Database
from app.core.identity import hashes_equal
from app.core.instances import Instance
from app.core.storage import KeyValue
from app.services import limits
from app.services.limits import Overrides
from app.utils.security import ip_hash as hash_ip

KEY_SECRET_HASH = "secret_hash"
KEY_TOMBSTONE = "tombstone"
KEY_LAST_DAY = "last_connected_day"
KEY_TOKEN_HASH = "token_hash"
KEY_REGISTERED = "registered_day"
KEY_IP = "last_ip_hash"
KEY_BANNED = "banned"
KEY_OVERRIDES = ("ovr_streams", "ovr_requests", "ovr_bytes")
KEY_TOMBSTONED_DAY = "tombstoned_day"
KEY_TOMBSTONED_AT = "tombstoned_at"
KEY_LAST_CONNECT_AT = "last_connect_at"


class Registry:
    def __init__(self, store: KeyValue, db: Database, settings: Settings, secrets: Secrets) -> None:
        self._store = store
        self._db = db
        self._settings = settings
        self._secrets = secrets
        self.degraded = False  # the last D1 comparison failed, so the next one should come soon

    @property
    def tombstoned(self) -> bool:
        return self._store.get(KEY_TOMBSTONE) == "1"

    @property
    def banned(self) -> bool:
        return self._store.get(KEY_BANNED) == "1"

    @property
    def token_hash(self) -> str | None:
        return self._store.get(KEY_TOKEN_HASH)

    @property
    def last_ip_hash(self) -> str | None:
        return self._store.get(KEY_IP)

    def has_secret(self, secret_hash: str) -> bool:
        """True when `secret_hash` is the one this object already stores."""
        stored = self._store.get(KEY_SECRET_HASH)
        return stored is not None and hashes_equal(stored, secret_hash)

    def overrides(self) -> Overrides:
        streams, requests, nbytes = (self._store.get(key) for key in KEY_OVERRIDES)
        return Overrides(
            int(streams) if streams else None,
            int(requests) if requests else None,
            int(nbytes) if nbytes else None,
        )

    def _adopt_overrides(self, row: Instance) -> None:
        values = (row.streams_override, row.daily_requests_override, row.daily_bytes_override)
        for key, value in zip(KEY_OVERRIDES, values, strict=True):
            current = self._store.get(key) or ""
            wanted = "" if value is None else str(value)
            if current != wanted:
                self._store.put(key, wanted)

    def _set_banned(self, banned: bool) -> None:
        if self.banned != banned:
            self._store.put(KEY_BANNED, "1" if banned else "0")

    def _row(self, token_hash: str, banned: bool) -> Instance:
        """The row this object would write, from its own storage."""
        stored = self.overrides()
        return Instance(
            token_hash=token_hash,
            secret_hash=self._store.get(KEY_SECRET_HASH) or instances.BLANK_HASH,
            registered_day=self._store.get(KEY_REGISTERED) or self._store.get(KEY_LAST_DAY) or "",
            last_connected_day=self._store.get(KEY_LAST_DAY) or "",
            tombstone=self.tombstoned,
            banned=banned,
            last_ip_hash=self._store.get(KEY_IP),
            streams_override=stored.streams,
            daily_requests_override=stored.requests,
            daily_bytes_override=stored.bytes,
            tombstoned_day=self._store.get(KEY_TOMBSTONED_DAY),
        )

    def client_hash(self, client_ip: str) -> str | None:
        return hash_ip(client_ip, self._secrets.ip_hash_secret) if client_ip else None

    async def authenticate(
        self, token_hash: str, secret_hash: str, today: str, client_ip: str, now: float
    ) -> failures.Answer | None:
        """Check a connect. Returns the refusal, or None once the identity is in both stores."""
        if self._settings.quotas.kill_switch:
            return limits.kill_switch_answer(self._settings)
        ip = self.client_hash(client_ip)
        if self.tombstoned:
            await self._heal_tombstone(token_hash)
            return failures.EXPIRED
        stored = self._store.get(KEY_SECRET_HASH)
        if stored is None:
            return await self._register(token_hash, secret_hash, today, ip, now)
        if not hashes_equal(stored, secret_hash):
            return failures.SECRET_REJECTED
        return await self.reconcile(token_hash, today, ip, connected=True)

    async def _register(
        self, token_hash: str, secret_hash: str, today: str, ip: str | None, now: float
    ) -> failures.Answer | None:
        """First connect, or one after the object's storage was lost: D1 decides what is allowed."""
        row = await instances.lookup(self._db, token_hash)
        banned = await bans.is_banned(self._db, token_hash, ip)
        if row is None:
            if banned:
                return limits.limited_answer(now)
            if ip is None and not self._settings.development:
                return failures.UNAVAILABLE
            limit = self._settings.quotas.registrations_per_ip_day
            if not await instances.register(self._db, token_hash, secret_hash, today, ip, limit):
                # No row written: one that appeared meanwhile is left as it is, else the limit refused.
                appeared = await instances.lookup(self._db, token_hash)
                if appeared is None:
                    return limits.limited_answer(now)
                if appeared.tombstone:
                    self._store_tombstone(appeared.tombstoned_day or today)
                    return failures.EXPIRED
                if not hashes_equal(appeared.secret_hash, secret_hash):
                    return failures.SECRET_REJECTED
            self._store.put(KEY_REGISTERED, today)
        elif row.tombstone:
            self._store_tombstone(row.tombstoned_day or today)
            return failures.EXPIRED
        elif not hashes_equal(row.secret_hash, secret_hash):
            return failures.SECRET_REJECTED
        else:
            self._store.put(KEY_REGISTERED, row.registered_day)
            self._adopt_overrides(row)
            if row.last_connected_day != today or (ip and ip != row.last_ip_hash):
                await instances.touch(self._db, token_hash, today, ip)
            if row.banned != banned:
                await instances.set_banned(self._db, token_hash, banned)
        self._store.put(KEY_TOKEN_HASH, token_hash)
        self._store.put(KEY_SECRET_HASH, secret_hash)
        self._store.put(KEY_LAST_DAY, today)
        if ip is not None:
            self._store.put(KEY_IP, ip)
        self._set_banned(banned)
        return None

    async def reconcile(
        self, token_hash: str, today: str, ip: str | None, connected: bool
    ) -> failures.Answer | None:
        """Compare the D1 row with the object's storage and fix whichever side is behind.

        A D1 failure on a known instance is not fatal: the object is authoritative, and the next
        connect or daily check tries again.
        """
        self.degraded = False
        try:
            row = await instances.lookup(self._db, token_hash)
            banned = await bans.is_banned(self._db, token_hash, ip or self.last_ip_hash)
            if ip is not None and connected:
                self._store.put(KEY_IP, ip)
            if connected and self._store.get(KEY_LAST_DAY) != today:
                self._store.put(KEY_LAST_DAY, today)
            if row is None:
                await instances.write_row(self._db, self._row(token_hash, banned))
            elif row.tombstone:
                self._store_tombstone(row.tombstoned_day or today)
                return failures.EXPIRED
            else:
                if not hashes_equal(row.secret_hash, self._store.get(KEY_SECRET_HASH) or ""):
                    await instances.set_secret_hash(
                        self._db, token_hash, self._store.get(KEY_SECRET_HASH) or ""
                    )
                self._adopt_overrides(row)
                seen_ip = self.last_ip_hash if connected else None
                if connected and (row.last_connected_day != today or seen_ip != row.last_ip_hash):
                    await instances.touch(self._db, token_hash, today, seen_ip)
                if row.banned != banned:
                    await instances.set_banned(self._db, token_hash, banned)
            self._set_banned(banned)
        except Exception:
            self.degraded = True
        return None

    def _store_tombstone(self, day: str) -> None:
        self._store.put(KEY_TOMBSTONE, "1")
        self._store.put(KEY_TOMBSTONED_DAY, day)

    async def _heal_tombstone(self, token_hash: str) -> None:
        """Put the tombstone back in D1 if the row is gone or does not carry it."""
        try:
            row = await instances.lookup(self._db, token_hash)
            if row is None:
                await instances.write_row(self._db, self._row(token_hash, False))
            elif not row.tombstone:
                await instances.tombstone(
                    self._db, token_hash, self._store.get(KEY_TOMBSTONED_DAY) or ""
                )
        except Exception:
            return

    async def store_secret(self, new_hash: str) -> bool:
        """D1 first, the object's storage last: a failure leaves what the object accepts unchanged."""
        old_hash = self._store.get(KEY_SECRET_HASH)
        token_hash = self.token_hash
        if old_hash is None or token_hash is None or self.tombstoned:
            return False
        try:
            await instances.set_secret_hash(self._db, token_hash, new_hash)
        except Exception:
            return False
        try:
            self._store.put(KEY_SECRET_HASH, new_hash)
        except Exception:
            try:
                await instances.set_secret_hash(self._db, token_hash, old_hash)
            except Exception:
                pass  # D1 stays ahead of the object, which keeps the old secret
            return False
        return True

    async def expire(self, today: str, now: float) -> None:
        """Delete the registration and keep a tombstone, in D1 first and then in the object."""
        token_hash = self.token_hash
        if token_hash is None:
            return
        row = await instances.lookup(self._db, token_hash)
        if row is None:
            await instances.write_row(
                self._db, replace(self._row(token_hash, False), tombstone=True)
            )
        await instances.tombstone(self._db, token_hash, today)
        self._store.delete_all()
        self._store.put(KEY_TOKEN_HASH, token_hash)
        self._store.put(KEY_TOMBSTONE, "1")
        self._store.put(KEY_TOMBSTONED_DAY, today)
        self._store.put(KEY_TOMBSTONED_AT, repr(now))

    async def purge(self) -> None:
        """Forget a tombstone after TOMBSTONE_RETENTION_DAYS: the address can be claimed again."""
        token_hash = self.token_hash
        if token_hash is not None:
            await instances.delete_tombstone(self._db, token_hash)
        self._store.delete_all()
