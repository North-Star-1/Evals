# EVALS | Codex starter
Use a recent local Codex CLI in a trusted Git checkout. No API key is embedded.
This is an example workflow, not a finding about your current branch.

1. Review the files and copy the contents including .codex and .agents into your repo
   root. Merge folders, do not replace existing files. No changes to global defaults.
2. Check that your account supports the three named models using /model and that
   subagents are enabled. Use Standard speed. Review your permissions first; custom
   agents inherit the parent's sandbox. Use a dedicated local branch with test fixtures.
3. In EVALS_QUEUE.md replace the placeholders for your branch, files and real local test
   commands, check acceptance criteria and set only the work you authorize to READY.
   Examples are drafts and authorize nothing. Use Route: architecture to force a plan.
4. In a new Codex session at the root, use Sol Medium and enter:
   $evals-next Run the next READY task. Follow the model routing in this skill.
   For a single fresh non-interactive run from PowerShell or bash instead:

    codex exec -m gpt-6.2-sol -c 'model_reasoning_effort="medium"' --sandbox workspace-write --ephemeral '$evals-next Run the next READY task. Follow the model routing in this skill.'

The command starts a new run, not a new quota. Use the same command for each new task.
For Windows CMD use PowerShell instead. In the app select Sol Medium once and invoke
the skill from the skill picker. Reopen the project if needed. Run a dry check with all
entries DRAFT first: expect a stop and no implementation. If the skill isn't listed,
check project trust and skill discovery. Verify the actual delegated roles in the UI.

Routing: Sol is the parent. For complex designs, Astra Medium returns a plan BEFORE
implementation; Sol validates and implements it. Luna High is optional for a narrow
regression test. Sol runs real checks. Routine tasks skip planning; a persistent
cross-component failure can use Astra for diagnosis if it was not used already.
This is instruction-based routing, not a hard quota or access control. It cannot
guarantee model availability, correct routing, successful tests, or lower usage.
One task per invocation; no automatic commits. Review the diff and test results.
If interrupted, inspect changes and Notes before explicitly requesting a resume.
Never treat another model as an independent human approver.

Docs: https://learn.chatgpt.com/docs/agent-configuration/subagents
https://learn.chatgpt.com/docs/build-skills
https://learn.chatgpt.com/docs/non-interactive-mode
