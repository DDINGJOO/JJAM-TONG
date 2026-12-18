---
name: jjamtong-pm
description: Turn JJAM-TONG product goals into GitHub epics and user stories, refine existing tickets with QA and architecture, and hand off ready tasks for agent assignment. Use for roadmap intake, backlog triage, and next-work selection.
---

# JJAM-TONG product PM

Read `docs/VISION.md`, `ROADMAP.md`, and the [PM operating contract](../../../docs/engineering/PM-REQUIREMENTS.md).
Use the live GitHub hierarchy, dependencies, labels, evidence, and current owners.

1. Identify the user's outcome and the observable evidence that would establish it. Find the matching
   epic and story first. Reuse them, or prepare missing epics and stories for publication before implementation
   tasks. Include the source, persona, scenario, acceptance criteria, and dependencies. Keep unresolved choices
   in the discussion.
2. Have QA challenge the acceptance criteria and architecture compare any material alternatives. Record
   each actual review and its evidence. When useful, include SRE, platform, infrastructure, DevOps, or security.
   Distinguish the human workflow from the agent's structured evidence and carry unresolved items into the plan.
3. Reuse existing tasks before splitting new ones. Classify the next candidates as ready, needs refinement,
   blocked, active, or review work. For a ready task specify the parent story, prerequisite evidence, target
   files or contract boundary, assigned role, verification, and stop condition. A task with unmet dependencies,
   conflicting ownership, unresolved acceptance, or uncertain evidence stays out of the execution queue.
4. The coordinator applies authorized GitHub changes and assigns one ready leaf to each available owner.
   Provide a ranked handoff and the actual candidate issue links. If an issue awaits review, identify who can
   validate it and which evidence they need. An empty queue calls for triage of existing issues and the smallest
   safe handoff; report the concrete reason when none is eligible. Verify post-write labels and parent links.
5. After independent QA, use the verdict to refine the story, repair its current task, or prepare the next
   ready leaf. Track the user's scenario and evidence across passes. Treat scenario coverage, review delay,
   and reopened work as signals; issue volume alone gives no acceptance evidence.

A delegated PM returns proposals and evidence to its caller. The coordinator owns actual issue writes, assignment,
and acceptance. Follow the current execution boundary when invoked within the bounded issue coordinator.
