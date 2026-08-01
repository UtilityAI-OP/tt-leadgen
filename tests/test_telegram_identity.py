"""
Can a Telegram button press be attributed to a person?

Yes — callback_query carries `from`, which identifies the presser even in
a shared group chat. These tests pin the resolution, and pin that every
case where identity is absent or useless results in a REFUSAL rather than
an anonymous state change.
"""
import pytest

import telegram_identity as ti
from users import UserStore


@pytest.fixture
def store(tmp_path):
    return UserStore(data_dir=str(tmp_path))


def callback(from_user=None, **kw):
    payload = {"id": "cb1", "data": "contact:L1"}
    if from_user is not None:
        payload["from"] = from_user
    payload.update(kw)
    return payload


def test_a_bound_user_resolves(store):
    user = store.create("dana", "correct-horse-battery")
    store.set_telegram_id(user.id, 123456789)
    result = ti.resolve_actor(
        callback({"id": 123456789, "is_bot": False, "first_name": "Dana"}),
        store)
    assert result.ok
    assert result.user.username == "dana"


def test_identity_is_present_even_in_a_shared_chat(store):
    """The premise 'a shared chat may not identify the presser' is false
    for callback_query: `from` is the person, not the chat."""
    user = store.create("dana", "correct-horse-battery")
    store.set_telegram_id(user.id, 123456789)
    payload = callback({"id": 123456789, "is_bot": False},
                       message={"chat": {"id": -100987, "type": "supergroup"}})
    assert ti.resolve_actor(payload, store).ok


def test_an_unbound_telegram_user_is_refused_with_instructions(store):
    store.create("dana", "correct-horse-battery")
    result = ti.resolve_actor(
        callback({"id": 999, "is_bot": False, "username": "stranger"}), store)
    assert not result.ok
    assert result.refusal == ti.REFUSAL_UNBOUND
    # The admin is given the id, rather than being sent to run getUpdates
    # for something we already have in hand.
    assert "999" in result.message
    assert "@stranger" in result.message


def test_an_anonymous_group_admin_is_refused(store):
    """A user posting as the group produces GroupAnonymousBot, not the
    person. Recording that as a contact would name nobody."""
    result = ti.resolve_actor(
        callback({"id": ti.GROUP_ANONYMOUS_BOT_ID, "is_bot": True}), store)
    assert not result.ok
    assert result.refusal == ti.REFUSAL_ANONYMOUS
    assert "anonymous" in result.message.lower()


def test_a_channel_press_is_refused(store):
    result = ti.resolve_actor(
        callback(None, sender_chat={"id": -100987, "type": "channel"}), store)
    assert not result.ok
    assert result.refusal == ti.REFUSAL_NO_SENDER


def test_a_missing_sender_is_refused(store):
    result = ti.resolve_actor(callback(None), store)
    assert not result.ok
    assert result.refusal == ti.REFUSAL_NO_SENDER


def test_a_bot_cannot_be_accountable(store):
    result = ti.resolve_actor(callback({"id": 555, "is_bot": True}), store)
    assert not result.ok
    assert result.refusal == ti.REFUSAL_IS_BOT


def test_a_deactivated_account_is_refused(store):
    store.create("boss", "correct-horse-battery", role="admin")
    user = store.create("dana", "correct-horse-battery")
    store.set_telegram_id(user.id, 123)
    store.set_active(user.id, False)
    result = ti.resolve_actor(callback({"id": 123, "is_bot": False}), store)
    assert not result.ok
    assert result.refusal == ti.REFUSAL_INACTIVE


def test_a_refusal_never_carries_a_user(store):
    """Structural: there is no path that returns both, and no path that
    returns a placeholder actor."""
    for payload in (callback(None),
                    callback({"id": ti.GROUP_ANONYMOUS_BOT_ID, "is_bot": True}),
                    callback({"id": 999, "is_bot": False})):
        result = ti.resolve_actor(payload, store)
        assert result.user is None
        assert result.refusal is not None
        assert result.to_dict()["user_id"] is None


def test_every_refusal_tells_the_presser_nothing_was_recorded(store):
    """A silent no-op would leave someone believing the lead was marked."""
    for payload in (callback(None),
                    callback({"id": ti.GROUP_ANONYMOUS_BOT_ID, "is_bot": True}),
                    callback({"id": 999, "is_bot": False})):
        message = ti.resolve_actor(payload, store).message.lower()
        assert "nothing was recorded" in message or "cannot be accountable" in message


# --- callback payload -------------------------------------------------

def test_callback_data_parses():
    assert ti.parse_callback_data("contact:L1") == {"action": "contact",
                                                    "listing_id": "L1"}


def test_malformed_callback_data_is_not_guessed_at():
    for bad in ("", None, "contact", ":L1", "contact:", 42):
        assert ti.parse_callback_data(bad) is None


# --- what is deliberately absent --------------------------------------

def test_no_button_is_sent_and_no_receiver_exists():
    """The transport is an open deployment question (public HTTPS webhook
    vs long polling). Until it is answered, nothing sends a button and
    nothing listens for a press — so there is no half-built path that
    looks like it works."""
    import inspect

    import telegram_client

    source = inspect.getsource(telegram_client)
    assert "reply_markup" not in source
    assert "inline_keyboard" not in source

    import dashboard
    paths = [r.path for r in dashboard.app.routes if hasattr(r, "path")]
    # /api/users/{id}/telegram is the ADMIN BINDING endpoint and is
    # expected. What must not exist is a receiver: a webhook or a
    # callback sink, either of which implies a transport decision that
    # has not been made.
    receivers = [p for p in paths
                 if "webhook" in p or "callback" in p or p.endswith("/telegram/updates")]
    assert receivers == [], (
        f"a callback receiver appeared ({receivers}) without the transport "
        "decision being made"
    )
