# AgentCrew

**Project Name:** AgentCrew | **Team Name:** _(add team name)_ | **Type:** Software (SaaS)

## 1. Problem Statement

Teams that use AI at work still copy answers between a chatbot and their real tools. The chatbot writes the email, but a person sends it. It drafts the Jira issue, but a person files it. It reads a document, but the team has to keep track of who saw what. This is slow, and it is risky: anyone can paste company data into a tool that will not respect who was allowed to see it.

One fact: the AgentCrew backend exposes **158 API routes** across **35 data tables**, because real team work (channels, tasks, documents, permissions, integrations) needs real structure. A chat window cannot carry that on its own.

## 2. Solution

AgentCrew is a multi-agent AI workspace where a team signs in, works in channels, and talks to AI agents that actually run tools and actually answer.

- **Agents with real tools:** each agent has its own prompt, model and enabled tools. There are **39 tools** in the engine: tasks, mail, Drive, Calendar, Notion, Jira, Confluence, a browser, a codebase reader and agent handoff.
- **Team mode:** `@everyone` turns one request into a planned multi-agent swarm that works on a shared artifact.
- **Company Brain:** uploaded documents are really extracted, chunked, embedded and linked into a knowledge graph, so answers come from the team's own knowledge.
- **Policy assistant:** a chat that is grounded only in the company-policy documents, with streamed answers.
- **Integrations:** **14 providers** (Gmail, Outlook, Drive, Calendar, Teams, Slack, Jira, Confluence, GitHub, Notion, Linear, Salesforce, HubSpot, Vercel). Agents only get tools for what the team has connected.
- **Difference:** nothing is faked. An agent replies only if a model really replied, and a document is "ready" only when its text was really extracted. The backend is proven by **282 passing tests**.

## 3. Market Analysis

- **Target users:** product and engineering teams, consultancies, and any small company that wants one AI place for chat, tasks, docs and tools.
- **Market size:** AI assistants for work are moving from single chat windows to agent platforms. Even a small share of small and mid-size companies is a large number of seats, and each team pays per seat per month.
- **Competitors:** general chat assistants (no team memory, weak permissions), note and project tools with a bolted-on AI (limited tool use), and agent frameworks (developer-only, not a product for a team).
- **Our advantage:** one workspace for chat, tasks, documents, integrations and agents, with real tool use. Role-based access is enforced on every request, and the whole system can run on a team's own deployment.

## 4. Revenue Strategy

- **Seat subscription:** monthly price per user, with a free tier for small teams.
- **Usage add-ons:** extra agent runs, larger document storage and premium model access.
- **Self-hosted licence:** an annual licence for companies that need their data on their own servers.
- **Go-to-market:** free pilot with 5–10 teams found through hackathon networks and developer communities, then partner with agencies that already set up tools for clients.
- **Goal for Year 1:** 50 paying teams of about 8 seats, and 20% of them on the self-hosted licence.

---
*Built on FastAPI, SQLAlchemy 2, PostgreSQL/SQLite, and a vanilla HTML/CSS/JS frontend. Every number in this document was counted in the code, and the test result (282 passed) comes from running the suite on 19 December 2026.*
