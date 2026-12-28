---
hide:
  - navigation
  - toc
---

# Buxfer MCP

**Keep your Buxfer books by asking Claude.** Buxfer MCP is a free, open-source [Model Context Protocol](https://modelcontextprotocol.io/) server that connects AI agents such as Claude to your [Buxfer](https://www.buxfer.com/) account. Ask in plain words, and the agent can look up balances, find and tidy transactions, and, only if you allow it, make the changes for you.

[Get started](guide.md#installation){ .md-button .md-button--primary }
[View on GitHub](https://github.com/spurkis/buxfer-mcp){ .md-button }

<!--
DEMO VIDEO GOES HERE. Replace the admonition below with the video, for example a file committed to
docs/assets/ and shown with:
  <video controls width="100%" src="assets/demo.mp4" poster="assets/demo-poster.png"></video>
or a YouTube embed (an <iframe> to https://www.youtube-nocookie.com/embed/VIDEO_ID).
-->
!!! example "Demo video coming soon"

    A short video will show a chat with Claude on one side and Buxfer on the other, so you can watch each request turn into a change in your books.

## What you can ask for

<div class="grid cards" markdown>

-   :material-bank-outline: **Accounts and syncs**

    ---

    See every account with its balance and when it last synced. Start a bank sync and find out which accounts need you to sign in to the bank.

-   :material-format-list-bulleted: **Transactions**

    ---

    Search, filter and count transactions. Add, change or delete them, edit up to 50 at once, split them, and catch a transfer that was entered twice.

-   :material-tag-multiple-outline: **Tags, rules and budgets**

    ---

    Create, rename and move tags, write Buxfer's import rules, and set budgets for a month or from a date on.

-   :material-calendar-sync-outline: **Repeating transactions**

    ---

    Set up a regular bill, change one month's amount, skip a month, or stop it from a date.

-   :material-file-upload-outline: **Statements in and out**

    ---

    Upload OFX, QFX, CSV, QIF, IIF or JSON statements, and download a period's transactions as CSV, OFX or QIF.

-   :material-card-account-details-outline: **Your membership**

    ---

    Check your Buxfer plan and payments, and save an invoice as a PDF.

</div>

Some things to try:

- "How much is in Checking right now?"
- "Which expenses in November have no tag?"
- "Tag transactions 12345, 12346 and 12347 as 'Travel'"
- "Set a budget of $400 a month for Groceries"
- "Save last month's transactions as a CSV in my Documents folder"

## Safe by design

- **Read-only until you say otherwise.** Writes are off by default. When you turn them on, you choose which kinds of change are allowed and which accounts, tags and repeating transactions they may touch. You can also rule out deletes and reconciling.
- **Your password stays with Buxfer.** You sign in on Buxfer's own page, in a browser window the server opens. The server keeps only the website session, in your computer's keychain, and never sees your password.
- **Every change is checked and logged.** The server reads back what it saved and tells you if something looks wrong, and it keeps a log of each write on your computer. Where your app can't show a confirmation dialog, large bulk edits are split into small batches, so you approve each one.
- **Text from your bank is treated as data.** Anyone who pays or bills you can write a transaction description. The server marks that text so the agent is less likely to take it as an instruction.

The [threat model](threat-model.md) explains what is protected, how, and which risks remain.

## Get started

You need Python 3.11 or later, a Buxfer account and an MCP app such as the [Claude desktop app](https://claude.ai/download).

1. **Install the server.** Clone the repository and install its packages into a virtual environment.
2. **Add it to your app.** Point the app's MCP config at the server.
3. **Sign in.** Ask your agent to "sign in to Buxfer" and log in on Buxfer's page.
4. **Allow writes, if you want them.** Choose what the agent may change.

The [setup guide](guide.md#installation) has the exact commands and settings for each step.

## Open source

Buxfer MCP is free software under the [Apache License 2.0](https://github.com/spurkis/buxfer-mcp/blob/main/LICENSE) (see also [NOTICE](https://github.com/spurkis/buxfer-mcp/blob/main/NOTICE)). It was inspired by [vic7ord1st/Buxfer-MCP-Server](https://github.com/vic7ord1st/Buxfer-MCP-Server) and [brianliston/buxfer](https://github.com/brianliston/buxfer). It is an independent project, not made or endorsed by Buxfer.

Bug reports and ideas are welcome on [GitHub](https://github.com/spurkis/buxfer-mcp/issues). To work on the code, start with the [development workflow](workflow.md) and [testing](testing.md).
