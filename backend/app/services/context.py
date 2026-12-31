import logging
import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.campaign import Campaign
from app.models.session import Session, SessionStatus
from app.services.summarizer import LLMClient

logger = logging.getLogger(__name__)

RECAP_PROMPT = """Resuma a jornada da campanha de RPG até agora, em um recap conciso (máximo ~300 palavras) que servirá de contexto para resumir a PRÓXIMA sessão. Foque em:

- Onde o grupo está e o que está fazendo agora
- Enredos abertos e promessas pendentes
- NPCs com assuntos pendentes com o grupo
- Estado dos personagens (feridos, amaldiçoados, com itens importantes)

Não repita eventos concluídos em detalhe — o que importa é o estado ATUAL da história.

Resumos das sessões:
{summaries}"""


def build_prompt_context(campaign) -> str | None:
    """Combine the campaign's manual context, glossary and auto recap into
    the text injected in the {context} placeholder of the summary prompt."""
    if campaign is None:
        return None
    parts = []
    if campaign.general_context and campaign.general_context.strip():
        parts.append(campaign.general_context.strip())
    if campaign.glossary and campaign.glossary.strip():
        parts.append(
            "Glossário da campanha (nomes e termos oficiais — use exatamente estas formas no resumo):\n"
            + campaign.glossary.strip()
        )
    if campaign.recap and campaign.recap.strip():
        parts.append("Recap das sessões anteriores até agora:\n" + campaign.recap.strip())
    return "\n\n".join(parts) or None


async def update_campaign_recap(db: AsyncSession, campaign_id: int) -> str:
    """Generate/update the campaign's auto recap from all finalized session summaries."""
    result = await db.execute(select(Campaign).where(Campaign.id == campaign_id))
    campaign = result.scalar_one_or_none()
    if not campaign:
        raise ValueError(f"Campaign {campaign_id} not found")

    result = await db.execute(
        select(Session)
        .where(Session.campaign_id == campaign_id)
        .where(Session.final_summary.isnot(None))
        .order_by(Session.session_number)
    )
    sessions = result.scalars().all()

    if not sessions:
        campaign.recap = None
        campaign.recap_updated_at = None
        await db.commit()
        return ""

    parts = []
    for s in sessions:
        parts.append(f"### Sessão {s.session_number}: {s.title}\n{s.final_summary}")
    summaries_text = "\n\n".join(parts)

    client = LLMClient()
    recap = client.complete(
        "Você é um assistente especializado em organizar informações de campanhas de RPG de mesa.",
        RECAP_PROMPT.format(summaries=summaries_text),
    )

    campaign.recap = recap
    campaign.recap_updated_at = datetime.datetime.now(datetime.timezone.utc)
    await db.commit()
    return recap


CONTEXT_SYNTHESIS_PROMPT = """Sintetize os resumos das sessões de RPG abaixo em um documento de contexto da campanha conciso e organizado. Inclua:

## Personagens (Jogadores)
Lista dos personagens dos jogadores com suas classes, raças e desenvolvimento.

## NPCs Importantes
NPCs recorrentes, seus papéis e relação com o grupo.

## Enredo Principal
Linha narrativa principal e eventos marcantes.

## Subplots
Tramas secundárias em andamento.

## Locais Importantes
Lugares visitados e sua importância.

## Itens e Recursos
Itens mágicos, recursos ou informações importantes adquiridos.

## Fios Soltos
Questões não resolvidas e ganchos para futuras sessões.

Resumos das sessões:
{summaries}"""


async def update_campaign_context(db: AsyncSession, campaign_id: int) -> str:
    """Generate/update the campaign's general_context from all finalized session summaries."""
    # Fetch campaign
    result = await db.execute(select(Campaign).where(Campaign.id == campaign_id))
    campaign = result.scalar_one_or_none()
    if not campaign:
        raise ValueError(f"Campaign {campaign_id} not found")

    # Fetch all sessions with final summaries
    result = await db.execute(
        select(Session)
        .where(Session.campaign_id == campaign_id)
        .where(Session.final_summary.isnot(None))
        .order_by(Session.session_number)
    )
    sessions = result.scalars().all()

    if not sessions:
        return "Nenhuma sessão finalizada para gerar contexto."

    # Build summaries text
    parts = []
    for s in sessions:
        parts.append(f"### Sessão {s.session_number}: {s.title}\n{s.final_summary}")
    summaries_text = "\n\n".join(parts)

    # Generate context via LLM
    client = LLMClient()
    context = client.complete(
        "Você é um assistente especializado em organizar informações de campanhas de RPG de mesa.",
        CONTEXT_SYNTHESIS_PROMPT.format(summaries=summaries_text),
    )

    # Update campaign
    campaign.general_context = context
    campaign.context_updated_at = datetime.datetime.now(datetime.timezone.utc)
    await db.commit()

    return context
