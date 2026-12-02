"""Changes to Mail: marks, moves, new mailboxes and drafts.

Every change goes the same way. The gate checks every target before anything changes, so a call with one
forbidden handle changes nothing. The journal records the message's state, the script runs, and the index is read
again until it shows the change or a few seconds pass. The answer says what the index shows, not what was asked,
because Mail does not always do what a script asks (on Gmail a scripted move added a label and kept INBOX).

Reply and forward drafts are built by mailgate as new drafts (``Re:`` or ``Fwd:``, recipients, quoted original),
because Mail's own reply and forward commands do not save a draft unless a window opens on screen. The original's
attachments are therefore not carried into a forward.
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path

from . import journal
from .backend import Summary
from .gate import Gate, Refused, Visible, make_handle

ADDRESS = re.compile(r"^[^@\s<>,;\"]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")
MAILBOX_NAME = re.compile(r"^[^/\x00-\x1f\x7f]{1,100}$")


def state(s: Summary | None) -> dict | None:
    if s is None:
        return None
    return {"mailboxes": list(s.mailboxes), "read": s.read, "flagged": s.flagged}


def _addresses(values: list[str] | None, name: str) -> list[str]:
    out = []
    for v in values or []:
        v = v.strip()
        if not ADDRESS.match(v):
            raise Refused(f"{name}: {v!r} is not an email address")
        out.append(v)
    return out


class Actions:
    # Gmail took more than 15 s to show a new label in the index during the live checks of 2 Dec 2026.
    WAIT_SECONDS = 30.0
    POLL_SECONDS = 0.5

    def __init__(self, gate: Gate, sleep: Callable[[float], None] = time.sleep, clock=time.monotonic):
        self.gate = gate
        self.backend = gate.backend
        self._sleep = sleep
        self._clock = clock

    def _wait(self, row: int, done: Callable[[Summary | None], bool]) -> Summary | None:
        deadline = self._clock() + self.WAIT_SECONDS
        current = self.backend.summary(row)
        while not done(current) and self._clock() < deadline:
            self._sleep(self.POLL_SECONDS)
            current = self.backend.summary(row)
        return current

    def _resolve_all(self, handles: list[str], capability: str) -> list[Visible]:
        if not handles:
            raise Refused("give at least one handle")
        limit = self.gate.policy.limits["max_page_size"]
        if len(handles) > limit:
            raise Refused(f"at most {limit} handles per call")
        return [self.gate.resolve(h, capability) for h in handles]

    # marks ----------------------------------------------------------------------------------------------------
    def mark(self, handles: list[str], read: bool | None = None, flagged: bool | None = None) -> list[dict]:
        if read is None and flagged is None:
            raise Refused("say what to change: read, flagged or both")
        targets = self._resolve_all(handles, "flag")
        results = []
        for seen in targets:
            s = seen.summary
            change = journal.before("mark", self.gate.profile.name, state(s), account=s.account, row=s.row,
                                    gid=s.gid, read=read, flagged=flagged)
            self.backend.mark(s.account, s.row, read, flagged)
            after = self._wait(s.row, lambda x: x is not None and (read is None or x.read == read)
                               and (flagged is None or x.flagged == flagged))
            ok = after is not None and (read is None or after.read == read) and (
                flagged is None or after.flagged == flagged)
            journal.after(change, "done" if ok else "not_seen", state(after))
            results.append({"handle": seen.handle, "read": after.read if after else None,
                            "flagged": after.flagged if after else None,
                            "outcome": "done" if ok else "Mail has not shown the change yet"})
        self.gate.forget()
        return results

    # moves ----------------------------------------------------------------------------------------------------
    def move(self, handles: list[str], to_mailbox: str, from_mailbox: str | None = None) -> list[dict]:
        targets = self._resolve_all(handles, "organize")
        accounts = {v.summary.account for v in targets}
        if len(accounts) != 1:
            raise Refused("move messages of one account per call")
        account = accounts.pop()
        target = self._organize_mailbox(account, to_mailbox)
        plans = []
        for seen in targets:
            boxes = list(seen.summary.mailboxes)
            if from_mailbox is not None:
                source = next((b for b in boxes if b == from_mailbox.strip().strip("/")
                               or b.upper() == from_mailbox.strip().upper() == "INBOX"), None)
                if source is None:
                    raise Refused(f"message {seen.handle} is not in {from_mailbox!r}; it is in {', '.join(boxes)}")
            elif len(boxes) == 1:
                source = boxes[0]
            else:
                raise Refused(f"message {seen.handle} is in {', '.join(boxes)}; say which one with from_mailbox")
            if source == target:
                raise Refused(f"message {seen.handle} is already in {target!r}")
            plans.append((seen, source))
        results = []
        for seen, source in plans:
            s = seen.summary
            change = journal.before("move", self.gate.profile.name, state(s), account=account, row=s.row, gid=s.gid,
                                    source=source, target=target)
            self.backend.move(account, s.row, source, target)
            after = self._wait(s.row, lambda x: x is None or target in x.mailboxes)
            if after is None:
                follow = [r for r in self.backend.rows_for_gid(s.gid, account) if r != s.row]
                after = self.backend.summary(follow[0]) if len(follow) == 1 else None
            if after is None:
                outcome = "Mail has not shown the message in its new mailbox yet"
            elif target in after.mailboxes and source not in after.mailboxes:
                outcome = "moved"
            elif target in after.mailboxes:
                outcome = (f"added to {target!r} and still in {source!r}: on Gmail, Mail's move adds the label and"
                           " keeps the old one; remove the old label in Mail if it should go")
            else:
                outcome = "Mail has not shown the message in its new mailbox yet"
            journal.after(change, outcome, state(after), new_row=after.row if after else None)
            seen_after = self.gate.check(after) if after is not None else None
            results.append({"handle": seen.handle, "new_handle": make_handle(after) if seen_after else None,
                            "mailboxes": list(after.mailboxes) if seen_after else None, "outcome": outcome})
        self.gate.forget()
        return results

    def _organize_mailbox(self, account: str, name: str) -> str:
        for mb, caps in self.gate.mailboxes(account):
            if mb.path == name.strip().strip("/") or (mb.path.upper() == name.strip().upper() == "INBOX"):
                if "organize" not in caps:
                    raise Refused(f"you may not move messages into {mb.path!r}")
                return mb.path
        raise Refused(f"there is no visible mailbox {name!r} in {account!r}; see mail_mailboxes")

    def create_mailbox(self, account: str, name: str, parent: str | None = None) -> dict:
        self.gate.mailboxes(account)  # refuses an invisible account
        name = name.strip()
        if not MAILBOX_NAME.match(name):
            raise Refused("a mailbox name has 1 to 100 characters and no '/' or control characters")
        if parent:
            parent_path = self._organize_mailbox(account, parent)
            path = f"{parent_path}/{name}"
        else:
            if "organize" not in self.gate.profile.accounts[account].capabilities:
                raise Refused(f"you may not create mailboxes in {account!r}")
            path = name
        if "organize" not in self.gate.profile.mailbox_capabilities(account, path):
            raise Refused(f"a mailbox {path!r} would not be visible to you under the policy, so it is not created")
        change = journal.before("create_mailbox", self.gate.profile.name, {}, account=account, path=path)
        created = self.backend.create_mailbox(account, path)
        journal.after(change, "created" if created else "already existed")
        self.gate.forget()
        return {"account": account, "mailbox": path, "outcome": "created" if created else "already existed"}

    # drafts ---------------------------------------------------------------------------------------------------
    def _draft_account(self, account: str):
        acct = next((a for a in self.gate.accounts() if a.name == account), None)
        if acct is None:
            raise Refused(f"there is no visible account named {account!r}; mail_accounts lists the ones you may use")
        if "draft" not in self.gate.profile.accounts[account].capabilities:
            raise Refused(f"you may not write drafts in {account!r}")
        if not acct.addresses:
            raise Refused(f"Mail reports no address for {account!r}, so a draft cannot name a sender")
        return acct

    def draft(self, account: str, to: list[str], subject: str, body: str, cc: list[str] | None = None,
              bcc: list[str] | None = None, action: str = "draft", **details) -> dict:
        acct = self._draft_account(account)
        to_, cc_, bcc_ = _addresses(to, "to"), _addresses(cc, "cc"), _addresses(bcc, "bcc")
        if not (to_ or cc_ or bcc_):
            raise Refused("a draft needs at least one recipient")
        if len(subject) > 500:
            raise Refused("the subject is longer than 500 characters")
        if len(body) > 200_000:
            raise Refused("the body is longer than 200,000 characters")
        newest = self.backend.newest_row()
        change = journal.before(action, self.gate.profile.name, {}, account=account,
                                recipients=len(to_) + len(cc_) + len(bcc_), **details)
        self.backend.save_draft(account, acct.addresses[0], subject, body, to_, cc_, bcc_)
        found = self._find_draft(account, subject, newest)
        journal.after(change, "saved", None, row=found.summary.row if found else None)
        self.gate.forget()
        return {
            "outcome": "saved in Drafts; nothing was sent",
            "handle": found.handle if found else None,
            "note": None if found else "Mail has not shown the draft yet, or Drafts is not visible to you",
        }

    def _find_draft(self, account: str, subject: str, newer_than: int) -> Visible | None:
        deadline = self._clock() + self.WAIT_SECONDS
        while True:
            size = self.gate.policy.limits["max_page_size"]
            for seen in self.gate.search(account=account, drafts=True, page_size=size):
                if seen.summary.row > newer_than and seen.summary.subject.strip() == subject.strip():
                    return seen
            if self._clock() >= deadline:
                return None
            self._sleep(self.POLL_SECONDS)

    def reply(self, handle: str, body: str, reply_all: bool = False) -> dict:
        seen, msg = self.gate.message(handle)
        if "draft" not in seen.capabilities:
            raise Refused("you may not draft a reply to this message under the active policy")
        s = seen.summary
        acct = self._draft_account(s.account)
        own = {a.lower() for a in acct.addresses}
        to = [s.sender_address] if s.sender_address else []
        cc: list[str] = []
        if reply_all:
            for raw in (*msg.to, *msg.cc):
                addr = _bare(raw)
                if addr and addr.lower() not in own and addr.lower() not in (x.lower() for x in to + cc):
                    cc.append(addr)
        subject = s.subject if s.subject.lower().startswith("re:") else f"Re: {s.subject}"
        when = s.date_received.strftime("%d %b %Y %H:%M") if s.date_received else "an earlier date"
        quoted = "\n".join("> " + line for line in msg.text.splitlines())
        text = f"{body}\n\nOn {when}, {s.sender_name or s.sender_address} wrote:\n{quoted}"
        return self.draft(s.account, to, subject, text, cc, action="draft_reply", source=handle)

    def forward(self, handle: str, to: list[str], body: str = "") -> dict:
        seen, msg = self.gate.message(handle)
        if "draft" not in seen.capabilities:
            raise Refused("you may not draft a forward of this message under the active policy")
        s = seen.summary
        subject = s.subject if s.subject.lower().startswith("fwd:") else f"Fwd: {s.subject}"
        when = s.date_received.strftime("%d %b %Y %H:%M") if s.date_received else ""
        header = (f"---------- Forwarded message ----------\nFrom: {s.sender_name} <{s.sender_address}>\n"
                  f"Date: {when}\nSubject: {s.subject}\nTo: {', '.join(msg.to)}\n")
        note = ""
        if msg.attachments:
            note = f"\n[The original had {len(msg.attachments)} attachment(s), not included in this draft.]\n"
        text = f"{body}\n\n{header}\n{msg.text}{note}" if body else f"{header}\n{msg.text}{note}"
        return self.draft(s.account, to, subject, text, action="draft_forward", source=handle)

    # attachments ----------------------------------------------------------------------------------------------
    def save_attachment(self, handle: str, name: str) -> dict:
        folder_setting = self.gate.policy.save_folder
        if not folder_setting:
            raise Refused("the policy names no save_folder, so attachments cannot be saved")
        seen, msg = self.gate.message(handle, 1)
        if "save" not in seen.capabilities:
            raise Refused("you may not save attachments of this message under the active policy")
        if name not in [a.name for a in msg.attachments]:
            raise Refused(f"the message has no attachment named {name!r}; see mail_attachments")
        folder = Path(folder_setting).expanduser().resolve()
        folder.mkdir(parents=True, exist_ok=True)
        base = safe_file_name(name)
        dest = folder / base
        stem, suffix = Path(base).stem, Path(base).suffix
        n = 1
        while dest.exists():
            n += 1
            dest = folder / f"{stem} ({n}){suffix}"
        if dest.resolve().parent != folder:
            raise Refused("that attachment name cannot be saved safely")
        change = journal.before("save_attachment", self.gate.profile.name, {}, account=seen.summary.account,
                                row=seen.summary.row, file=dest.name)
        data = self.backend.attachment_bytes(seen.summary.row, name)
        if data is not None:
            with open(dest, "xb") as fh:
                fh.write(data)
        else:
            self.backend.save_attachment_by_script(seen.summary.account, seen.summary.row, name, str(dest))
        saved = dest.exists()
        journal.after(change, "saved" if saved else "not_saved")
        if not saved:
            raise Refused("Mail did not save the attachment (it may not be downloaded yet)")
        return {"saved_to": str(dest), "size": dest.stat().st_size}

    def drafts(self, account: str, page: int = 1) -> list[Visible]:
        self._draft_account(account)
        return self.gate.search(account=account, drafts=True, page=page)


def safe_file_name(name: str) -> str:
    """A file name that stays inside its folder: no folders, no leading dot, no control characters, 150 at most."""
    name = unicodedata.normalize("NFC", name)
    name = re.sub(r"[\x00-\x1f\x7f/\\:]", "_", name).strip().lstrip(".")
    return (name or "attachment")[:150]


def _bare(raw: str) -> str:
    match = re.search(r"<([^<>]+)>", raw)
    return (match.group(1) if match else raw).strip()
