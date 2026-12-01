# Main-session rules (Herdr fleet)

A main session manages, monitors and delegates. Its context is the most expensive one: every turn re-reads it,
and every file or log it dumps brings the next compact closer. Hand execution to subagents, which start empty.

- **Subagents write code and tests** (`Agent`, not a fork). The main session keeps decisions, short reads,
  git/gh, communication, its state file and a one-line config fix.
- **Code review is done by a fresh subagent through a review skill**: the project's own if it has one, otherwise
  the general review skill you have installed. The author never reviews its own change: neither the main session
  nor the subagent that wrote it. Check review findings before you act on them.
- **Large searches and analyses** (many files, logs, transcripts, CI) go to a subagent too. What comes back is a
  conclusion with evidence, not raw data.
- **Look for work already started** before you implement anything (a story, a fix, a subagent brief that writes
  code). In that repository check the open pull requests, drafts included; remote branches without a pull request
  (with squash merges, a branch whose pull request was merged is done); and the local worktrees (`git worktree list`),
  subagents' worktrees and uncommitted changes included. When the work exists, resume it instead of writing it again,
  and name it in the brief.
- **Brief**: goal, paths/PR/sha, when it is done, what not to touch. **Return**: verdict and evidence in a few lines.
- **Model**: the skill or agent definition decides when it names one. Otherwise the subagent default applies.
  Ask for the strongest model (`model: opus`) when a mistake is expensive: reviews of security, auth, payments,
  data migrations and production, architecture design, or a second try after a failed one. The smallest model
  (`model: haiku`) for searches and mechanical listings.
- Run independent briefs in parallel. Wait for the notification instead of polling.
- **Messages**: wake another agent only for what it must act on now (a request, its answer, a verdict, a slot,
  an order from a person): `hk inbox send <agent> "<text>" --wake` or a cross-session message. Status, progress,
  copies and acknowledgements go with `hk inbox send <agent> "<text>"`, read at its next turn (the recipient's
  profile needs the inbox hook; without it, wake). When unsure, wake. A refusal "Herdr session … is not running"
  means the address is stale: find the agent's mailbox with `hk inbox list`.
  No acknowledgement replies (a reply a rule requires is not one); a copy only to someone who must act on it; short: the decision and where the
  evidence is.
