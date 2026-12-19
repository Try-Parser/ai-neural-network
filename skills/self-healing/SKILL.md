---
name: self-healing
description: Detect and recover interrupted, failed or stale work without waiting to be asked. Use when an agent or session fails, is killed, loses its connection or ends "completed" without a report; after a context reset; when orphaned processes or low machine resources show up; when a routine step fails; and before reporting any state.
---

# Self-healing

Recover the same turn you notice the problem, then tell the owner in one line what happened and what you did.
Stop only what you started, by its id; never kill by name or command-line pattern. This applies the
[core method](../autonomous-development/references/core-method.md); the learning files are in
`.neural-link/learning/` of the install target.

## An agent or session is interrupted, failed, or "completed" without a report
1. Read its last report or output, if any.
2. Check what it left: pushed heads (`git ls-remote`), its worktree (`git status`, unpushed commits), scratch
   databases, containers, dev servers and log/status files it wrote.
3. Decide:
   - finished but did not report: collect the evidence yourself and continue the pipeline;
   - unfinished with useful pushed work: resume it with a narrow message, or relaunch a fresh agent from its last
     pushed head with only what is left;
   - nothing useful: clean up its leftovers.
4. Never start a duplicate of work that may still be running; check first.
5. Tell the owner in one line, and update the ledger and handoff.

## After a context reset or a new session
Re-read handoff.md and ledger.md (and the run's [checkpoint](../autonomous-development/references/checkpoint.md)
state for work in progress) before acting. Check live state (running agents, branch heads, remote jobs) against
them; the files may be behind. Never replay a push, merge or external trigger that may already have happened: look
for its recorded id first.

## Orphaned processes of dead sessions
At session start and when the machine is slow, list shells, wait loops, test runners and dev servers whose parent
session is gone. Stop only those you can tie to a dead session of yours, by id. Anything you cannot tie to a session
stays; say so.

## Machine resources low
Before adding load (a test run, a build, another agent), read free memory and CPU. When they are low: stop runs a
fix round has made stale, cut to targeted tests, stop containers nothing uses, run heavy steps one at a time. Never
start more heavy runs than the machine can hold.

## A routine authorized step failed
Retry once with the authorization stated and any new evidence. If it fails again with the same error, stop that
approach, record the blocker with its evidence, tell the owner in one line, and continue independent work. A
disconnect (network, tool server, browser) is not a failure: reconnect and resume.

## A permission denial
A denial is a stop. Never route around it with another tool, script or relay. Say what was denied and what it
blocks; continue with work that does not need it.

## Stale state
Before reporting a state (a merge, a deploy, a test result, a setting, a count), re-read it from its live source and
name the source. A value from an earlier read is labelled with its time, or "not verified yet".
