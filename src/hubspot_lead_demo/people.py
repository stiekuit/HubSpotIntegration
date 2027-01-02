"""Who can sign in, and what each role may do. Passwords are stored as salted scrypt hashes."""

import hashlib
import hmac
import secrets
from dataclasses import dataclass

from .store import Row, Store

ROLES = {"viewer": "Looks at every page, and changes nothing",
         "reviewer": "Scores enquiries, and edits, approves, rejects and deletes drafts",
         "admin": "Does all of that, and manages people and settings"}
GUEST = "guest"  # one sign-in for the public, with GUEST_PASSWORD
OWNER = "admin"  # signs in with ADMIN_PASSWORD, so nobody can lock everyone out
MIN_PASSWORD = 12
MAX_PASSWORD = 200


@dataclass(frozen=True)
class Person:
    id: str  # empty for the owner
    name: str
    role: str
    version: str  # changes with the password, which ends the sessions made before

    @property
    def guest(self) -> bool:
        return self.id == GUEST

    @property
    def fixed(self) -> bool:
        """The password is a setting on the server, so nobody can change it on the page."""
        return not self.id or self.guest

    def may(self, role: str) -> bool:
        order = list(ROLES)
        return order.index(self.role) >= order.index(role)


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=5)
    return f"{salt.hex()}${digest.hex()}"


NOBODY = hash_password(secrets.token_hex())


def matches(password: str, stored: str) -> bool:
    return hmac.compare_digest(hash_password(password, bytes.fromhex(stored.split("$")[0])), stored)


def tidy(name: str) -> str:
    return " ".join(name.split())[:60]


class People:
    def __init__(self, store: Store, owner_password: str, guest_password: str = "") -> None:
        self._store = store
        self._owner_password = owner_password
        self._guest_password = guest_password

    def _owner(self) -> Person | None:
        if not self._owner_password:
            return None
        version = hashlib.sha256(self._owner_password.encode()).hexdigest()
        return Person("", OWNER, "admin", version)

    def _guest(self) -> Person | None:
        if not self._guest_password:
            return None
        version = hashlib.sha256(self._guest_password.encode()).hexdigest()
        return Person(GUEST, GUEST, "viewer", version)

    def sign_in(self, name: str, password: str) -> Person | None:
        name, password = tidy(name).casefold(), password[:MAX_PASSWORD]
        if name == OWNER:
            good = hmac.compare_digest(password.encode(), self._owner_password.encode())
            return self._owner() if good else None
        if name == GUEST and self._guest_password:
            good = hmac.compare_digest(password.encode(), self._guest_password.encode())
            return self._guest() if good else None
        row = self._store.user_named(name)
        # An unknown name takes as long as a known one, so guessing finds no names.
        good = matches(password, row["password"] if row else NOBODY)
        return _person(row) if row and good else None

    def knows(self, name: str) -> bool:
        name = tidy(name).casefold()
        return name in (OWNER, GUEST) or self._store.user_named(name) is not None

    def find(self, person_id: str) -> Person | None:
        """Read on every request, so a new role or a removal counts at once."""
        if not person_id:
            return self._owner()
        if person_id == GUEST:
            return self._guest()
        row = self._store.user(person_id)
        return _person(row) if row else None


def _person(row: Row) -> Person:
    return Person(row["id"], row["name"], row["role"], row["version"])
