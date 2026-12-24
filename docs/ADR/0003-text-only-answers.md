# 0003: Tools answer in text, without `structuredContent`

Status: Accepted, 2026-12-23

## Context

An MCP tool can answer in two places: `content`, which is text, and `structuredContent`, which is JSON that can follow a published schema. The [specification](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) says a tool that fills in the second should also put the same JSON in the first, for apps that don't know about it.

- **Today we fill in both by accident.** Our tools return a string, and the MCP SDK (2.4.0) wraps it by default as `{"result": "..."}`. That repeats the text and adds no types.
- **Apps differ in which one the model sees.** This is from users' bug reports with tests ([1](https://github.com/anthropics/claude-code/issues/103396), [2](https://github.com/anthropics/claude-code/issues/55677)), not from Anthropic's documentation or tests of our own:

  | App | What the model gets |
  | --- | --- |
  | Claude Code, and the desktop app's Code tab | only `structuredContent`, reportedly on purpose |
  | claude.ai | the text, and reportedly `structuredContent` too |
  | Desktop app, normal chat | the text; not known whether `structuredContent` too |

- **Every answer costs tokens.** For 50 sample transactions, typed JSON took about 14,700 characters, against 11,600 as one-line text: 27% more. An app that passes on both copies would use double that.
- The [design review](../design.md#design-review-21-dec-2026) had agreed to add `structuredContent` to reads (finding 5).

## Decision

Every tool answers in text only, and is registered with `structured_output=False`. This replaces the review's decision. The text's format is in [ADR 0002](0002-safer-shorter-reads.md).

If we change direction, [structured-content.md](../structured-content.md) is the groundwork: the types, how to send them, and what to check.

## Rejected

- **Leave the default on.** It repeats every answer and gives nothing for it.
- **Typed JSON in both places.** Sound, and better for programs, but larger, and agents are the only readers today.
- **Text in one place and different JSON in the other.** Each app would show the model something different, so a warning, a note or the data itself would go missing somewhere.

## Consequences

- Every app shows the model the same answer, with the same warning that Buxfer's text is data.
- Fewer tokens than typed JSON, and no doubling in any app.
- A script has to read text, or use `raw=true` for transactions.
- Look at this again when a program needs our results, or when apps agree on what the model sees.

## Acceptance checks

Check 1 of [ADR 0002](0002-safer-shorter-reads.md#acceptance-checks): no result has `structuredContent`, and no tool publishes an output schema.
