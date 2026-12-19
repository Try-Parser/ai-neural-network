#!/usr/bin/env python3
"""Opt-in Stop hook: project-free gates on the reply about to be sent.

Blocks the stop once with a reminder when the last reply asks the owner a question, states a guess as a cause,
recommends new machinery, quotes a duration, or calls something stable without proof. A second stop in the same
chain passes, so it never loops. Any error passes silently so a broken hook never blocks work.

Register it yourself as a Stop hook command: python -I '<installed-skill>/scripts/reply_gates.py' || true
(`scripts/install.py install --assistant claude ... --stop-hook` prints the entry with the path quoted for you).
"""
import json
import os
import re
import stat
import sys

ASKING = re.compile(
    r"(?i)(shall i\b|should i\b|do you want|would you like|which (?:do you|one|option)|can you confirm|"
    r"is it ok|okay to|want me to|your call|which do you want|do you prefer|let me know if)")
QUESTION_REMINDER = (
    "QUESTION GATE: your reply asks the owner a question. First search the written decisions, rules, ledger and "
    "handoff. If they answer it, act and report instead. Ask only for a new permission or a business choice nobody "
    "wrote down, and say in one line what you searched.")

GUESSING = re.compile(
    r"(?i)(most likely|probably|looks (?:load|unrelated|flaky|like)|likely (?:load|flaky|unrelated|caused)|"
    r"should be fine|i (?:think|believe|assume)|presumably|seems to be|must be (?:load|flaky)|"
    r"\b(?:flaky|load-dependent|load-induced)\b)")
FACT_REMINDER = (
    "FACT GATE: your reply states a cause or count as a guess. Check the fact (code path, log line, live state) and "
    "name its source, or say 'not verified yet' and what you are checking.")

SCHEDULING = re.compile(
    r"(?i)((?:\b(?:about|around|roughly)|~)\s*\d+\s*(?:min(?:ute)?s?|hours?|h)\b|"
    r"\btakes?\s+(?:about\s+)?\d+\s*(?:min(?:ute)?s?|hours?|h)\b|\b\d+\s*-\s*\d+\s*(?:hours?|h)\b|"
    r"\bwill likely (?:finish|land) (?:tomorrow|early tomorrow)\b)")
SCHEDULE_REMINDER = (
    "NO-SCHEDULE GATE: your reply quotes a duration. Say what runs and what it truly waits on, never a time plan.")

PROPOSING = re.compile(
    r"(?i)(recommend|i'd go|i lean|i suggest|my pick|best option|propose)[^.\n]{0,160}"
    r"\b(new|separate|dedicated|extra|own)\s+(topic|table|column|page|endpoint|setting|job|check|contract|"
    r"mapping|service|mechanism|queue|login|ticket|flag|switch)")
OVERENGINEERING_REMINDER = (
    "OVER-ENGINEERING GATE: your reply recommends something new. Name the goal line that needs it, check whether "
    "something existing already answers it, and prefer the option that adds the least. If not clearly needed, drop it.")

STABLE_CLAIM = re.compile(
    r"(?i)\b(?:is|are|now|it's|its|looks|everything(?:'s| is)?)\s+(?:stable|working(?: properly| fine| now)?|"
    r"good to share|shareable|ready to share|all good)\b")
STABLE_PROOF = re.compile(
    r"(?i)\b(?:delivered|sent)\b[^.\n]{0,60}\b(?:repl(?:y|ies)|answers?)\b|\breplies? (?:sent|delivered)\b")
STABLE_REMINDER = (
    "STABLE GATE: your reply calls something stable or working. Say it only with live evidence of real use end to "
    "end; otherwise say what is proven and what is not yet.")


# Only the newest part of a transcript can hold the last reply; reading all of a huge file would stall the stop.
TAIL_BYTES = 2 * 1024 * 1024


def transcript_tail(transcript_path):
    """Decoded lines from the last TAIL_BYTES of the transcript. Only a regular file is read: a FIFO or device could
    block the stop."""
    if not stat.S_ISREG(os.stat(transcript_path).st_mode):
        return []
    descriptor = os.open(transcript_path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(descriptor, "rb") as transcript:
        status = os.fstat(transcript.fileno())
        if not stat.S_ISREG(status.st_mode):
            return []
        start = max(0, status.st_size - TAIL_BYTES)
        transcript.seek(start)
        if start:
            transcript.readline()  # the first line is cut part-way through
        return [line.decode("utf-8", errors="replace") for line in transcript.read(TAIL_BYTES).splitlines()]


def last_assistant_text(transcript_path):
    """Text of the newest assistant message with text in a JSONL transcript; empty when unreadable."""
    text = ""
    try:
        lines = transcript_tail(transcript_path)
    except (OSError, ValueError):
        return ""
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get("type") != "assistant":
            continue
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, list):
            parts = [part["text"] for part in content
                     if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)]
            if any(parts):
                text = "\n".join(parts)
    return text


def reason_for(text):
    """The reminder for the first gate the reply trips, or None."""
    tail = text[-1200:]
    if "?" in tail and ASKING.search(tail):
        return QUESTION_REMINDER
    if GUESSING.search(text[-3000:]):
        return FACT_REMINDER
    if PROPOSING.search(text[-4000:]):
        return OVERENGINEERING_REMINDER
    if SCHEDULING.search(text[-3000:]):
        return SCHEDULE_REMINDER
    if STABLE_CLAIM.search(text[-3000:]) and not STABLE_PROOF.search(text[-3000:]):
        return STABLE_REMINDER
    return None


def decide(payload):
    """Hook decision for one Stop payload, or None to let the stop pass."""
    if not isinstance(payload, dict) or payload.get("stop_hook_active"):
        return None
    transcript = payload.get("transcript_path")
    reason = reason_for(last_assistant_text(transcript)) if isinstance(transcript, str) and transcript else None
    return {"decision": "block", "reason": reason} if reason else None


def main(stdin=sys.stdin, stdout=sys.stdout):
    try:
        # Bytes in, so an odd console encoding can never break the read.
        decision = decide(json.loads(getattr(stdin, "buffer", stdin).read()))
        if decision:
            stdout.write(json.dumps(decision) + "\n")
    except Exception:
        # A broken hook must never block work.
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
