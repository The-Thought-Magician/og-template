"""Folders, messages, flags and quota of a mailbox, against the test database.

Each test makes its own domain and mailbox, so the tests do not depend on each other. Each test
says in its name what must hold.
"""

import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI

from app.mailserver import accounts, storage
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailAccount, MailFolder

NOW = datetime(2027, 1, 1, tzinfo=UTC)
PASSWORD = "correct horse battery"
RAW = b"Subject: hi\r\n\r\nbody\r\n"  # 22 bytes


async def _mailbox(app: FastAPI, quota: int = 1_000_000) -> tuple[UUID, str]:
    domain = f"{secrets.token_hex(4)}.example"
    settings = MailserverSettings.model_validate(
        {"hostname": "mail.example.com", "account_quota_bytes": quota}
    )
    async with app.state.sessions() as session:
        await accounts.add_domain(session, domain)
        account = await accounts.create_account(session, f"ann@{domain}", PASSWORD, settings)
        await session.commit()
        return account.id, domain


# ---- names and flags, without a database ----


def test_inbox_in_any_case_is_inbox_and_other_folder_names_are_kept() -> None:
    assert storage.folder_name("inbox") == "INBOX"
    assert storage.folder_name("InBoX") == "INBOX"
    assert storage.folder_name("Projects") == "Projects"


def test_folder_name_is_stripped_and_a_valid_name_is_returned() -> None:
    assert storage.check_folder_name("  Projects 2026  ") == "Projects 2026"


@pytest.mark.parametrize(
    "name",
    ["", "   ", "INBOX", " inbox ", "a" * 256, "a/b", 'a"b', "a\\b", "a\nb", "a\x01b", "a\x7fb"],
)
def test_folder_name_that_is_empty_inbox_too_long_or_has_a_forbidden_character_is_refused(
    name: str,
) -> None:
    with pytest.raises(storage.StorageError):
        storage.check_folder_name(name)


def test_clean_flags_keeps_known_flags_once_and_sorted() -> None:
    assert storage.clean_flags(["\\Seen", "$Label", "\\Seen"]) == ["$Label", "\\Seen"]


def test_clean_flags_refuses_an_unknown_system_flag() -> None:
    with pytest.raises(storage.StorageError, match="not known"):
        storage.clean_flags(["\\Bogus"])


def test_recent_is_refused_from_a_client_and_allowed_when_the_server_sets_it() -> None:
    with pytest.raises(storage.StorageError, match="not known"):
        storage.clean_flags(["\\Recent"])
    assert storage.clean_flags(["\\Recent"], allow_recent=True) == ["\\Recent"]


@pytest.mark.parametrize("keyword", ["a b", "caf\u00e9", "a" * 65])
def test_keyword_with_a_character_or_length_not_allowed_is_refused(keyword: str) -> None:
    with pytest.raises(storage.StorageError, match="keyword flag"):
        storage.clean_flags([keyword])


# ---- folders ----


async def test_default_folders_are_made_once_and_keep_their_special_use(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        account = await session.get(MailAccount, account_id)
        assert account is not None
        folders = await storage.ensure_folders(session, account)
        names = {row.name: row.special_use for row in folders}
        assert names == {
            "INBOX": None,
            "Sent": "\\Sent",
            "Drafts": "\\Drafts",
            "Trash": "\\Trash",
            "Junk": "\\Junk",
            "Archive": "\\Archive",
        }
        again = await storage.ensure_folders(session, account)
        assert len(again) == 6


async def test_folder_lookup_ignores_case_for_inbox_and_refuses_a_missing_folder(
    app: FastAPI,
) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        assert (await storage.folder(session, account_id, "inbox")).name == "INBOX"
        with pytest.raises(storage.StorageError, match="no folder"):
            await storage.folder(session, account_id, "Missing")


async def test_create_folder_adds_it_and_refuses_a_second_with_the_same_name(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        row = await storage.create_folder(session, account_id, " Projects ")
        assert row.name == "Projects" and row.special_use is None
        with pytest.raises(storage.StorageError, match="already exists"):
            await storage.create_folder(session, account_id, "Projects")
        with pytest.raises(storage.StorageError, match="not allowed"):
            await storage.create_folder(session, account_id, "INBOX")
        await session.commit()


async def test_delete_folder_removes_it_and_gives_back_its_bytes(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        await storage.create_folder(session, account_id, "Old")
        await storage.append(session, account_id, "Old", RAW, (), NOW)
        await storage.append(session, account_id, "Old", RAW, (), NOW)
        account = await session.get(MailAccount, account_id)
        assert account is not None and account.used_bytes == 2 * len(RAW)
        await storage.delete_folder(session, account_id, "Old")
        assert account.used_bytes == 0
        with pytest.raises(storage.StorageError, match="no folder"):
            await storage.folder(session, account_id, "Old")
        await session.commit()


async def test_delete_folder_refuses_inbox_and_the_default_folders(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        for name in ("INBOX", "Sent"):
            with pytest.raises(storage.StorageError, match="cannot be deleted"):
                await storage.delete_folder(session, account_id, name)
        with pytest.raises(storage.StorageError, match="no folder"):
            await storage.delete_folder(session, account_id, "Nope")


# ---- messages ----


async def test_append_gives_the_next_uid_and_charges_the_quota(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        first = await storage.append(session, account_id, "INBOX", RAW, ("\\Seen", "$Tag"), NOW)
        second = await storage.append(session, account_id, "INBOX", RAW, (), NOW)
        assert (first.uid, second.uid) == (1, 2)
        assert first.flags == ["$Tag", "\\Seen"]
        assert second.modseq > first.modseq
        account = await session.get(MailAccount, account_id)
        assert account is not None and account.used_bytes == 2 * len(RAW)
        await session.commit()


async def test_append_without_a_date_uses_the_time_now(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        item = await storage.append(session, account_id, "INBOX", RAW, (), None)
        assert item.internal_date is not None
        assert abs(datetime.now(UTC) - item.internal_date) < timedelta(minutes=1)
        await session.commit()


async def test_append_into_a_full_mailbox_is_refused(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app, quota=len(RAW))
    async with app.state.sessions() as session:
        await storage.append(session, account_id, "INBOX", RAW, (), NOW)
        with pytest.raises(storage.StorageError, match="full"):
            await storage.append(session, account_id, "INBOX", RAW, (), NOW)


async def test_append_to_a_mailbox_or_folder_that_is_not_there_is_refused(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        with pytest.raises(storage.StorageError, match="does not exist"):
            await storage.append(session, uuid4(), "INBOX", RAW, (), NOW)
        with pytest.raises(storage.StorageError, match="no folder"):
            await storage.append(session, account_id, "Nope", RAW, (), NOW)


async def test_items_filter_by_uid_range_and_by_modseq(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        made = [await storage.append(session, account_id, "INBOX", RAW, (), NOW) for _ in range(3)]
        folder = await storage.folder(session, account_id, "INBOX")
        assert [m.uid for m in await storage.items(session, folder)] == [1, 2, 3]
        between = await storage.items(session, folder, first_uid=2, last_uid=3)
        assert [m.uid for m in between] == [2, 3]
        later = await storage.items(session, folder, after_modseq=made[0].modseq)
        assert [m.uid for m in later] == [2, 3]


async def test_index_rows_give_uid_modseq_and_flags_in_uid_order(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        first = await storage.append(session, account_id, "INBOX", RAW, ("\\Seen",), NOW)
        await storage.append(session, account_id, "INBOX", RAW, (), NOW)
        folder = await storage.folder(session, account_id, "INBOX")
        rows = await storage.index_rows(session, folder)
        assert [row.uid for row in rows] == [1, 2]
        assert rows[0] == storage.IndexRow(1, first.modseq, ["\\Seen"])
        assert rows[1].flags == []


async def test_counts_report_messages_unseen_and_the_next_uid(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        await storage.append(session, account_id, "INBOX", RAW, ("\\Seen",), NOW)
        await storage.append(session, account_id, "INBOX", RAW, (), NOW)
        folder = await storage.folder(session, account_id, "INBOX")
        numbers = await storage.counts(session, folder)
        assert numbers["messages"] == 2
        assert numbers["unseen"] == 1
        assert numbers["uidnext"] == 3
        assert numbers["uidvalidity"] == folder.uidvalidity
        assert numbers["highestmodseq"] >= 2


async def test_counts_of_a_folder_whose_mailbox_is_gone_are_refused(app: FastAPI) -> None:
    orphan = MailFolder(account_id=uuid4(), name="Lost", special_use=None, uidvalidity=1)
    async with app.state.sessions() as session:
        with pytest.raises(storage.StorageError, match="does not exist"):
            await storage.counts(session, orphan)


async def test_set_flags_replaces_adds_and_removes(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        await storage.append(session, account_id, "INBOX", RAW, ("\\Seen",), NOW)
        folder = await storage.folder(session, account_id, "INBOX")
        (item,) = await storage.items(session, folder)
        changed, modified = await storage.set_flags(
            session, account_id, [item], "replace", ["\\Flagged"]
        )
        assert item.flags == ["\\Flagged"] and changed == [item] and modified == []
        await storage.set_flags(session, account_id, [item], "add", ["\\Answered"])
        assert item.flags == ["\\Answered", "\\Flagged"]
        await storage.set_flags(session, account_id, [item], "remove", ["\\Flagged"])
        assert item.flags == ["\\Answered"]
        await session.commit()


async def test_set_flags_with_no_real_change_changes_nothing(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        await storage.append(session, account_id, "INBOX", RAW, ("\\Seen",), NOW)
        folder = await storage.folder(session, account_id, "INBOX")
        (item,) = await storage.items(session, folder)
        modseq = item.modseq
        changed, _ = await storage.set_flags(session, account_id, [item], "add", ["\\Seen"])
        assert changed == [] and item.modseq == modseq


async def test_set_flags_with_an_unknown_operation_is_refused(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        with pytest.raises(storage.StorageError, match="not known"):
            await storage.set_flags(session, account_id, [], "toggle", ["\\Seen"])


async def test_set_flags_skips_a_message_changed_after_unchanged_since(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        old = await storage.append(session, account_id, "INBOX", RAW, (), NOW)
        new = await storage.append(session, account_id, "INBOX", RAW, (), NOW)
        changed, modified = await storage.set_flags(
            session, account_id, [old, new], "add", ["\\Seen"], unchanged_since=old.modseq
        )
        assert changed == [old]
        assert modified == [new]
        assert new.flags == []


async def test_set_flags_refuses_a_message_of_another_mailbox(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    other_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        theirs = await storage.append(session, other_id, "INBOX", RAW, (), NOW)
        with pytest.raises(storage.StorageError, match="not in this mailbox"):
            await storage.set_flags(session, account_id, [theirs], "add", ["\\Seen"])


async def test_expunge_removes_messages_and_returns_their_uids_in_order(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        await storage.append(session, account_id, "INBOX", RAW, (), NOW)
        await storage.append(session, account_id, "INBOX", RAW, (), NOW)
        folder = await storage.folder(session, account_id, "INBOX")
        items = await storage.items(session, folder)
        uids = await storage.expunge(session, account_id, list(reversed(items)))
        assert uids == [1, 2]
        assert await storage.items(session, folder) == []
        account = await session.get(MailAccount, account_id)
        assert account is not None and account.used_bytes == 0
        await session.commit()


async def test_expunge_of_nothing_changes_nothing(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        account = await session.get(MailAccount, account_id)
        assert account is not None
        modseq = account.modseq
        assert await storage.expunge(session, account_id, []) == []
        assert account.modseq == modseq


async def test_expunge_refuses_a_message_of_another_mailbox(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    other_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        theirs = await storage.append(session, other_id, "INBOX", RAW, (), NOW)
        with pytest.raises(storage.StorageError, match="not in this mailbox"):
            await storage.expunge(session, account_id, [theirs])


async def test_copy_gives_new_uids_in_the_target_and_keeps_the_source(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        await storage.create_folder(session, account_id, "Copies")
        source = await storage.append(session, account_id, "INBOX", RAW, ("\\Seen",), NOW)
        pairs = await storage.copy(session, account_id, [source], "Copies")
        (source_uid, new) = pairs[0]
        assert source_uid == 1 and new.uid == 2
        assert new.flags == ["\\Seen"] and new.raw == RAW
        target = await storage.folder(session, account_id, "Copies")
        assert [m.uid for m in await storage.items(session, target)] == [2]
        folder = await storage.folder(session, account_id, "INBOX")
        assert [m.uid for m in await storage.items(session, folder)] == [1]
        account = await session.get(MailAccount, account_id)
        assert account is not None and account.used_bytes == 2 * len(RAW)
        await session.commit()


async def test_copy_into_a_mailbox_without_room_is_refused(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app, quota=len(RAW))
    async with app.state.sessions() as session:
        source = await storage.append(session, account_id, "INBOX", RAW, (), NOW)
        with pytest.raises(storage.StorageError, match="full"):
            await storage.copy(session, account_id, [source], "Archive")


async def test_copy_to_a_folder_that_is_not_there_is_refused(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        source = await storage.append(session, account_id, "INBOX", RAW, (), NOW)
        with pytest.raises(storage.StorageError, match="no folder"):
            await storage.copy(session, account_id, [source], "Nope")


async def test_copy_refuses_a_message_of_another_mailbox(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    other_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        theirs = await storage.append(session, other_id, "INBOX", RAW, (), NOW)
        with pytest.raises(storage.StorageError, match="not in this mailbox"):
            await storage.copy(session, account_id, [theirs], "Archive")


async def test_move_takes_the_messages_out_of_the_source(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        source = await storage.append(session, account_id, "INBOX", RAW, (), NOW)
        pairs = await storage.move(session, account_id, [source], "Archive")
        assert [uid for uid, _ in pairs] == [1]
        archive = await storage.folder(session, account_id, "Archive")
        assert [m.uid for m in await storage.items(session, archive)] == [2]
        folder = await storage.folder(session, account_id, "INBOX")
        assert await storage.items(session, folder) == []
        account = await session.get(MailAccount, account_id)
        assert account is not None and account.used_bytes == len(RAW)
        await session.commit()


async def test_move_works_in_a_full_mailbox_because_it_takes_no_new_room(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app, quota=len(RAW))
    async with app.state.sessions() as session:
        source = await storage.append(session, account_id, "INBOX", RAW, (), NOW)
        await storage.move(session, account_id, [source], "Archive")
        archive = await storage.folder(session, account_id, "Archive")
        assert len(await storage.items(session, archive)) == 1
        await session.commit()


async def test_move_refuses_a_message_of_another_mailbox_and_moves_nothing(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    other_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        own = await storage.append(session, account_id, "INBOX", RAW, (), NOW)
        theirs = await storage.append(session, other_id, "INBOX", RAW, (), NOW)
        await session.commit()
    async with app.state.sessions() as session:
        with pytest.raises(storage.StorageError, match="not in this mailbox"):
            await storage.move(session, account_id, [own, theirs], "Archive")
    async with app.state.sessions() as session:
        folder = await storage.folder(session, account_id, "INBOX")
        assert [m.uid for m in await storage.items(session, folder)] == [own.uid]


async def test_lock_account_of_a_mailbox_that_is_not_there_is_refused(app: FastAPI) -> None:
    async with app.state.sessions() as session:
        with pytest.raises(storage.StorageError, match="does not exist"):
            await storage.lock_account(session, uuid4())
