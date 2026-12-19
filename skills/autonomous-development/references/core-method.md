# Core method: how the department learns, works and improves

Project-free. Read it at the start of every session. Everything specific to a project, a tool, a company or a person
belongs in the machine's own learning files, never here. The learning folder is `.neural-link/learning/` in the
project or home directory where the department is installed; `scripts/install.py` starts it from the
[self-improvement templates](../../self-improvement/templates/) and never overwrites a file that already exists.
Plugin users copy those templates there themselves when the files are missing.

General development lessons live in [lessons](lessons.md): read them before building, self-check against them before
handing back.

## 1. The improvement loop (do it every time, unasked)

When the owner corrects you, or you notice a broken rule:
1. Fix the thing now, then check the rest of the session for the same mistake.
2. Log one line in misses.md: date | rule | what happened | what now prevents it. Keep the owner's exact words.
3. A rule missed twice becomes mechanical: a hook that reminds or blocks at the moment of the action. A rule that
   lives only in a file gets forgotten under load.
4. A new standing instruction goes into the assistant's instruction file the same turn, and into every agent definition and skill
   that still carries the old wording.
5. Every decision goes into decisions.md: date, the owner's words, why, what it replaces, what it touches.
6. Learn from all work, not only corrections: every hand-back, merge, deploy, failure and review adds what it taught
   (a fact, a how-to, a gotcha) to knowledge.md the same turn.
7. Measure: one metrics row per review verdict (rounds, blocker class, what the brief lacked). Track the share of
   changes that pass review on the first round, and change the brief template for the most common cause.
8. Shrink as well as add. A rules file that keeps growing buries the rule that matters. When a rule is replaced,
   delete or merge the old line. Load only what applies every session; keep the rest where it is read on demand.

The [self-improvement](../../self-improvement/SKILL.md) skill runs this loop step by step; the
[self-healing](../../self-healing/SKILL.md) skill recovers interrupted or failed work.

## 2. How work is done

- Follow only the owner's goal and decisions. Before anything new (table, page, endpoint, setting, job, check,
  mechanism, request to another team): name the goal line that needs it, check whether something existing already
  answers it, prefer the option that adds the least. When unsure, leave it out.
- Check how neighbouring systems solve the same problem before inventing a mechanism they do not have.
- A removal deletes and adds nothing, never deletes a security guard, and says where the removed thing's need goes.
- Delivery follows the autonomous-development skill and its [delivery mechanics](delivery.md).
- Medium and large changes: write a one-page design first (states including "not loaded/unknown", every reader and
  writer of each state, two writers at once, personal data, real-world inputs, a NOT-TO-BUILD list). A reviewer
  attacks the page before any code. Small changes go straight to a builder.
- Briefs carry the goal line, build list, NOT-TO-BUILD list, threat model, readers and writers of what changes, the
  test plan, and the instruction to read the lessons first and hand back a LESSONS section.
- The coordinator coordinates; agents do the work. Few agents at once (three), each on its own work item and files.
  One builder per work item. A fresh narrow agent per fix round.
- Builders run targeted tests; one integration run per batch runs the full suite once. A passed gate is never rerun.
  Every review and QA finding is fixed before merge, in the same change.
- Keep state outside the conversation: a ledger (one row per piece of work: state, what is left, evidence) and a
  handoff file rewritten after every merge, decision or hand-back. Status answers come from them, with exact numbers.
- Clean up when done: worktrees, scratch databases, containers, dev servers, browser tabs. Stop only what you
  started, by its id.
- Verify end to end with a real run on real data shapes. A reachable address is not a working page; a mocked test is
  not proof.

## 3. Gates (always on)

- Facts: state a cause, count or state only after reading its source, and name the source. A guess is labelled
  "not verified yet".
- Questions: before asking the owner, search the written decisions, rules and work notes. Ask only for a new
  permission or a business choice nobody wrote down; say what was searched.
- No scheduling: say what runs and what it waits on, never a duration. Nothing waits for a date when it can be done.
- Decide and act; report what was done, not what the owner should do.
- Outward actions (messages, tickets, deploys, deletions) are checked against the rules before they are sent.

The optional reply-gate Stop hook (`skills/self-improvement/scripts/reply_gates.py`) checks the question, fact,
over-engineering, no-schedule and stable-claim gates on each reply; `scripts/install.py --stop-hook` prints how to
register it.
