"""What can come from the phone. Apart from ``bus``, which needs a library only Linux has."""

from __future__ import annotations

from dataclasses import dataclass

WHATSAPP = "com.whatsapp"


@dataclass(frozen=True)
class Showing:
    """A notification as it is now, new or changed."""

    key: str  # Android's, the same for as long as it shows
    app: str
    title: str
    text: str
    app_name: str
    chat: bool  # a conversation: ``text`` is KDE Connect's list of its messages
    group: bool


@dataclass(frozen=True)
class Gone:
    key: str


@dataclass(frozen=True)
class Call:
    what: str  # ringing | missed | talking: the line is open, also while the user's own call still rings | ended
    number: str
    name: str


@dataclass(frozen=True)
class Sms:
    """A message of the phone's own store, or of WhatsApp's linked device: sent ones too, and those that came while nobody listened."""

    thread: int
    id: int
    number: str  # or a name, when a company sent it
    text: str
    at: float    # seconds
    mine: bool
    app: str = ""   # '' for a short message
    key: str = ""   # the app's own number for it, instead of ``thread`` and ``id``
    name: str = ""  # what the app calls the other person


@dataclass(frozen=True)
class Other:
    """A notification of an app that isn't on the list. Only that there was one."""


@dataclass(frozen=True)
class Reach:
    """Whether the phone can be reached. Sent once at the start, then on every change and once a minute."""

    here: bool


@dataclass(frozen=True)
class Shared:
    """A file the user sent from the phone, where KDE Connect put it."""

    url: str


class NoPhone(Exception):
    """KDE Connect or the phone isn't there. The message is a plain sentence."""
