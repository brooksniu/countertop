# Countertop

One place to see, start and continue the coding agent sessions on this machine, grouped by project.

## Language

**CLI**:
One of the three installed coding agents: Claude Code, Codex or Antigravity.
_Avoid_: Provider, backend, harness

**Project**:
A folder registered with the dashboard. A session belongs to the project whose folder contains its working directory.
_Avoid_: Workspace, repo

**Projects folder**:
The folder that holds the projects. Every folder in it is one, and quick sessions run in the projects folder itself. It can be chosen in the settings.
_Avoid_: Root, workspace

**Group**:
A folder that holds Git repositories and is not one itself. It is a heading in the list, with every folder in it as a project, and not a project itself.
_Avoid_: Parent project, category

**Session**:
One conversation held in one CLI, whether it is running or can be resumed.
_Avoid_: Thread, chat, conversation

**Quick session**:
A session that belongs to no project, for looking something up or a small errand. It runs in the folder that holds the projects, and is an ordinary session otherwise.
_Avoid_: Temporary session, scratch session

**External session**:
A session that was started without the dashboard. It is listed but cannot be shown until it ends and is resumed.
_Avoid_: Foreign session, unmanaged session

**Screen**:
A browser tab or an ordinary terminal that is showing a session. A session can have several, or none.
_Avoid_: Viewer, client, window

**Archived session**:
A session put away from the active list. It can still be read, resumed or restored. A session that was handed off is archived by itself.
_Avoid_: Deleted, hidden, closed

### Calls between CLIs

**Call**:
One session starting a session in a different CLI, as if the user had prompted that CLI.
_Avoid_: Delegation, spawn, dispatch

**Caller**:
The session that made a call.
_Avoid_: Parent, orchestrator

**Called session**:
The session a call started. It is an ordinary session, linked to its caller, that cannot make calls itself.
_Avoid_: Child, worker, subagent

**Subagent**:
A helper that a CLI runs inside its own session. It is not a called session and is not counted as one.
_Avoid_: Called session

### Handoffs

**Handoff**:
Replacing a session that is running out of context with a new one that continues the same work, in the same CLI and with the same settings. The old session updates the project's docs and writes the resume prompt first.
_Avoid_: Compaction, handover, migration

**Handoff point**:
The share of a model's full context window at which a session is due for a handoff.
_Avoid_: Compaction threshold, token limit

**Resume prompt**:
The message an ending session writes to start its successor.
_Avoid_: Summary, context packet

**Successor**:
The session that continues the work after a handoff. It takes over the old session's place in any calls.
_Avoid_: Child, fork, continuation
