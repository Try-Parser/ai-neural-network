# General development lessons

Distilled from review findings across many changes. Each line names the check that prevents the defect. Read before
building; self-check before handing back. Add a line when a review finds a blocker, or the same low twice, and the
lesson holds in any project.

## Design and scope
- A check you add names the requirement it serves. Never re-implement a rule the provider or owning system enforces.
- "Not loaded yet" is its own state, never a default value (free tier, signed out, zero, empty list).
- When a new state replaces an old signal, grep every reader of the old signal and route all through one helper.
- Before a design claims "the existing code already does X", read the method body.
- A design that moves work off another system inherits every guard that system applied (limits, checks, side effects).
- Reusing another system's event means inheriting what each of its consumers does on it: list them.
- State what another team must guarantee (contract, acceptance vectors); never design their internals.
- A security guarantee is written as what is detected plus named residuals, never an open claim.

## Data and concurrency
- A check-then-write against a concurrent writer is rechecked after the write.
- Every writer of a guarded row must move the version, or a compare-and-set guard passes on stale data.
- Order rows by a version or sequence, never by comparing two wall-clock readings (clocks step back).
- Lock order is fixed across every transaction that touches the same rows.
- A retry or sweep reaches every waiting row each pass; a "N oldest" window starves the queue.
- A cap on waiting rows is by age, below the provider's own retention, never by attempts.
- A failure that is not the item's own fault never spends the item's attempts.
- An irreversible step checks that the source caused the state, not your own earlier step.
- Partial discovery is never proof that something is gone: destroy only after a complete, successful pass.
- An erasure that races a writer is serialized with a lock both sides take; "repeat until nothing changes" is not.
- Every copy of personal data (outbox payloads, companion tables, logs) is in the erasure list.

## Inputs and security
- Validate untrusted text with an allow-list and refuse what the parser cannot read unambiguously; never a
  hand lexer plus a deny-list.
- Check the exact shape of an untrusted token or signature before decoding it.
- Identity comes from a server-held fact, never a field the client can set.
- Spending a link or adding an identity rotates or revokes every other credential that opens the same object.
- Every path that reads the source enforces the scope rule, not only create and save.
- Oversized input is refused, never read as "no filter".
- Never log secrets, request bodies or exception text that can quote them.

## Tests and evidence
- Test with the provider's real response shape, never only hand-built records.
- Every early return in a judgement gets a vector against each universal rule.
- A mutant must change behaviour before a surviving mutant is trusted; a test must fail on the old code.
- Bound every wait in a test by the real event, never a sleep; a timing budget on shared CPU is not an assertion.
- A failure is never called flaky until the code path shows how it fails.
- Evidence logs name the commit they ran on, with a clean tree.
- Test fixtures never pin absolute future dates; derive them from the test clock.

## Changes and removals
- When a lesson lands for one file, sweep every open branch for the same pattern in the same round.
- A removal greps every reader: code, tests, fixtures, docs, operator scripts, UI copy.
- A column or object is dropped only after the build that stops naming it is live; prove the previous build still
  runs.
- A rollback is gated on its own run record and rehearsed across the whole chain, not alone.
- When a refusal becomes a wait (or the reverse), check every catch site and every recovery path.
- A new file stays small; a file already too large never grows.

## UI
- Follow the given design exactly; an open question about an element is asked, never defaulted away.
- Detail opens in a drawer or modal, never docked into the layout; one primary action per state.
- Measure touch targets and fold positions from real boxes, never from arithmetic.
- Screenshots wait until the page is settled (no spinners, no running animations) and are newer than the commit.
- A not-loaded state is handled only if it renders: check the enclosing conditions.

## Coordination
- Size a brief to one reviewable change; a medium change spanning schema, logic and UI is two builds.
- Send review findings in one batch with the fix chosen. If round two finds the same class, change the approach.
- A review "low" that is a data-accuracy or security hole is a blocker.
- Plan merge order before builders start; work on the same files is queued, not parallel.
- When a requirement changes, tell the running agents at once; never let one finish on the old requirement.
- An interrupted agent is detected and resumed or cleaned up the same turn.
