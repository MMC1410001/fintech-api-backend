import logging
import os

from dotenv import load_dotenv
from livekit.agents.llm import function_tool

load_dotenv(".env")

logger = logging.getLogger("1f-backend")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")


@function_tool()
async def web_search(query: str) -> str:
    """
    Search the web for current information, recent news, market updates,
    regulatory changes, or any time-sensitive data.

    Args:
        query: The search query (keep it concise, 1-6 words for best results)

    Returns:
        str: Search results with relevant information
    """
    logger.info("[WEB SEARCH] Query: %s", query)

    if not OPENAI_API_KEY:
        logger.warning("[WEB SEARCH] OPENAI_API_KEY not configured")
        return "Web search is not available at the moment."

    try:
        from openai import OpenAI

        client = OpenAI(api_key=OPENAI_API_KEY)

        response = client.responses.create(
            model="gpt-5.2",
            tools=[{"type": "web_search"}],
            input=[{"role": "user", "content": f"Search the web for: {query}"}],
        )

        output_text = getattr(response, "output_text", None)
        if output_text:
            logger.info("[WEB SEARCH] Result length: %s chars", len(output_text))
            return output_text

        for item in getattr(response, "output", []) or []:
            for content in getattr(item, "content", []) or []:
                if getattr(content, "type", "") == "output_text" and getattr(
                    content, "text", ""
                ):
                    text = content.text
                    logger.info("[WEB SEARCH] Result length: %s chars", len(text))
                    return text

        logger.warning("[WEB SEARCH] Empty response.")
        return "I couldn't find relevant information right now."

    except Exception as exc:
        logger.error("[WEB SEARCH] Error: %s", exc, exc_info=True)
        return "I couldn't search the web right now. Please try again."
