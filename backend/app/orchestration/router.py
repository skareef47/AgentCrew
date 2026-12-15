"""Smart router (Phase 5): decide which linked agents respond to a message.

Mention mode: @<slug> or @<name> in the body. Always mode: every human
message. Manual mode: only explicit invocation. Deterministic rules first —
no LLM is spent on routing. The router never answers on behalf of agents:
it only selects which real agents get a run.
"""
from __future__ import annotations

import re
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import Agent, ConversationAgent


async def linked_agents(db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID) -> list[ConversationAgent]:
    result = await db.execute(
        select(ConversationAgent)
        .join(Agent, Agent.id == ConversationAgent.agent_id)
        .where(
            ConversationAgent.workspace_id == workspace_id,
            ConversationAgent.conversation_id == conversation_id,
            ConversationAgent.enabled.is_(True),
            Agent.deleted_at.is_(None),
            Agent.is_active.is_(True),
        )
    )
    return list(result.scalars().all())


def mentioned_agent_ids(body: str, links: list[ConversationAgent], agents_by_id: dict[uuid.UUID, Agent]) -> set[uuid.UUID]:
    mentioned: set[uuid.UUID] = set()
    lowered = body.lower()
    for link in links:
        agent = agents_by_id.get(link.agent_id)
        if agent is None:
            continue
        for token in {agent.slug.lower(), agent.name.strip().lower()}:
            if token and re.search(rf"@{re.escape(token)}\b", lowered):
                mentioned.add(agent.id)
                break
    return mentioned


async def route_message(
    db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID, body: str
) -> list[Agent]:
    """Agents that should respond to this human message, in link order."""
    links = await linked_agents(db, workspace_id, conversation_id)
    if not links:
        return []
    agent_ids = [link.agent_id for link in links]
    result = await db.execute(select(Agent).where(Agent.id.in_(agent_ids)))
    agents_by_id = {agent.id: agent for agent in result.scalars().all()}
    mentioned = mentioned_agent_ids(body, links, agents_by_id)
    selected: list[Agent] = []
    for link in links:
        agent = agents_by_id.get(link.agent_id)
        if agent is None:
            continue
        if link.respond_mode == "always":
            selected.append(agent)
        elif link.respond_mode == "mention" and agent.id in mentioned:
            selected.append(agent)
    return selected
