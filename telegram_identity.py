"""
Mapping a Telegram button press to an accountable person.

THE QUESTION THIS ANSWERS
-------------------------
The bot posts alerts into one shared chat. If a "mark contacted" button
existed, would a press identify WHO pressed it?

**Yes. Telegram's callback payload carries the presser's identity.**

An inline keyboard button with `callback_data` produces a `callback_query`
update, and that object has a `from` field which is a Telegram User:

    {"callback_query": {
        "id": "...",
        "from": {"id": 123456789, "is_bot": false,
                 "first_name": "Dana", "username": "dana_h"},
        "message": {...},
        "data": "contact:<listing_id>"}}

`from.id` is the pressing user, not the chat. It is present and correct
in a group chat, and it is stable for the life of the account. So the
premise "a button press may not identify a user" is false for
callback_query specifically — it IS true for a plain message in a shared
chat, where you cannot tell who typed what without parsing `from` off
each message, and it is true for channel posts.

WHERE IT GENUINELY FAILS, AND WHAT WE DO
----------------------------------------
Three real cases where identity is absent or useless:

  1. **Anonymous group admins.** A user posting as the group in a
     supergroup produces a callback whose `from` is the group's
     anonymous-admin bot id (`GroupAnonymousBot`), not the person.
  2. **Channel context.** Callbacks originating in a channel carry
     `sender_chat` instead of a usable per-person `from`.
  3. **An unbound Telegram account.** Identity is present but corresponds
     to no user in this system — a new hire, someone's second device
     account, or a stranger who was added to the chat.

In all three, `resolve_actor()` returns a REFUSAL, and the caller must
answer the callback with the reason and record nothing. An anonymous
state change is worse than no state change: it looks like accountability
and provides none. This is the same rule contact_status enforces — there
is no code path that writes a transition without a user.

HOW BINDING WORKS
-----------------
An admin sets `telegram_user_id` on an account (Users page). One Telegram
id maps to at most one account; users.set_telegram_id refuses a duplicate,
because a shared identity would make every attribution through it
ambiguous.

To find someone's id: have them message the bot once, then read
`message.from.id` from `getUpdates`. `describe_unbound()` below turns an
unrecognised press into exactly that instruction, including the id, so an
admin can bind it without leaving the chat.

WHAT IS DELIBERATELY NOT BUILT YET
----------------------------------
**No inline button is sent, and no callback receiver exists.** This module
is the resolution half only. The transport is an open deployment
question that is not ours to decide unilaterally:

  * A **webhook** needs a public HTTPS URL. The dashboard binds
    0.0.0.0:8000 on a private network with no TLS and no public name.
  * **Long polling** (`getUpdates`) needs a process that runs
    continuously and owns the update cursor. The dashboard's background
    thread could do it, but then the CLI and the dashboard would compete
    for the same cursor and silently eat each other's updates.

Both are answerable; neither should be chosen without the client saying
where this runs. Until then, marking contacted happens in the dashboard,
where the actor is the session user and identity is not in question.

See tests/test_telegram_identity.py.
"""
from typing import Dict, Optional

# Telegram's own bot account for anonymous group admins. A callback whose
# sender is this is a real human deliberately hiding behind the group.
GROUP_ANONYMOUS_BOT_ID = 1087968824

REFUSAL_ANONYMOUS = "anonymous_admin"
REFUSAL_NO_SENDER = "no_sender"
REFUSAL_IS_BOT = "is_bot"
REFUSAL_UNBOUND = "unbound"
REFUSAL_INACTIVE = "inactive_account"


class ActorResolution:
    """The outcome of trying to name a person behind a button press.

    Either `user` is set, or `refusal` is — never both, never neither.
    `message` is written to be shown to the presser in Telegram's
    callback answer toast, so it says what to do next rather than merely
    what went wrong.
    """

    def __init__(self, user=None, refusal: Optional[str] = None,
                 message: str = "", telegram_user_id: Optional[int] = None):
        self.user = user
        self.refusal = refusal
        self.message = message
        self.telegram_user_id = telegram_user_id

    @property
    def ok(self) -> bool:
        return self.user is not None

    def to_dict(self) -> Dict:
        return {
            "ok": self.ok,
            "refusal": self.refusal,
            "message": self.message,
            "telegram_user_id": self.telegram_user_id,
            "user_id": self.user.id if self.user else None,
            "username": self.user.username if self.user else None,
        }


def resolve_actor(callback_query: Dict, user_store) -> ActorResolution:
    """Name the person behind a callback_query, or refuse.

    NEVER returns a placeholder actor. Every failure path is a refusal
    the caller must surface and act on by recording nothing.
    """
    sender = (callback_query or {}).get("from") or {}
    sender_chat = (callback_query or {}).get("sender_chat")

    if sender_chat and not sender.get("id"):
        return ActorResolution(
            refusal=REFUSAL_NO_SENDER,
            message=("This button was pressed from a channel, which does not "
                     "identify a person. Mark the lead in the dashboard "
                     "instead — nothing was recorded."))

    telegram_id = sender.get("id")
    if telegram_id is None:
        return ActorResolution(
            refusal=REFUSAL_NO_SENDER,
            message=("Telegram did not say who pressed this. Nothing was "
                     "recorded. Mark the lead in the dashboard."))

    if telegram_id == GROUP_ANONYMOUS_BOT_ID:
        return ActorResolution(
            refusal=REFUSAL_ANONYMOUS, telegram_user_id=telegram_id,
            message=("You pressed this as an anonymous group admin, so "
                     "Telegram did not tell us who you are. Nothing was "
                     "recorded. Turn off anonymous posting for yourself, or "
                     "mark the lead in the dashboard."))

    if sender.get("is_bot"):
        return ActorResolution(
            refusal=REFUSAL_IS_BOT, telegram_user_id=telegram_id,
            message="A bot cannot be accountable for contacting a seller.")

    user = user_store.by_telegram_id(telegram_id)
    if user is None:
        return ActorResolution(
            refusal=REFUSAL_UNBOUND, telegram_user_id=telegram_id,
            message=describe_unbound(telegram_id, sender))

    if not user.active:
        return ActorResolution(
            refusal=REFUSAL_INACTIVE, telegram_user_id=telegram_id,
            message=(f"The account {user.username!r} linked to this Telegram "
                     "user is deactivated. Nothing was recorded."))

    return ActorResolution(user=user, telegram_user_id=telegram_id)


def describe_unbound(telegram_id: int, sender: Dict) -> str:
    """Turn an unrecognised press into instructions an admin can act on.

    Includes the numeric id, because the alternative is an admin going
    off to run getUpdates to find something we already have in hand.
    """
    handle = sender.get("username")
    name = sender.get("first_name") or "This Telegram account"
    who = f"@{handle}" if handle else name
    return (f"{who} is not linked to a user account, so nothing was "
            f"recorded. An admin can link it on the dashboard's Users page: "
            f"set the Telegram id to {telegram_id}.")


def parse_callback_data(data: str) -> Optional[Dict]:
    """Parse `action:listing_id` from a button's callback_data.

    Telegram caps callback_data at 64 bytes, which is why the payload is
    an action and an id rather than anything structured. Returns None for
    anything unrecognised — a malformed payload must not be guessed at.
    """
    if not isinstance(data, str) or ":" not in data:
        return None
    action, _, listing_id = data.partition(":")
    action = action.strip()
    listing_id = listing_id.strip()
    if not action or not listing_id:
        return None
    return {"action": action, "listing_id": listing_id}
