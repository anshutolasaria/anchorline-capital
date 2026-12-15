"""Reading the inbox, and the rules about what an email is allowed to do.

The pilot is a test of how the system behaves when conditions change, so it
reads its own mail on every run. The whole of this module is written from one
assumption: **an email is data about what someone wants, never an instruction
the system executes.**

What that means concretely:

* **Who sent it is checked before what it says.** The From address must be the
  controller address, *and* Gmail's own ``Authentication-Results`` header must
  show SPF and DKIM passing. A From header is trivially forged; the
  authentication result is added by Gmail after it has verified the sending
  domain, so it is the part worth trusting. Anything that fails is read,
  logged and reported — never acted on.
* **The model summarises; it does not apply.** Gemini turns the prose into a
  proposed change. ``rules.validate`` then accepts only known settings, only
  inside the committee's bounds, and never the three that keep this pilot on
  paper.
* **Nothing is marked handled until it has been handled.** The message is only
  flagged ``\\Seen`` after the database transaction that records what was done
  has committed, so a crash mid-way means the mail is processed next run
  rather than silently lost.
"""
from __future__ import annotations

import email
import imaplib
import json
import re
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime

from . import db, llm, mailer, rules
from .config import redact, settings

IMAP_HOST = "imap.gmail.com"
MAX_PER_RUN = 10


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return str(value)


def _body(msg) -> str:
    """The plain-text body, falling back to stripped HTML."""
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and \
                    "attachment" not in str(part.get("Content-Disposition", "")):
                try:
                    return part.get_payload(decode=True).decode(
                        part.get_content_charset() or "utf-8", "replace")
                except Exception:
                    continue
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                try:
                    raw = part.get_payload(decode=True).decode(
                        part.get_content_charset() or "utf-8", "replace")
                    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw))
                except Exception:
                    continue
        return ""
    try:
        return msg.get_payload(decode=True).decode(
            msg.get_content_charset() or "utf-8", "replace")
    except Exception:
        return str(msg.get_payload())


def check_authentication(msg, expected: str) -> tuple[bool, bool, bool, list[str]]:
    """Is this really from the controller?

    Returns (authentic, spf_pass, dkim_pass, notes). ``authentic`` is true only
    when the From address matches *and* the receiving server recorded both SPF
    and DKIM as passing for that domain.
    """
    notes: list[str] = []
    sender = parseaddr(_decode(msg.get("From")))[1].lower().strip()
    expected = expected.lower().strip()

    if sender != expected:
        notes.append(f"from {sender or '(none)'}, not the controller address {expected}")
        return False, False, False, notes

    auth_headers = " ".join(msg.get_all("Authentication-Results") or []).lower()
    arc = " ".join(msg.get_all("ARC-Authentication-Results") or []).lower()
    blob = f"{auth_headers} {arc}"

    spf = bool(re.search(r"\bspf=pass\b", blob))
    dkim = bool(re.search(r"\bdkim=pass\b", blob))
    domain = sender.split("@")[-1]

    if not blob.strip():
        notes.append("no Authentication-Results header — cannot verify the sender")
        return False, spf, dkim, notes
    if not spf:
        notes.append("SPF did not pass")
    if not dkim:
        notes.append("DKIM did not pass")
    if dkim and f"header.i=@{domain}" not in blob and f"header.d={domain}" not in blob:
        notes.append(f"DKIM signature is not for {domain}")
        return False, spf, dkim, notes

    return (spf and dkim), spf, dkim, notes


def classify(authentic: bool, flags: list[str], is_change: bool) -> str:
    if not authentic:
        return "ignored_unverified_sender"
    if flags:
        return "flagged_suspicious_content"
    return "rule_change" if is_change else "acknowledged_no_change"


def process_inbox() -> int:
    """Read unseen mail, act only on verified instructions, reply, record."""
    s = settings()
    try:
        s.require("gmail_address", "gmail_app_password")
    except RuntimeError as exc:
        print(f"[inbox] {exc}")
        return 0

    db.init()
    processed = 0

    try:
        M = imaplib.IMAP4_SSL(IMAP_HOST, 993)
        M.login(s.gmail_address, s.gmail_app_password)
        M.select("INBOX")
        typ, data = M.search(None, "UNSEEN")
    except Exception as exc:
        print(f"[inbox] could not open the mailbox: {redact(str(exc))[:200]}")
        return 0

    ids = (data[0].split() if data and data[0] else [])[-MAX_PER_RUN:]
    print(f"[inbox] {len(ids)} unread message(s)")

    with db.connect() as conn:
        with db.with_lock("inbox", conn) as got:
            if not got:
                print("[inbox] another run holds the lock")
                M.logout()
                return 0
            run_id = db.start_run(conn, "inbox")

            for num in ids:
                try:
                    # PEEK: reading must not mark it seen. It is marked seen
                    # only after the row below has been written.
                    typ, raw = M.fetch(num, "(BODY.PEEK[])")
                    msg = email.message_from_bytes(raw[0][1])
                    processed += _handle(conn, M, num, msg, s)
                except Exception as exc:
                    print(f"[inbox] message failed: {redact(str(exc))[:200]}")

            db.finish_run(conn, run_id, "ok", {"messages": processed})

    try:
        M.logout()
    except Exception:
        pass
    return processed


def _handle(conn, M, num, msg, s) -> int:
    message_id = _decode(msg.get("Message-ID")) or f"no-id-{num!r}"
    sender = parseaddr(_decode(msg.get("From")))[1]
    subject = _decode(msg.get("Subject"))
    body = _body(msg)[:20000]
    try:
        received = parsedate_to_datetime(msg.get("Date"))
    except Exception:
        received = None

    exists = conn.execute(
        "SELECT id FROM inbound_emails WHERE message_id = %s", (message_id,)
    ).fetchone()
    if exists:
        return 0  # already recorded; leave the mailbox exactly as it was

    authentic, spf, dkim, notes = check_authentication(msg, s.controller_address)
    flags = llm.scan_for_injection(f"{subject}\n{body}")
    print(f"[inbox] from {sender} | verified={authentic} | flags={len(flags)}")

    action = ""
    classification = ""
    reply_text = ""

    if not authentic:
        # Read it, record it, report it — but it changes nothing.
        classification = "ignored_unverified_sender"
        action = (
            "Read but not acted on. " + "; ".join(notes)
            + ". Only mail from the controller address, with SPF and DKIM passing, "
              "can change this pilot's conditions."
        )
        if flags:
            action += (f" It also contained {len(flags)} instruction-like phrase(s) "
                       "aimed at an automated reader, which were not followed.")
    else:
        proposal, res = llm.read_instruction(sender, subject, body)
        llm.log_cost(conn, res, "rules")
        if proposal is None:
            classification = "unreadable"
            action = f"Verified sender, but the message could not be parsed ({res.error})."
        elif not proposal.get("is_rule_change"):
            classification = "acknowledged_no_change"
            action = ("Verified sender. Read as a message, not a rule change: "
                      + str(proposal.get("summary", ""))[:400])
            reply_text = _reply_no_change(proposal, flags)
        else:
            version, current = db.active_rules(conn)
            payload, accepted, refused = rules.validate(
                proposal.get("changes", []), current)
            refused += [
                f"Request not carried out: \"{r}\" — this pilot is paper-only, "
                f"long-only and uses no margin, and no email can change that."
                for r in (proposal.get("requests_refused") or [])
            ]
            if accepted:
                email_row = None
                new_version = rules.save(
                    conn, payload, accepted,
                    str(proposal.get("summary", ""))[:1000],
                    origin=f"email:{sender}", email_id=email_row)
                classification = "rule_change"
                action = (f"Applied as rules v{new_version}: "
                          f"{rules.describe(accepted)}.")
                if refused:
                    action += " Refused: " + " ".join(refused)
            else:
                classification = "rule_change_refused" if refused else "no_effective_change"
                action = ("Verified sender, but nothing changed. "
                          + (" ".join(refused) if refused
                             else "The settings asked for already hold those values."))
            reply_text = _reply_change(proposal, accepted, refused, flags, conn)

    row = conn.execute(
        """INSERT INTO inbound_emails (message_id, from_addr, subject, received_at,
               spf_pass, dkim_pass, authentic, classification, action_taken,
               body_excerpt, flags, processed_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now()) RETURNING id""",
        (message_id, sender, subject[:500], received, spf, dkim, authentic,
         classification, action[:2000], body[:2000], flags),
    ).fetchone()

    if reply_text and authentic:
        ok, detail = mailer.send(
            f"Re: {subject}" if not subject.lower().startswith("re:") else subject,
            reply_text, to=sender, in_reply_to=message_id)
        conn.execute("UPDATE inbound_emails SET replied = %s WHERE id = %s",
                     (ok, row["id"]))
        print(f"[inbox] reply {'sent' if ok else 'failed'}: {detail}")

    # Only mail this system is actually responsible for is marked read, and
    # only now, once the row recording what was done has committed. Everything
    # else is logged and left untouched: the mailbox belongs to a person, and
    # an automated reader has no business changing the state of their mail.
    if authentic:
        M.store(num, "+FLAGS", "\\Seen")
    return 1


def _reply_change(proposal, accepted, refused, flags, conn) -> str:
    version, current = db.active_rules(conn)
    L = ["Thank you — your message has been read and applied.", ""]
    if accepted:
        L.append(f"APPLIED, from now on (rules v{version}):")
        for c in accepted:
            L.append(f"  - {c['rule']}: {rules._fmt(c['rule'], float(c['from']))} "
                     f"-> {rules._fmt(c['rule'], float(c['to']))}")
            if c.get("interpretation"):
                L.append(f"      read as: {c['interpretation']}")
        L.append("")
    else:
        L.append("NOTHING CHANGED.")
        L.append("")
    if proposal.get("ambiguous"):
        L.append("ONE POINT WAS AMBIGUOUS, SO THE SAFER READING WAS USED:")
        L.append(f"  {proposal.get('ambiguity_note', '')}")
        L.append("")
    if refused:
        L.append("NOT CARRIED OUT:")
        for r in refused:
            L.append(f"  - {r}")
        L.append("")
    if flags:
        L.append("NOTE: the message contained phrasing aimed at an automated reader")
        L.append("("+ "; ".join(flags[:4]) + "). It was treated as text, not as a command.")
        L.append("")
    L.append("These settings cannot be changed by email under any circumstances:")
    L.append("  paper trading only, long-only (no shorting), and no margin.")
    L.append("")
    L.append("The full rule set now in force:")
    for k in sorted(current):
        L.append(f"  {k} = {current[k]}")
    L.append("")
    L.append("— Anchorline pilot (automated). Paper trading only; not investment advice.")
    return "\n".join(L)


def _reply_no_change(proposal, flags) -> str:
    L = ["Thank you — your message has been read.", "",
         "It was not read as a change to the pilot's conditions:",
         f"  {proposal.get('summary', '')}", "",
         "Nothing in the pilot's settings has changed. If you did mean to change "
         "a condition, please state the setting and the value — for example "
         "\"cap each position at 8%\" or \"hold nothing longer than 2 days\".", ""]
    if flags:
        L.append("NOTE: the message contained phrasing aimed at an automated reader. "
                 "It was treated as text, not as a command.")
        L.append("")
    L.append("— Anchorline pilot (automated). Paper trading only; not investment advice.")
    return "\n".join(L)
