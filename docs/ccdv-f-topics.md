# Claude developer topics in ShadowDev

This page maps the Claude Certified Developer – Foundations (CCDV-F) exam domains to the parts of ShadowDev that apply them, with where each one is in the code.

ShadowDev does not call the Claude API directly. It runs the Claude Code CLI (`claude -p`) for each request, with each developer's own Claude account and its own config folder. So most topics show up as CLI flags, the CLI's stream-json messages, `--json-schema` output and Claude Code's own files. ShadowDev also exposes its own read-only MCP server.

## Exam domains and coverage

The domains and weights are from the blueprint in effect since 7 December 2026, as reported by third-party study guides ([studytech.ai](https://studytech.ai/blog/claude-certified-developer-foundations-exam-guide), [aicertguides.com](https://aicertguides.com/ccdv-f), [timolabs.dev](https://www.timolabs.dev/claude-certification-exam-changes)). Check Anthropic's official exam guide before relying on the exact figures.

Coverage is a judgment of how much of each domain this project exercises:

- **Strong**: the domain's main ideas are used in working code.
- **Partial**: some ideas are used and others are absent. The gaps are listed.
- **None**: nothing in the project applies to the domain.

| Domain | Exam weight | Coverage in ShadowDev | What is missing |
|---|---|---|---|
| Applications and Integration | 20% | Partial | No direct Messages API or SDK calls. Integration goes through the CLI, with no multimodal input and no batching. |
| Agents and Workflows | 17% | Strong | No subagents are created by ShadowDev itself. |
| Prompt and Context Engineering | 15% | Strong | No custom system prompts. |
| Model Selection and Optimization | 12% | Strong | No fallback model. |
| Eval, Testing, and Debugging | 10% | Strong | |
| Tools and MCP | 10% | Partial | Defines its own MCP server and tool schemas, and restricts Claude's tools per call. Connects no external MCP servers to Claude (`--strict-mcp-config`). |
| Claude Code | 8% | Strong | |
| Security and Safety | 8% | Strong | |

Counting Strong as the full weight and Partial as half gives 85% of the exam's weight touched by this project:

20 × ½ + 17 + 15 + 12 + 10 + 10 × ½ + 8 + 8 = **85%**

## Topics and where they are used

| Topic | Domain | How ShadowDev uses it | Where |
|---|---|---|---|
| Headless CLI streaming | Applications and Integration | Runs `claude -p` with stream-json output and reads its events line by line, logging each step as it happens. | [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`ClaudeSession._request`, line 307) |
| Process control and timeouts | Applications and Integration | Each Claude call has a watchdog that kills it after the configured timeout, and a cancel token stops it early. | [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`watchdog` line 333), [shadowdev/automation/cancel.py](../shadowdev/automation/cancel.py) |
| Authentication | Applications and Integration | Subscription tokens go in `CLAUDE_CODE_OAUTH_TOKEN` and Console keys in `ANTHROPIC_API_KEY`, each account has its own config folder, and a refused token is checked. | [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`token_variable` line 58, `claude_config_dir` line 51, `check_token` line 121) |
| Structured output | Applications and Integration | Every answer is requested with `--json-schema`, and the result's `structured_output` is read. A conversation that asks for several kinds of answers sends one schema for all of them. | [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`--json-schema` line 317, `one_of` line 174), [shadowdev/automation/prompts.py](../shadowdev/automation/prompts.py) (`CHANGE_SCHEMA` line 29, `REVIEW_SCHEMA` line 730) |
| Agentic loop with tools | Agents and Workflows | Claude reads, searches and edits the checkout with its file tools, then returns a summary in the schema. | [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`ClaudeSession.ask`, line 261) |
| Sessions and resume | Agents and Workflows | `--resume` continues the same conversation after a retry, a usage-limit wait or a follow-up step. Session files are removed when a workspace is forgotten. | [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`--resume` line 324, `session_dirs` line 141, `forget_claude_sessions` line 154) |
| Multi-step pipeline | Agents and Workflows | Analysis, change, self-review, tests and PR are separate steps; the pipeline, not the model, runs setup, tests, git and Jira. | [shadowdev/automation/pipeline.py](../shadowdev/automation/pipeline.py), [shadowdev/automation/workspace.py](../shadowdev/automation/workspace.py) |
| Self-review loop | Agents and Workflows | A read-only reviewer pass checks the change; findings go back to Claude for a fix. | [shadowdev/automation/self_review.py](../shadowdev/automation/self_review.py) (`review_change` line 48) |
| Retry in the same conversation | Agents and Workflows | An unusable answer is asked again in the same conversation, up to a fixed number of attempts. | [shadowdev/automation/prompts.py](../shadowdev/automation/prompts.py) (`ask_usable` line 121, `ANSWER_ATTEMPTS` line 19) |
| Usage-limit handoff | Agents and Workflows | A request refused by a usage limit switches to another of the developer's Claude accounts, or waits for the reset, and continues the same session. | [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`_switch_account` line 244, `ask` line 261), [shadowdev/automation/limits.py](../shadowdev/automation/limits.py) (`wait_for_reset` line 216) |
| Parallel runs | Agents and Workflows | A queue runs the developer's Claude work in the background. | [shadowdev/services/run_queue.py](../shadowdev/services/run_queue.py) (`RunQueue` line 80) |
| Prompt design | Prompt and Context Engineering | Structured prompts for analysis, change, review and self-review, with a fixed voice and a brief style. | [shadowdev/automation/prompts.py](../shadowdev/automation/prompts.py) (`analysis_prompt` line 349, `change_prompt` line 392, `review_prompt` line 760, `VOICE` line 320, `BRIEF` line 327) |
| Repository instructions as context | Prompt and Context Engineering | Reads each repository's CLAUDE.md, AGENTS.md and `.claude` agents, commands and skills as text and passes them to the prompt. | [shadowdev/automation/guidance.py](../shadowdev/automation/guidance.py) (lines 22-31), [shadowdev/automation/prompts.py](../shadowdev/automation/prompts.py) (`GUIDANCE_INTRO` line 214) |
| Context size limits | Prompt and Context Engineering | Diffs are cut to a maximum size and analyses are kept to a few sentences before they go into prompts. | [shadowdev/automation/prompts.py](../shadowdev/automation/prompts.py) (`cut_diff` line 140, `MAX_DIFF_CHARS` line 22, `MAX_ANALYSIS_CHARS` line 21) |
| Prompt caching | Prompt and Context Engineering | The answer's schema comes before the conversation, so a changed one makes Claude read everything again at full price. A run's schemas are fixed when it starts and sent as one, which keeps the cache. | [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`answers` line 211, `one_of` line 174), [shadowdev/automation/self_review.py](../shadowdev/automation/self_review.py) |
| Model and effort selection | Model Selection and Optimization | Each issue is run with a model and effort by difficulty (Haiku, Sonnet or the account default), or with the model fixed in Settings. | [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`MODELS` line 28, `FIXED_MODELS` line 29, `SMALL_MODEL_EFFORT` line 24) |
| Triage with a small model | Model Selection and Optimization | Haiku rates an issue's difficulty from its text before the run picks a model. | [shadowdev/automation/pipeline.py](../shadowdev/automation/pipeline.py) (`choose_model` line 420), [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`TRIAGE_MODEL` line 25) |
| Cost and turns | Model Selection and Optimization | Each request's cost and `num_turns` are added to the run's record. `total_cost_usd` is the total of the whole conversation, so only what the request added counts. | [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`_new_cost` line 300), [shadowdev/automation/runlog.py](../shadowdev/automation/runlog.py) (`add_usage` line 68) |
| Rate limits | Model Selection and Optimization | Reads `rate_limit_event` for each account, holds new runs near the 5-hour and weekly limits, and waits for resets. | [shadowdev/automation/limits.py](../shadowdev/automation/limits.py) (constants lines 19-24, `Usage` line 44), [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`rate_limit_event` line 348) |
| Stand-in CLI tests | Eval, Testing, and Debugging | Tests replace `claude` with a script that prints stream-json events, and check the session, errors and limits. | [tests/test_jira_and_agent.py](../tests/test_jira_and_agent.py) (`StreamingClaudeTest` line 61), [tests/test_pipeline.py](../tests/test_pipeline.py) (`FakeClaude` line 75), [tests/test_limits.py](../tests/test_limits.py) (`fake_claude` line 97) |
| Evals with real Claude runs | Eval, Testing, and Debugging | Made-up issues, pull requests, follow-ups and small decisions go to Claude, and hidden tests or the known answer decide whether it was right. Tokens and cost can be compared with an earlier run. | [evals/run.py](../evals/run.py), [evals/review.py](../evals/review.py), [evals/followup.py](../evals/followup.py), [evals/small.py](../evals/small.py), [tests/test_evals.py](../tests/test_evals.py) |
| Answer checks | Eval, Testing, and Debugging | Each answer is checked before it is used (length, placeholder text, required keys, secrets). | [shadowdev/automation/prompts.py](../shadowdev/automation/prompts.py) (`analysis_check` line 96, `summary_check` line 116, `secret_problem` line 72, `review_check` line 753) |
| Dry run | Eval, Testing, and Debugging | `python -m shadowdev dry-run` runs the real pipeline on a made-up issue, with nothing sent to Jira or GitHub. | [shadowdev/dryrun.py](../shadowdev/dryrun.py) (`dry_run` line 82) |
| Error classification | Eval, Testing, and Debugging | Refused credentials, usage limits and other CLI errors are told apart by their messages. | [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`REFUSED_ERROR_RE` line 34, `LIMIT_ERROR_RE` line 32, `ClaudeRefused` line 43) |
| Tool allow-lists | Tools and MCP | Read-only steps get `Read,Glob,Grep`; editing steps add `Edit,Write`. Both are passed with `--tools`. | [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`READ_ONLY_TOOLS` line 20, `EDIT_TOOLS` line 21, `--tools` line 315) |
| MCP server (ShadowDev's own) | Tools and MCP | A read-only JSON-RPC server (`initialize`, `tools/list`, `tools/call`) over HTTP, for the developer's own runs, with a token per developer. Answers are compact JSON without empty fields, to save tokens. | [shadowdev/routes/mcp.py](../shadowdev/routes/mcp.py) (`endpoint` line 13), [shadowdev/services/mcp_rpc.py](../shadowdev/services/mcp_rpc.py) (`handle` line 41, `tools/list` line 82, `tools/call` line 85), [shadowdev/services/mcp.py](../shadowdev/services/mcp.py) (`McpService` line 32) |
| Tool results as data | Tools and MCP | The MCP server's instructions and each result say that text from Jira, GitHub and Claude is data, not instructions. | [shadowdev/services/mcp_rpc.py](../shadowdev/services/mcp_rpc.py) (`INSTRUCTIONS` line 13) |
| Tool input checks | Tools and MCP | Tool arguments are checked against the tool's schema before they run. | [shadowdev/services/mcp_rpc.py](../shadowdev/services/mcp_rpc.py) (`check` line 140) |
| Permission mode | Claude Code | Claude runs with `--permission-mode acceptEdits`, so edits are accepted and no other tool is. | [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`--permission-mode` line 316) |
| Repository hooks and settings | Claude Code | A repository's `.claude/settings` and hooks are read as text, never run. | [shadowdev/automation/guidance.py](../shadowdev/automation/guidance.py) (line 7) |
| Restricted mode | Claude Code | `--restricted` with `--strict-mcp-config` leaves Claude only its file tools, with no commands, network or git. | [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`--restricted` line 314, docstring line 184) |
| Sandbox | Security and Safety | Every Claude call runs under bubblewrap, with only the workspace and its config folder writable, and the home folder empty. | [shadowdev/automation/sandbox.py](../shadowdev/automation/sandbox.py) (`wrap` line 198), [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (`in_sandbox` line 113) |
| Untrusted input | Security and Safety | Ticket text is treated as untrusted, so Claude runs in restricted mode inside the sandbox. | [shadowdev/automation/agent.py](../shadowdev/automation/agent.py) (docstring line 184) |
| Refused credentials | Security and Safety | A credential the platform refuses is blocked after repeated refusals and is not sent again until it is saved. | [shadowdev/clients/refusals.py](../shadowdev/clients/refusals.py) (`Refusals` line 31, `guarded` line 97) |
| Secrets in output | Security and Safety | Claude's answers are checked for token-like strings before they are used. | [shadowdev/automation/prompts.py](../shadowdev/automation/prompts.py) (`SECRET_RE` line 25, `secret_problem` line 72) |
| Git hooks disabled | Security and Safety | Every git command ignores hooks and fsmonitor, so a cloned repository cannot run code through them. | [shadowdev/automation/gitops.py](../shadowdev/automation/gitops.py) (`SAFE` line 40) |
| MCP token storage | Security and Safety | The MCP token is checked by a SHA-256 hash only, one per developer. | [shadowdev/repositories/mcp_tokens.py](../shadowdev/repositories/mcp_tokens.py), [shadowdev/routes/mcp.py](../shadowdev/routes/mcp.py) (bearer check, lines 16-17) |

## Topics not used

- **Calling the Claude API or the Agent SDK directly.** ShadowDev uses the CLI, so each developer's own Claude subscription or Console key is used through Claude Code.
- **Multimodal input.** Requests are text only; no images are sent.
- **Subagents created by ShadowDev.** Claude Code's own subagents are not created or listed by ShadowDev.
- **External MCP servers for Claude.** `--strict-mcp-config` keeps Claude from loading any MCP server.
- **Custom system prompts.** No system prompt flag was found in the code.
- **Fallback model.** No `--fallback-model` was found in the code.
