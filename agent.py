import asyncio
import csv
import io
import inspect
import json
import logging
import os
import re
import unicodedata
import hashlib
from time import monotonic
from datetime import datetime
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from string import Template
from typing import Any
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import aiohttp
import requests
from dotenv import load_dotenv

from booking_tools import (
    book_calendly_appointment,
    cancel_calendly_appointment,
    get_available_slots,
    is_calendly_configured,
    pop_session_context,
    push_session_context,
    set_latest_session,
)
from livekit import agents
from livekit.agents import Agent, AgentSession, RoomInputOptions, function_tool
from livekit.plugins import deepgram, elevenlabs, noise_cancellation, openai, silero
from shared_utils import redact_email

load_dotenv(".env.local")

logger = logging.getLogger("finance-agent")

_MULTI_SPACE_RE = re.compile(r"\s+")
_TOKEN_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "can",
    "could",
    "did",
    "do",
    "does",
    "for",
    "from",
    "had",
    "has",
    "have",
    "how",
    "i",
    "if",
    "in",
    "is",
    "it",
    "just",
    "me",
    "my",
    "of",
    "on",
    "or",
    "our",
    "should",
    "that",
    "the",
    "their",
    "there",
    "these",
    "they",
    "this",
    "to",
    "us",
    "was",
    "we",
    "were",
    "what",
    "when",
    "where",
    "which",
    "who",
    "why",
    "will",
    "with",
    "would",
    "you",
    "your",
}
_TOKEN_SYNONYMS = {
    "price": {"charge", "charges"},
    "pricing": {"charge", "charges"},
    "cost": {"charge", "charges"},
    "costs": {"charge", "charges"},
    "fee": {"charge", "charges"},
    "fees": {"charge", "charges"},
    "charges": {"charge", "charges"},
    "commission": {"charge", "charges", "fee", "fees", "pricing"},
    "commissions": {"charge", "charges", "fee", "fees", "pricing"},
    "monetization": {"charge", "charges", "pricing"},
    "revenue": {"charge", "charges", "pricing"},
    "model": {"process", "charges"},
    "execution": {"support", "implementation", "process"},
    "implement": {"execution", "support", "process"},
    "implementation": {"execution", "support", "process"},
    "execute": {"execution", "support", "process"},
}
_FRAGMENT_BACKCHANNEL_TOKENS = {
    "hmm",
    "hm",
    "uh",
    "um",
    "haan",
    "ha",
    "yeah",
    "yep",
    "ok",
    "okay",
    "right",
    "hello",
    "hi",
}
_FRAGMENT_FUNCTION_TOKENS = {
    "i",
    "im",
    "m",
    "you",
    "it",
    "we",
    "they",
    "he",
    "she",
    "this",
    "that",
    "and",
    "or",
    "to",
    "for",
    "of",
    "in",
    "on",
    "is",
    "are",
    "was",
    "were",
    "be",
    "do",
    "does",
    "did",
    "can",
    "could",
    "would",
    "should",
    "what",
    "s",
    "the",
    "a",
    "an",
}
_GLOSSARY_QUERY_CUES = {
    "what is",
    "whats",
    "what's",
    "what does",
    "what exactly is",
    "what means",
    "difference between",
    "meaning of",
    "do you mean by",
    "define",
    "explain",
    "common between",
}
_SERVICE_INTENT_TERMS = {
    "1",
    "finance",
    "advisor",
    "advisory",
    "consultation",
    "consult",
    "book",
    "booking",
    "meeting",
    "plan",
    "planning",
    "loan",
    "insurance",
    "tax",
    "itr",
    "execution",
    "process",
    "workflow",
    "moneysign",
    "charges",
    "pricing",
    "fee",
    "commission",
    "city",
    "online",
    "offline",
}
_FINANCIAL_CONCEPT_TERMS = {
    "stock",
    "stocks",
    "share",
    "shares",
    "equity",
    "debt",
    "bond",
    "bonds",
    "etf",
    "mutual",
    "fund",
    "funds",
    "sip",
    "nav",
    "return",
    "returns",
    "risk",
    "volatility",
    "portfolio",
    "valuation",
    "market",
    "cap",
    "eps",
    "pe",
    "pb",
    "ratio",
    "ipo",
    "intraday",
    "trading",
    "trade",
    "swing",
    "futures",
    "options",
    "option",
    "call",
    "put",
    "strike",
    "margin",
    "leverage",
    "stop",
    "loss",
    "dividend",
    "yield",
    "alpha",
    "beta",
    "cagr",
}
_OUT_OF_SCOPE_PHRASES = {
    "prime minister",
    "president of",
    "capital of",
    "weather",
    "temperature in",
    "ipl score",
    "cricket score",
    "football score",
    "movie",
    "actor",
    "actress",
    "recipe",
    "who won",
}
_BOOKING_DEFER_PHRASES = {
    "not right away",
    "not right now",
    "not now",
    "maybe later",
    "later",
}
_PRONUNCIATION_DICTIONARY_PATH = Path(__file__).resolve().parent / "dictionary.pls"
_PRONUNCIATION_DICTIONARY_CACHE_PATH = (
    Path(__file__).resolve().parent / ".pronunciation_dictionary_cache.json"
)
_BRAND_IDENTITY_PREFIXES = (
    "is this ",
    "is this",
    "is it ",
    "is it",
    "are you ",
    "are you",
    "am i talking to ",
    "am i speaking to ",
)
_BRAND_IDENTITY_EXCLUSION_TERMS = {
    "ai",
    "bot",
    "human",
    "real",
    "available",
    "availability",
    "open",
    "working",
    "there",
    "pricing",
    "price",
    "charges",
    "fee",
    "fees",
    "cost",
    "service",
    "services",
    "provide",
    "offering",
    "offer",
    "consultation",
    "book",
    "booking",
    "slot",
    "slots",
    "time",
    "timings",
    "process",
    "workflow",
    "journey",
    "onboarding",
    "eligible",
    "eligibility",
    "loan",
    "insurance",
    "tax",
    "investment",
    "investing",
    "calculator",
    "calculators",
    "moneysign",
    "itr",
    "execution",
    "support",
    "city",
    "location",
    "office",
    "how",
    "what",
    "why",
    "when",
    "where",
    "which",
}
_BRAND_IDENTITY_ENTITY_MARKERS = {
    "finance",
    "club",
    "company",
    "firm",
    "platform",
    "app",
    "website",
    "advisory",
    "ria",
    "advisor",
    "team",
    "group",
}

def _env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip()


def _env_required(name: str) -> str:
    value = _env(name)
    if not value:
        raise RuntimeError(f"Missing required env var: {name}")
    return value


def _env_bool(name: str, default: bool) -> bool:
    value = _env(name)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = _env(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    value = _env(name)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _env_list(name: str, default: str) -> list[str]:
    raw = _env(name, default) or ""
    return [item.strip() for item in raw.split(",") if item.strip()]


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().strip()
    cleaned_chars: list[str] = []
    for char in text:
        category = unicodedata.category(char)
        if char.isspace() or category[0] in {"L", "N", "M"}:
            cleaned_chars.append(char)
        else:
            cleaned_chars.append(" ")
    return _MULTI_SPACE_RE.sub(" ", "".join(cleaned_chars)).strip()


def _squash_spaces(text: str) -> str:
    return _MULTI_SPACE_RE.sub(" ", (text or "").strip())


def _strip_exclamation_marks(text: str) -> str:
    return (text or "").replace("!", "").strip()


def _contains_any_phrase(normalized_text: str, phrases: set[str]) -> bool:
    return any(phrase in normalized_text for phrase in phrases)


def _is_fragment_query(normalized_query: str) -> bool:
    tokens = normalized_query.split()
    if not tokens:
        return True
    if len(tokens) <= 2 and all(token in _FRAGMENT_BACKCHANNEL_TOKENS for token in tokens):
        return True
    allowed_tokens = _FRAGMENT_BACKCHANNEL_TOKENS.union(_FRAGMENT_FUNCTION_TOKENS)
    if len(tokens) <= 3 and all(token in allowed_tokens for token in tokens):
        return True
    return False


def _is_out_of_scope_query(normalized_query: str) -> bool:
    return _contains_any_phrase(normalized_query, _OUT_OF_SCOPE_PHRASES)


def _is_booking_defer_query(normalized_query: str) -> bool:
    return normalized_query in _BOOKING_DEFER_PHRASES or _contains_any_phrase(
        normalized_query, _BOOKING_DEFER_PHRASES
    )


def _is_brand_identity_check(normalized_query: str) -> bool:
    if not normalized_query:
        return False
    if not any(normalized_query.startswith(prefix) for prefix in _BRAND_IDENTITY_PREFIXES):
        return False
    tokens = normalized_query.split()
    if len(tokens) < 3:
        return False
    if any(token in _BRAND_IDENTITY_EXCLUSION_TERMS for token in tokens):
        return False
    if any(token in _BRAND_IDENTITY_ENTITY_MARKERS for token in tokens):
        return True
    return len(tokens) <= 8


def _is_glossary_query(raw_query: str, normalized_query: str) -> bool:
    tokens = set(normalized_query.split())
    if not tokens:
        return False
    has_service_term = bool(tokens.intersection(_SERVICE_INTENT_TERMS))
    has_finance_marker = bool(tokens.intersection(_FINANCIAL_CONCEPT_TERMS))
    has_query_cue = _contains_any_phrase(normalized_query, _GLOSSARY_QUERY_CUES)
    has_question_mark = "?" in raw_query
    has_upper_abbrev = bool(re.search(r"\b[A-Z]{2,6}\b", raw_query))
    is_short = len(tokens) <= 10
    is_term_style = len(tokens) <= 6
    if has_service_term:
        return False
    if not is_short:
        return False
    if has_finance_marker and (has_query_cue or has_question_mark or is_term_style):
        return True
    if has_upper_abbrev and is_term_style:
        return True
    if has_query_cue and is_short:
        return True
    return has_question_mark and is_term_style


def _is_meaningful_user_intent(raw_query: str, normalized_query: str, has_faq_hit: bool) -> bool:
    if _is_fragment_query(normalized_query):
        return False
    if _is_out_of_scope_query(normalized_query):
        return False
    if _is_glossary_query(raw_query, normalized_query):
        return False
    if has_faq_hit:
        return True
    return len(_tokenize(normalized_query)) >= 2


def _detect_glossary_theme_and_question(normalized_query: str) -> tuple[str, str]:
    return (
        "market concepts",
        "It seems you're trying to understand market concepts. Do you currently invest?",
    )


def _map_faq_query_intent(query: str) -> str:
    normalized = _normalize(query)
    if not normalized:
        return query

    commission_signals = {
        "zero commission",
        "commission free",
        "commission-free",
        "no commission",
        "revenue model",
        "business model",
        "commission model",
        "how do you earn",
        "how you earn",
        "monetization",
        "profit model",
    }
    if any(signal in normalized for signal in commission_signals):
        # Map to known FAQ intent so simple commission/revenue questions resolve to charges.
        return "charges latest fee only unbiased advisory commission free"

    execution_signals = {
        "end to end execution",
        "end-to-end execution",
        "execution support",
        "how do you provide execution",
        "how you provide execution",
        "what do you mean by execution",
        "implementation support",
    }
    if any(signal in normalized for signal in execution_signals):
        return "execution support end to end execution implementation assistance plan execution"

    process_signals = {
        "what's the process",
        "whats the process",
        "what is the process",
        "process exactly",
        "how does it work",
        "workflow",
        "journey",
        "onboarding process",
        "steps",
    }
    if any(signal in normalized for signal in process_signals):
        return "process workflow onboarding consultation booking plan delivery how it works"
    return query


def _stem_token(token: str) -> str:
    if len(token) <= 3 or not token.isascii():
        return token
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith("ing") and len(token) > 5:
        return token[:-3]
    if token.endswith("ed") and len(token) > 4:
        return token[:-2]
    if token.endswith("es") and len(token) > 4:
        return token[:-2]
    if token.endswith("s") and len(token) > 3:
        return token[:-1]
    return token


def _add_token(tokens: set[str], token: str) -> None:
    if not token or token in _TOKEN_STOPWORDS or len(token) <= 1:
        return
    tokens.add(token)
    stemmed = _stem_token(token)
    if stemmed and len(stemmed) > 1 and stemmed not in _TOKEN_STOPWORDS:
        tokens.add(stemmed)


def _tokenize(text: str) -> set[str]:
    tokens: set[str] = set()
    for token in _normalize(text).split():
        _add_token(tokens, token)
        for synonym in _TOKEN_SYNONYMS.get(token, set()):
            _add_token(tokens, synonym)
    return tokens


def _char_ngrams(text: str, n: int = 3) -> set[str]:
    compact = text.replace(" ", "")
    if not compact:
        return set()
    if len(compact) <= n:
        return {compact}
    return {compact[i : i + n] for i in range(len(compact) - n + 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = len(a.union(b))
    if union == 0:
        return 0.0
    return len(a.intersection(b)) / union


def _coerce_google_sheet_url_to_csv(url: str | None) -> str | None:
    if not url:
        return None
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return None
    if parsed.netloc != "docs.google.com":
        return url

    match = re.search(r"/spreadsheets/d/([a-zA-Z0-9_-]+)", parsed.path)
    if not match:
        return url

    sheet_id = match.group(1)
    query = parse_qs(parsed.query or "")
    fragment = parse_qs(parsed.fragment or "")
    gid = (query.get("gid", [None])[0] or fragment.get("gid", [None])[0] or "0").strip() or "0"
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"


def _read_csv_rows(csv_text: str) -> list[dict[str, str]]:
    sample = csv_text[:4096]
    delimiter = ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t")
        delimiter = dialect.delimiter
    except csv.Error:
        if "\t" in sample.splitlines()[0]:
            delimiter = "\t"
    rows = list(csv.DictReader(io.StringIO(csv_text), delimiter=delimiter))
    if not rows and delimiter != "\t" and "\t" in csv_text:
        rows = list(csv.DictReader(io.StringIO(csv_text), delimiter="\t"))
    return rows


def _parse_income_lpa(raw: str | None) -> float | None:
    text = (raw or "").strip().lower()
    if not text:
        return None
    compact = text.replace(",", "")
    match = re.search(r"(\d+(?:\.\d+)?)", compact)
    if not match:
        return None
    value = float(match.group(1))
    if "crore" in compact or re.search(r"\bcr\b", compact):
        return value * 100.0
    if "lakh" in compact or "lac" in compact or "lpa" in compact:
        return value
    if re.search(r"\bk\b", compact):
        return value / 100.0
    # Bare numeric values are treated as lakhs for booking checks.
    return value


_HINDI_HOUR_WORDS = {
    1: "एक",
    2: "दो",
    3: "तीन",
    4: "चार",
    5: "पांच",
    6: "छह",
    7: "सात",
    8: "आठ",
    9: "नौ",
    10: "दस",
    11: "ग्यारह",
    12: "बारह",
}


def _format_hinglish_spoken_time(time_24h: str) -> str:
    try:
        parsed = datetime.strptime(time_24h, "%H:%M")
    except ValueError:
        return time_24h

    hour = parsed.hour % 12 or 12
    minute = parsed.minute

    if minute == 0:
        return f"{_HINDI_HOUR_WORDS.get(hour, str(hour))} बजे"
    if minute == 15:
        return f"सवा {_HINDI_HOUR_WORDS.get(hour, str(hour))}"
    if minute == 30:
        if hour == 1:
            return "डेढ़ बजे"
        if hour == 2:
            return "ढाई बजे"
        return f"साढ़े {_HINDI_HOUR_WORDS.get(hour, str(hour))}"
    if minute == 45:
        next_hour = (hour % 12) + 1
        return f"पौने {_HINDI_HOUR_WORDS.get(next_hour, str(next_hour))}"

    # Keep uncommon minute values unchanged for safety.
    return time_24h


@dataclass(frozen=True)
class Settings:
    org_name: str
    assistant_goal: str
    assistant_style: str
    greeting: str
    prompt_template_path: str
    short_response_word_limit: int
    long_response_word_limit: int
    discovery_question_limit: int
    booking_enabled: bool
    booking_required_fields: list[str]
    booking_default_timezone: str

    faq_local_csv_path: str | None
    faq_sheet_csv_url: str | None
    faq_query_column: str | None
    faq_answer_column: str | None
    faq_query_hints: list[str]
    faq_answer_hints: list[str]
    faq_query_variant_separator: str
    faq_top_k: int
    faq_max_answer_chars: int
    faq_min_score: float
    faq_fallback_min_score: float
    faq_refresh_seconds: int
    faq_fetch_timeout_seconds: float

    stt_model: str
    stt_language: str
    llm_model: str
    llm_modalities: list[str]
    llm_tool_choice: str | None
    llm_temperature: float | None
    tts_enabled: bool
    elevenlabs_api_key: str | None
    elevenlabs_base_url: str | None
    tts_model: str | None
    tts_voice_id: str | None
    tts_speed: float
    tts_stability: float
    tts_similarity_boost: float
    tts_temperature: float | None
    use_noise_cancellation: bool
    preemptive_generation: bool
    idle_timeout_enabled: bool
    idle_prompt_after_seconds: int
    idle_disconnect_after_seconds: int
    idle_prompt_message: str

    @classmethod
    def from_env(cls) -> "Settings":
        sheet_csv_url = _coerce_google_sheet_url_to_csv(_env("FAQ_SHEET_CSV_URL"))
        sheet_id = _env("FAQ_SHEET_ID")
        sheet_gid = _env("FAQ_SHEET_GID", "0") or "0"
        if not sheet_csv_url and sheet_id:
            sheet_csv_url = (
                f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={sheet_gid}"
            )

        local_csv_path = _env("FAQ_LOCAL_CSV_PATH")
        if not local_csv_path and not sheet_csv_url:
            raise RuntimeError(
                "Configure FAQ source with FAQ_LOCAL_CSV_PATH or FAQ_SHEET_CSV_URL or FAQ_SHEET_ID."
            )

        tts_enabled = _env_bool("AGENT_TTS_ENABLED", True)
        elevenlabs_api_key = _env("ELEVENLABS_API_KEY")
        elevenlabs_base_url = _env("ELEVENLABS_BASE_URL")
        tts_model = _env("AGENT_TTS_MODEL", "eleven_flash_v2_5")
        tts_voice_id = _env("AGENT_TTS_VOICE_ID") or _env("AGENT_TTS_VOICE")
        tts_speed = _env_float("AGENT_TTS_SPEED", 0.95)
        tts_stability = _env_float("AGENT_TTS_STABILITY", 0.65)
        tts_similarity_boost = _env_float("AGENT_TTS_SIMILARITY_BOOST", 0.75)
        tts_temperature_raw = _env("AGENT_TTS_TEMPERATURE", "0.5")
        try:
            tts_temperature = (
                float(tts_temperature_raw) if tts_temperature_raw is not None else None
            )
        except ValueError:
            tts_temperature = None
        if tts_enabled and (not elevenlabs_api_key or not tts_model or not tts_voice_id):
            raise RuntimeError(
                "AGENT_TTS_ENABLED=true requires ELEVENLABS_API_KEY, AGENT_TTS_MODEL and AGENT_TTS_VOICE_ID."
            )

        booking_required_fields = _env_list(
            "BOOKING_REQUIRED_FIELDS",
            "date,time_24h,user_email",
        )
        if not booking_required_fields:
            booking_required_fields = ["date", "time_24h", "user_email"]
        llm_temperature_raw = _env("AGENT_LLM_TEMPERATURE", "0.5")
        try:
            llm_temperature = (
                float(llm_temperature_raw) if llm_temperature_raw is not None else None
            )
        except ValueError:
            llm_temperature = None

        return cls(
            org_name=_env_required("AGENT_ORG_NAME"),
            assistant_goal=_env(
                "AGENT_ASSISTANT_GOAL",
                "Educate users on offerings and help them make high-quality financial decisions.",
            )
            or "",
            assistant_style=_env(
                "AGENT_ASSISTANT_STYLE",
                "Consultative, sharp, concise, outcome-focused, and human.",
            )
            or "",
            greeting=_env_required("AGENT_GREETING"),
            prompt_template_path=_env("AGENT_PROMPT_TEMPLATE_PATH", "prompts/assistant_playbook.md")
            or "prompts/assistant_playbook.md",
            short_response_word_limit=max(20, _env_int("AGENT_SHORT_RESPONSE_WORD_LIMIT", 55)),
            long_response_word_limit=max(40, _env_int("AGENT_LONG_RESPONSE_WORD_LIMIT", 120)),
            discovery_question_limit=max(0, _env_int("AGENT_DISCOVERY_QUESTION_LIMIT", 1)),
            booking_enabled=is_calendly_configured() or bool(_env("CALENDLY_PUBLIC_BOOKING_URL")),
            booking_required_fields=booking_required_fields,
            booking_default_timezone=_env("BOOKING_DEFAULT_TIMEZONE", "Asia/Kolkata")
            or "Asia/Kolkata",
            faq_local_csv_path=local_csv_path,
            faq_sheet_csv_url=sheet_csv_url,
            faq_query_column=_env("FAQ_QUERY_COLUMN"),
            faq_answer_column=_env("FAQ_ANSWER_COLUMN"),
            faq_query_hints=_env_list("FAQ_QUERY_COLUMN_HINTS", "query,question,faq"),
            faq_answer_hints=_env_list("FAQ_ANSWER_COLUMN_HINTS", "answer,response,expected"),
            faq_query_variant_separator=_env("FAQ_QUERY_VARIANT_SEPARATOR", "||") or "||",
            faq_top_k=max(1, _env_int("FAQ_TOP_K", 2)),
            faq_max_answer_chars=max(200, _env_int("FAQ_MAX_ANSWER_CHARS", 1000)),
            faq_min_score=_env_float("FAQ_MIN_SCORE", 0.38),
            faq_fallback_min_score=_env_float("FAQ_FALLBACK_MIN_SCORE", 0.26),
            faq_refresh_seconds=max(30, _env_int("FAQ_REFRESH_SECONDS", 300)),
            faq_fetch_timeout_seconds=max(1.0, _env_float("FAQ_FETCH_TIMEOUT_SECONDS", 4.0)),
            stt_model=_env("AGENT_STT_MODEL", "nova-3") or "nova-3",
            stt_language=_env("AGENT_STT_LANGUAGE", "multi") or "multi",
            llm_model=_env_required("AGENT_LLM_MODEL"),
            llm_modalities=_env_list("AGENT_LLM_MODALITIES", "text"),
            llm_tool_choice=_env("AGENT_LLM_TOOL_CHOICE", "required"),
            llm_temperature=llm_temperature,
            tts_enabled=tts_enabled,
            elevenlabs_api_key=elevenlabs_api_key,
            elevenlabs_base_url=elevenlabs_base_url,
            tts_model=tts_model,
            tts_voice_id=tts_voice_id,
            tts_speed=tts_speed,
            tts_stability=tts_stability,
            tts_similarity_boost=tts_similarity_boost,
            tts_temperature=tts_temperature,
            use_noise_cancellation=_env_bool("AGENT_USE_NOISE_CANCELLATION", True),
            preemptive_generation=_env_bool("AGENT_PREEMPTIVE_GENERATION", True),
            idle_timeout_enabled=_env_bool("AGENT_IDLE_TIMEOUT_ENABLED", True),
            idle_prompt_after_seconds=max(15, _env_int("AGENT_IDLE_PROMPT_AFTER_SECONDS", 60)),
            idle_disconnect_after_seconds=max(
                15,
                _env_int("AGENT_IDLE_DISCONNECT_AFTER_SECONDS", 60),
            ),
            idle_prompt_message=(
                _strip_exclamation_marks(
                    _env("AGENT_IDLE_PROMPT_MESSAGE", "Are you still there?")
                    or "Are you still there?"
                )
                or "Are you still there?"
            ),
        )


@dataclass(frozen=True)
class FAQEntry:
    query: str
    answer: str
    normalized_query: str
    normalized_answer: str
    query_tokens: set[str]
    query_ngrams: set[str]
    answer_tokens: set[str]
    answer_ngrams: set[str]


@dataclass(frozen=True)
class FAQHit:
    entry: FAQEntry
    score: float


class FAQIndex:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._entries: list[FAQEntry] = []
        self._last_refresh = 0.0
        self._refresh_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    def preload_local(self) -> None:
        path = self._settings.faq_local_csv_path
        if not path:
            return
        local_path = Path(path)
        if not local_path.exists():
            return
        csv_text = local_path.read_text(encoding="utf-8-sig")
        entries = self._parse_entries(csv_text)
        if entries:
            self._entries = entries
            self._last_refresh = monotonic()
            logger.info("FAQ preloaded from local CSV with %s rows", len(entries))

    async def search(self, query: str) -> list[FAQHit]:
        if not self._entries:
            await self.refresh(force=True)
        elif self._needs_refresh():
            self._trigger_background_refresh()
        return self._rank(query)

    async def closest(self, query: str) -> FAQHit | None:
        if not self._entries:
            await self.refresh(force=True)
        elif self._needs_refresh():
            self._trigger_background_refresh()
        normalized_query = _normalize(query)
        if not normalized_query or not self._entries:
            return None

        query_tokens = _tokenize(query)
        query_ngrams = _char_ngrams(normalized_query)
        hits = [
            FAQHit(
                entry=entry,
                score=self._score(normalized_query, query_tokens, query_ngrams, entry),
            )
            for entry in self._entries
        ]
        hits.sort(key=lambda item: item.score, reverse=True)
        hits = self._dedupe_by_answer(hits)
        return hits[0] if hits else None

    def _needs_refresh(self) -> bool:
        return (monotonic() - self._last_refresh) >= self._settings.faq_refresh_seconds

    def _trigger_background_refresh(self) -> None:
        if self._refresh_task and not self._refresh_task.done():
            return
        self._refresh_task = asyncio.create_task(self.refresh(force=True))
        self._refresh_task.add_done_callback(self._on_refresh_done)

    def _on_refresh_done(self, task: asyncio.Task[None]) -> None:
        try:
            task.result()
        except Exception as exc:  # pragma: no cover
            logger.warning("Background FAQ refresh failed: %s", exc)

    async def refresh(self, *, force: bool = False) -> None:
        if not force and not self._needs_refresh():
            return
        async with self._lock:
            if not force and not self._needs_refresh():
                return
            csv_text = await self._load_csv_text()
            entries = self._parse_entries(csv_text)
            if entries:
                self._entries = entries
                self._last_refresh = monotonic()
                logger.info("FAQ index refreshed with %s rows", len(entries))
            elif not self._entries:
                logger.warning("FAQ refresh returned no valid rows")

    async def _load_csv_text(self) -> str:
        local_path = self._settings.faq_local_csv_path
        if local_path:
            path = Path(local_path)
            if path.exists():
                return await asyncio.to_thread(path.read_text, encoding="utf-8-sig")

        csv_url = self._settings.faq_sheet_csv_url
        if not csv_url:
            raise RuntimeError("No FAQ source configured.")

        timeout = aiohttp.ClientTimeout(total=self._settings.faq_fetch_timeout_seconds)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(csv_url) as response:
                if response.status != 200:
                    raise RuntimeError(f"FAQ fetch failed with status {response.status}")
                return await response.text()

    def _parse_entries(self, csv_text: str) -> list[FAQEntry]:
        rows = _read_csv_rows(csv_text)
        if not rows:
            return []

        query_col, answer_col = self._resolve_columns(rows[0].keys())
        if not query_col or not answer_col:
            return []

        entries: list[FAQEntry] = []
        separator = self._settings.faq_query_variant_separator
        for row in rows:
            raw_query = (row.get(query_col) or "").strip()
            raw_answer = (row.get(answer_col) or "").strip()
            if not raw_query or not raw_answer:
                continue

            variants = [v.strip() for v in raw_query.split(separator) if v.strip()]
            if not variants:
                variants = [raw_query]

            for variant in variants:
                normalized_query = _normalize(variant)
                normalized_answer = _normalize(raw_answer)
                if not normalized_query:
                    continue
                entries.append(
                    FAQEntry(
                        query=variant,
                        answer=raw_answer,
                        normalized_query=normalized_query,
                        normalized_answer=normalized_answer,
                        query_tokens=_tokenize(variant),
                        query_ngrams=_char_ngrams(normalized_query),
                        answer_tokens=_tokenize(raw_answer),
                        answer_ngrams=_char_ngrams(normalized_answer),
                    )
                )
        return entries

    def _resolve_columns(self, fieldnames: object) -> tuple[str | None, str | None]:
        names = [str(name) for name in fieldnames if name]
        if not names:
            return None, None

        if self._settings.faq_query_column and self._settings.faq_answer_column:
            query = self._settings.faq_query_column
            answer = self._settings.faq_answer_column
            if query in names and answer in names:
                return query, answer

        normalized_to_raw = {_normalize(name): name for name in names}
        query = self._find_column(normalized_to_raw, self._settings.faq_query_hints)
        answer = self._find_column(normalized_to_raw, self._settings.faq_answer_hints)

        if query and answer:
            return query, answer
        if len(names) >= 2:
            return names[0], names[1]
        return None, None

    def _find_column(self, normalized_to_raw: dict[str, str], hints: list[str]) -> str | None:
        normalized_hints = [_normalize(hint) for hint in hints]
        for hint in normalized_hints:
            if hint in normalized_to_raw:
                return normalized_to_raw[hint]

        for normalized_name, raw_name in normalized_to_raw.items():
            if any(hint and hint in normalized_name for hint in normalized_hints):
                return raw_name
        return None

    def _rank(self, query: str) -> list[FAQHit]:
        normalized_query = _normalize(query)
        if not normalized_query or not self._entries:
            return []

        query_tokens = _tokenize(query)
        query_ngrams = _char_ngrams(normalized_query)

        hits = [
            FAQHit(
                entry=entry,
                score=self._score(normalized_query, query_tokens, query_ngrams, entry),
            )
            for entry in self._entries
        ]
        hits.sort(key=lambda item: item.score, reverse=True)
        hits = self._dedupe_by_answer(hits)
        if not hits:
            return []

        short_query_relax = 0.06 if len(query_tokens) <= 2 else 0.0
        strong_cutoff = max(0.0, self._settings.faq_min_score - short_query_relax)
        strong_hits = [hit for hit in hits if hit.score >= strong_cutoff]
        if strong_hits:
            return strong_hits[: self._settings.faq_top_k]

        if hits[0].score >= self._settings.faq_fallback_min_score:
            return [hits[0]]
        return []

    def _dedupe_by_answer(self, hits: list[FAQHit]) -> list[FAQHit]:
        seen_answers: set[str] = set()
        unique_hits: list[FAQHit] = []
        for hit in hits:
            answer_key = hit.entry.normalized_answer
            if not answer_key or answer_key in seen_answers:
                continue
            seen_answers.add(answer_key)
            unique_hits.append(hit)
        return unique_hits

    def _score(
        self,
        normalized_query: str,
        query_tokens: set[str],
        query_ngrams: set[str],
        entry: FAQEntry,
    ) -> float:
        if normalized_query == entry.normalized_query:
            return 1.0

        overlap_query = len(query_tokens.intersection(entry.query_tokens))
        query_coverage = overlap_query / max(len(query_tokens), 1) if query_tokens else 0.0
        entry_coverage = overlap_query / max(len(entry.query_tokens), 1) if entry.query_tokens else 0.0
        token_f1 = (
            (2 * query_coverage * entry_coverage) / (query_coverage + entry_coverage)
            if query_coverage > 0 and entry_coverage > 0
            else 0.0
        )

        overlap_answer = len(query_tokens.intersection(entry.answer_tokens))
        answer_query_coverage = overlap_answer / max(len(query_tokens), 1) if query_tokens else 0.0
        answer_entry_coverage = (
            overlap_answer / max(len(entry.answer_tokens), 1) if entry.answer_tokens else 0.0
        )
        answer_f1 = (
            (2 * answer_query_coverage * answer_entry_coverage)
            / (answer_query_coverage + answer_entry_coverage)
            if answer_query_coverage > 0 and answer_entry_coverage > 0
            else 0.0
        )

        sequence_score = SequenceMatcher(None, normalized_query, entry.normalized_query).ratio()
        ngram_score = _jaccard(query_ngrams, entry.query_ngrams)
        answer_ngram_score = _jaccard(query_ngrams, entry.answer_ngrams)
        single_token_similarity = 0.0
        if len(query_tokens) == 1 and entry.query_tokens:
            query_token = next(iter(query_tokens))
            single_token_similarity = max(
                SequenceMatcher(None, query_token, entry_token).ratio()
                for entry_token in entry.query_tokens
            )
        contains_score = (
            1.0
            if normalized_query in entry.normalized_query or entry.normalized_query in normalized_query
            else 0.0
        )

        score = (
            (0.32 * entry_coverage)
            + (0.18 * query_coverage)
            + (0.18 * token_f1)
            + (0.11 * sequence_score)
            + (0.07 * ngram_score)
            + (0.02 * answer_query_coverage)
            + (0.01 * answer_f1)
            + (0.01 * answer_ngram_score)
            + (0.10 * single_token_similarity)
            + (0.01 * contains_score)
        )
        return min(score, 1.0)


def _load_prompt_template(path: str) -> str:
    template_path = Path(path)
    if not template_path.exists():
        raise RuntimeError(
            f"Missing prompt template at {path}. Set AGENT_PROMPT_TEMPLATE_PATH to a valid file."
        )
    return template_path.read_text(encoding="utf-8").strip()


def _build_instructions(settings: Settings) -> str:
    template_text = _load_prompt_template(settings.prompt_template_path)
    return Template(template_text).safe_substitute(
        org_name=settings.org_name,
        assistant_goal=settings.assistant_goal,
        assistant_style=settings.assistant_style,
        short_response_word_limit=settings.short_response_word_limit,
        long_response_word_limit=settings.long_response_word_limit,
        discovery_question_limit=settings.discovery_question_limit,
        booking_enabled="yes" if settings.booking_enabled else "no",
        booking_required_fields=", ".join(settings.booking_required_fields),
        booking_default_timezone=settings.booking_default_timezone,
    )


def _time_based_greeting(timezone_str: str) -> str:
    tz = ZoneInfo(timezone_str or "Asia/Kolkata")
    hour = datetime.now(tz).hour
    if 5 <= hour <= 11:
        return "Good morning"
    if 12 <= hour <= 16:
        return "Good afternoon"
    return "Good evening"


def _build_greeting(settings: Settings) -> str:
    time_greeting = _time_based_greeting(settings.booking_default_timezone)
    return _strip_exclamation_marks(
        Template(settings.greeting).safe_substitute(time_greeting=time_greeting)
    )


def _elevenlabs_v1_base_url(base_url: str | None) -> str:
    candidate = (base_url or "https://api.elevenlabs.io").strip().rstrip("/")
    if candidate.endswith("/v1"):
        return candidate
    return f"{candidate}/v1"


def _load_pronunciation_dictionary_cache() -> dict[str, str]:
    cache_path = _PRONUNCIATION_DICTIONARY_CACHE_PATH
    if not cache_path.exists():
        return {}
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if isinstance(v, str)}


def _save_pronunciation_dictionary_cache(
    *, file_sha256: str, dictionary_id: str, version_id: str
) -> None:
    cache_path = _PRONUNCIATION_DICTIONARY_CACHE_PATH
    payload = {
        "file_sha256": file_sha256,
        "dictionary_id": dictionary_id,
        "version_id": version_id,
    }
    try:
        cache_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        logger.warning("Failed to persist pronunciation dictionary cache: %s", exc)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8192), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _extract_dictionary_locator_values(payload: dict[str, Any]) -> tuple[str | None, str | None]:
    def _pick(d: dict[str, Any], *keys: str) -> str | None:
        for key in keys:
            value = d.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    dictionary_id = _pick(
        payload,
        "id",
        "dictionary_id",
        "pronunciation_dictionary_id",
    )
    version_id = _pick(
        payload,
        "version_id",
        "latest_version_id",
    )

    for container_key in ("pronunciation_dictionary", "dictionary"):
        nested = payload.get(container_key)
        if isinstance(nested, dict):
            dictionary_id = dictionary_id or _pick(
                nested,
                "id",
                "dictionary_id",
                "pronunciation_dictionary_id",
            )
            version_id = version_id or _pick(
                nested,
                "version_id",
                "latest_version_id",
            )

    versions = payload.get("versions")
    if not version_id and isinstance(versions, list):
        for item in versions:
            if isinstance(item, dict):
                version_id = _pick(item, "version_id", "id")
                if version_id:
                    break

    return dictionary_id, version_id


def _fetch_dictionary_version_id(
    *,
    base_v1_url: str,
    api_key: str,
    dictionary_id: str,
) -> str | None:
    try:
        resp = requests.get(
            f"{base_v1_url}/pronunciation-dictionaries/{dictionary_id}",
            headers={"xi-api-key": api_key, "Accept": "application/json"},
            timeout=15,
        )
    except Exception as exc:
        logger.warning("Failed to fetch pronunciation dictionary details: %s", exc)
        return None

    if resp.status_code >= 400:
        logger.warning(
            "Pronunciation dictionary details API error %s: %s",
            resp.status_code,
            resp.text,
        )
        return None

    try:
        payload = resp.json()
    except Exception:
        return None

    _, version_id = _extract_dictionary_locator_values(payload if isinstance(payload, dict) else {})
    return version_id


def _upload_pronunciation_dictionary(
    *,
    base_v1_url: str,
    api_key: str,
    dictionary_path: Path,
) -> tuple[str | None, str | None]:
    dictionary_name = dictionary_path.stem or "Custom Dictionary"
    try:
        with dictionary_path.open("rb") as handle:
            resp = requests.post(
                f"{base_v1_url}/pronunciation-dictionaries/add-from-file",
                headers={"xi-api-key": api_key, "Accept": "application/json"},
                data={"name": dictionary_name},
                files={"file": (dictionary_path.name, handle, "application/xml")},
                timeout=20,
            )
    except Exception as exc:
        logger.warning("Failed to upload pronunciation dictionary: %s", exc)
        return None, None

    if resp.status_code >= 400:
        logger.warning(
            "Pronunciation dictionary upload API error %s: %s",
            resp.status_code,
            resp.text,
        )
        return None, None

    try:
        payload = resp.json()
    except Exception:
        return None, None

    if not isinstance(payload, dict):
        return None, None

    dictionary_id, version_id = _extract_dictionary_locator_values(payload)
    if dictionary_id and not version_id:
        version_id = _fetch_dictionary_version_id(
            base_v1_url=base_v1_url,
            api_key=api_key,
            dictionary_id=dictionary_id,
        )
    return dictionary_id, version_id


def _build_pronunciation_dictionary_locators(settings: Settings) -> list[object]:
    locator_cls = getattr(elevenlabs, "PronunciationDictionaryLocator", None)
    if locator_cls is None:
        return []

    dictionary_path = _PRONUNCIATION_DICTIONARY_PATH
    if not dictionary_path.exists():
        return []
    if not settings.elevenlabs_api_key:
        return []

    try:
        file_sha256 = _sha256_file(dictionary_path)
    except Exception as exc:
        logger.warning("Failed to hash pronunciation dictionary file: %s", exc)
        return []

    dictionary_id: str | None = None
    version_id: str | None = None

    cache = _load_pronunciation_dictionary_cache()
    if cache.get("file_sha256") == file_sha256:
        dictionary_id = cache.get("dictionary_id")
        version_id = cache.get("version_id")

    if not dictionary_id or not version_id:
        base_v1_url = _elevenlabs_v1_base_url(settings.elevenlabs_base_url)
        dictionary_id, version_id = _upload_pronunciation_dictionary(
            base_v1_url=base_v1_url,
            api_key=settings.elevenlabs_api_key,
            dictionary_path=dictionary_path,
        )
        if dictionary_id and version_id:
            _save_pronunciation_dictionary_cache(
                file_sha256=file_sha256,
                dictionary_id=dictionary_id,
                version_id=version_id,
            )

    if not dictionary_id or not version_id:
        return []

    try:
        signature = inspect.signature(locator_cls.__init__)
        kwargs = {
            "dictionary_id": dictionary_id,
            "version_id": version_id,
        }
        filtered_kwargs = {k: v for k, v in kwargs.items() if k in signature.parameters}
        locator = locator_cls(**filtered_kwargs)
    except Exception as exc:
        logger.warning("Failed to build pronunciation dictionary locator: %s", exc)
        return []

    return [locator]


def _build_elevenlabs_tts(settings: Settings) -> object:
    voice_settings_kwargs: dict[str, float] = {
        "stability": settings.tts_stability,
        "similarity_boost": settings.tts_similarity_boost,
        "speed": settings.tts_speed,
    }
    voice_settings = None
    try:
        signature = inspect.signature(elevenlabs.VoiceSettings.__init__)
        filtered_voice_settings = {
            key: value
            for key, value in voice_settings_kwargs.items()
            if key in signature.parameters
        }
        if filtered_voice_settings:
            voice_settings = elevenlabs.VoiceSettings(**filtered_voice_settings)
    except Exception as exc:
        logger.warning("Failed to build ElevenLabs voice settings, using defaults: %s", exc)

    tts_kwargs: dict[str, object] = {
        "api_key": settings.elevenlabs_api_key,
        "base_url": settings.elevenlabs_base_url,
        "model": settings.tts_model,
        "voice_id": settings.tts_voice_id,
        "voice_settings": voice_settings,
        "auto_mode": True,
    }
    if settings.tts_temperature is not None:
        tts_kwargs["temperature"] = settings.tts_temperature
    pronunciation_dictionary_locators = _build_pronunciation_dictionary_locators(settings)
    if pronunciation_dictionary_locators:
        tts_kwargs["pronunciation_dictionary_locators"] = pronunciation_dictionary_locators

    signature = inspect.signature(elevenlabs.TTS.__init__)
    filtered_kwargs = {
        key: value
        for key, value in tts_kwargs.items()
        if key in signature.parameters and value is not None
    }
    return elevenlabs.TTS(**filtered_kwargs)


def _build_deepgram_stt(settings: Settings) -> object:
    kwargs: dict[str, object] = {
        "model": settings.stt_model,
        "language": settings.stt_language,
    }

    try:
        signature = inspect.signature(deepgram.STT.__init__)
        kwargs = {
            key: value
            for key, value in kwargs.items()
            if key in signature.parameters and value is not None
        }
    except Exception:
        pass

    try:
        return deepgram.STT(**kwargs)
    except TypeError:
        kwargs.pop("language", None)
        return deepgram.STT(**kwargs)


def _build_openai_llm(settings: Settings) -> object:
    kwargs: dict[str, object] = {
        "model": settings.llm_model,
    }
    if settings.llm_temperature is not None:
        kwargs["temperature"] = settings.llm_temperature
    if settings.llm_tool_choice:
        kwargs["tool_choice"] = settings.llm_tool_choice

    try:
        signature = inspect.signature(openai.LLM.__init__)
        kwargs = {
            key: value
            for key, value in kwargs.items()
            if key in signature.parameters and value is not None
        }
    except Exception:
        pass

    try:
        return openai.LLM(**kwargs)
    except TypeError:
        kwargs.pop("tool_choice", None)
        return openai.LLM(**kwargs)


class Assistant(Agent):
    def __init__(self, settings: Settings, faq_index: FAQIndex) -> None:
        self._settings = settings
        self._faq_index = faq_index
        self._active_booking: dict[str, str] | None = None
        self._active_booking_at: float = 0.0
        self._primary_intent_query: str | None = None
        self._glossary_streak = 0
        self._low_utility_streak = 0
        self._glossary_redirect_mode = False
        self._query_drift_prompted = False
        super().__init__(instructions=_build_instructions(settings))

    async def on_enter(self) -> None:
        try:
            await self._faq_index.refresh(force=True)
        except Exception as exc:
            logger.warning("FAQ warmup failed: %s", exc)

    @function_tool
    async def search_faq(self, query: str) -> str:
        raw_query = query.strip()
        if not raw_query:
            return "[FAQ_RESULT]\nstatus=NO_MATCH"

        normalized_query = _normalize(raw_query)
        if _is_fragment_query(normalized_query):
            logger.info("FAQ control status=FRAGMENT query=%s", query)
            return (
                "[FAQ_RESULT]\n"
                "status=FRAGMENT\n"
                "message=Sorry... I could not capture that clearly. Please say it once in one complete line."
            )

        if _is_booking_defer_query(normalized_query):
            self._glossary_streak = 0
            self._low_utility_streak = 0
            self._glossary_redirect_mode = False
            logger.info("FAQ control status=BOOKING_DEFERRED query=%s", query)
            return (
                "[FAQ_RESULT]\n"
                "status=BOOKING_DEFERRED\n"
                "message=Understood... no problem. We can book whenever you are ready."
            )

        if _is_brand_identity_check(normalized_query):
            self._glossary_streak = 0
            self._low_utility_streak = 0
            self._glossary_redirect_mode = False
            self._query_drift_prompted = False
            logger.info("FAQ control status=BRAND_IDENTITY_CHECK query=%s", query)
            return (
                "[FAQ_RESULT]\n"
                "status=BRAND_IDENTITY_CHECK\n"
                f"message=This is {self._settings.org_name}. I can help you with our services, pricing, process, or consultation booking."
            )

        if _is_out_of_scope_query(normalized_query):
            self._glossary_streak = 0
            self._glossary_redirect_mode = False
            self._low_utility_streak += 1
            logger.info("FAQ control status=OUT_OF_SCOPE query=%s", query)
            return (
                "[FAQ_RESULT]\n"
                "status=OUT_OF_SCOPE\n"
                "message=That's outside financial planning... I'm here to help with anything related to finance or our services."
            )

        mapped_query = _map_faq_query_intent(query)
        hits = await self._faq_index.search(query)
        if not hits and mapped_query != query:
            hits = await self._faq_index.search(mapped_query)
        has_faq_hit = bool(hits)

        is_glossary = _is_glossary_query(raw_query, normalized_query)
        if is_glossary:
            self._glossary_streak += 1
            self._low_utility_streak += 1
        else:
            self._glossary_streak = 0
            self._glossary_redirect_mode = False
            if _is_meaningful_user_intent(raw_query, normalized_query, has_faq_hit):
                self._low_utility_streak = 0
                self._query_drift_prompted = False
                if not self._primary_intent_query:
                    self._primary_intent_query = _squash_spaces(raw_query)
            else:
                self._low_utility_streak = 0

        if is_glossary and self._glossary_streak >= 3:
            theme, diagnostic_question = _detect_glossary_theme_and_question(normalized_query)
            if not self._glossary_redirect_mode:
                self._glossary_redirect_mode = True
                logger.info(
                    "FAQ control status=GLOSSARY_CONTAIN_AND_STEER streak=%s query=%s",
                    self._glossary_streak,
                    query,
                )
                lines = [
                    "[FAQ_RESULT]",
                    "status=GLOSSARY_CONTAIN_AND_STEER",
                    f"glossary_streak={self._glossary_streak}",
                    f"theme={theme}",
                    "containment=I can clarify key concepts briefly, but structured guidance tailored to you would be more effective in consultation.",
                    f"diagnostic_question={diagnostic_question}",
                ]
                if self._primary_intent_query:
                    lines.append(f"anchor_query={_squash_spaces(self._primary_intent_query)}")
                return "\n".join(lines)
            lines = [
                "[FAQ_RESULT]",
                "status=GLOSSARY_REDIRECT_ONLY",
                f"glossary_streak={self._glossary_streak}",
                f"theme={theme}",
                f"diagnostic_question={diagnostic_question}",
                "message=If we keep going term-by-term, this can continue for long.",
            ]
            logger.info(
                "FAQ control status=GLOSSARY_REDIRECT_ONLY streak=%s query=%s",
                self._glossary_streak,
                query,
            )
            if self._primary_intent_query:
                lines.append(f"anchor_query={_squash_spaces(self._primary_intent_query)}")
            return "\n".join(lines)

        if self._low_utility_streak >= 6:
            if self._query_drift_prompted:
                return "[FAQ_RESULT]\nstatus=NO_MATCH"
            self._query_drift_prompted = True
            logger.info(
                "FAQ control status=QUERY_DRIFT streak=%s query=%s",
                self._low_utility_streak,
                query,
            )
            return (
                "[FAQ_RESULT]\n"
                "status=QUERY_DRIFT\n"
                "closure_line=For a deeper, personalized understanding, I can book a consultation if you'd like."
            )

        if not hits:
            logger.info("FAQ no-match for query: %s", query)
            closest = await self._faq_index.closest(query)
            if closest:
                return (
                    "[FAQ_RESULT]\n"
                    "status=NO_MATCH\n"
                    f"closest_query={closest.entry.query}\n"
                    f"closest_score={closest.score:.2f}"
                )
            return "[FAQ_RESULT]\nstatus=NO_MATCH"

        parts: list[str] = [f"[FAQ_RESULT]\nstatus=MATCH\nmatch_count={len(hits)}"]
        for i, hit in enumerate(hits, start=1):
            answer = _squash_spaces(hit.entry.answer)
            if len(answer) > self._settings.faq_max_answer_chars:
                answer = answer[: self._settings.faq_max_answer_chars].rstrip() + "..."
            parts.append(
                f"[FAQ {i} | score={hit.score:.2f}]\nQ: {hit.entry.query}\nA: {answer}"
            )
        return "\n\n".join(parts)

    @function_tool
    async def get_current_ist_datetime(self) -> str:
        now = datetime.now(ZoneInfo("Asia/Kolkata"))
        return "\n".join(
            [
                "[IST_NOW]",
                f"iso={now.isoformat()}",
                f"date={now.strftime('%Y-%m-%d')}",
                f"time_24h={now.strftime('%H:%M')}",
                f"weekday={now.strftime('%A')}",
                "timezone=Asia/Kolkata",
            ]
        )

    @function_tool
    async def book_consultation(
        self,
        date: str,
        time_24h: str,
        timezone_str: str | None = None,
        user_name: str | None = None,
        user_email: str | None = None,
        user_phone: str | None = None,
        questions_and_answers: list[dict[str, str]] | None = None,
    ) -> str:
        requested_tz = (timezone_str or self._settings.booking_default_timezone).strip()
        requested_date = (date or "").strip()
        requested_time = (time_24h or "").strip()
        if self._active_booking:
            active = self._active_booking
            same_slot = (
                requested_date == active.get("date_iso", "")
                and requested_time == active.get("time_24h", "")
                and requested_tz == active.get("timezone", "")
            )
            if same_slot:
                result = {
                    "success": True,
                    "message": "Consultation is already confirmed for this slot.",
                    "event_uri": active.get("event_uri", ""),
                    "date_iso": active.get("date_iso", ""),
                    "time_24h": active.get("time_24h", ""),
                    "time_display": active.get("time_display", ""),
                    "timezone": active.get("timezone", ""),
                    "idempotent_replay": True,
                    "active_booking_age_seconds": int(max(0, monotonic() - self._active_booking_at)),
                }
            else:
                result = {
                    "success": False,
                    "error": "ACTIVE_BOOKING_EXISTS",
                    "message": (
                        "A consultation is already booked. "
                        "If the user wants a new slot, confirm reschedule and cancel the current booking first."
                    ),
                    "event_uri": active.get("event_uri", ""),
                    "date_iso": active.get("date_iso", ""),
                    "time_24h": active.get("time_24h", ""),
                    "time_display": active.get("time_display", ""),
                    "timezone": active.get("timezone", ""),
                }
            return self._format_booking_result(
                result=result,
                time_24h=time_24h,
                timezone_str=timezone_str,
            )

        tokens = push_session_context()
        try:
            result = await book_calendly_appointment(
                date=date,
                time_24h=time_24h,
                timezone_str=(timezone_str or self._settings.booking_default_timezone),
                user_name=user_name,
                user_email=user_email,
                user_phone=user_phone,
                questions_and_answers=questions_and_answers,
            )
        finally:
            pop_session_context(tokens)

        if bool(result.get("success")):
            self._active_booking = {
                "event_uri": str(result.get("event_uri") or "").strip(),
                "date_iso": str(result.get("date_iso") or "").strip(),
                "time_24h": str(result.get("time_24h") or time_24h).strip(),
                "time_display": str(result.get("time_display") or "").strip(),
                "timezone": str(result.get("timezone") or requested_tz).strip(),
            }
            self._active_booking_at = monotonic()

        return self._format_booking_result(
            result=result,
            time_24h=time_24h,
            timezone_str=timezone_str,
        )

    def _format_booking_result(
        self,
        *,
        result: dict[str, object],
        time_24h: str,
        timezone_str: str | None,
    ) -> str:
        success = bool(result.get("success"))
        error = str(result.get("error") or "")
        if success:
            status = "CONFIRMED"
        elif error == "ACTIVE_BOOKING_EXISTS":
            status = "ALREADY_BOOKED"
        elif error in {
            "CONTACT_DETAILS_REQUIRED",
            "EMAIL_REQUIRED",
            "EMAIL_INVALID",
            "EMAIL_DOMAIN_TYPO",
            "INVALID_EMAIL_DOMAIN",
            "NAME_REQUIRED",
            "PHONE_REQUIRED",
            "INVALID_DATE",
            "INVALID_DATETIME",
            "TIME_IN_PAST",
            "INVALID_PHONE",
            "CALENDLY_REQUIRED_QA_MISSING",
        }:
            status = "NEEDS_DETAILS"
        elif error in {"OUTSIDE_WORKING_DAYS", "OUTSIDE_WORKING_HOURS"}:
            status = "OUTSIDE_POLICY"
        elif error == "CALENDLY_API_NOT_CONFIGURED":
            status = "UNAVAILABLE"
        else:
            status = "FAILED"

        required_questions = result.get("required_questions") or []
        if not isinstance(required_questions, list):
            required_questions = []
        lines = [
            "[BOOKING_RESULT]",
            f"status={status}",
            f"success={'true' if success else 'false'}",
        ]
        if error:
            lines.append(f"error={error}")
        message = str(result.get("message") or "").strip()
        if message:
            lines.append(f"message={message}")
        fallback_url = str(result.get("fallback_url") or "").strip()
        if fallback_url:
            lines.append(f"fallback_url={fallback_url}")
        event_uri = str(result.get("event_uri") or "").strip()
        if event_uri:
            lines.append(f"event_uri={event_uri}")
        invitee = result.get("invitee")
        invitee_email = ""
        if isinstance(invitee, dict):
            invitee_email = str(invitee.get("email") or "").strip()
        if invitee_email:
            lines.append(f"invitee_email={invitee_email}")
            lines.append(f"invitee_email_redacted={redact_email(invitee_email)}")
        date_iso = str(result.get("date_iso") or "").strip()
        if date_iso:
            lines.append(f"date_iso={date_iso}")
        time_value = str(result.get("time_24h") or time_24h).strip()
        if time_value:
            lines.append(f"time_24h={time_value}")
            lines.append(f"time_spoken_hinglish={_format_hinglish_spoken_time(time_value)}")
        time_display = str(result.get("time_display") or "").strip()
        if time_display:
            lines.append(f"time_display={time_display}")
        timezone_value = str(result.get("timezone") or timezone_str or "").strip()
        if timezone_value:
            lines.append(f"timezone={timezone_value}")
        if required_questions:
            lines.append(
                "required_questions=" + " || ".join(str(item).strip() for item in required_questions if item)
            )
        lines.append(f"result_json={json.dumps(result, ensure_ascii=False)}")
        return "\n".join(lines)

    @function_tool
    async def get_booking_slots(
        self,
        date: str | None = None,
        time_24h: str | None = None,
        timezone_str: str | None = None,
        max_slots: int | None = 3,
        time_range_start: str | None = None,
        time_range_end: str | None = None,
        include_all: bool = False,
        slot_strategy: str | None = None,
        employment_type: str | None = None,
        annual_income: str | None = None,
        city: str | None = None,
        consultation_mode: str | None = None,
    ) -> str:
        tz = timezone_str or self._settings.booking_default_timezone
        income_lpa = _parse_income_lpa(annual_income)
        # Evaluate non-TG eligibility as soon as income is available.
        # Do not force city/mode collection before this check.
        if income_lpa is not None and income_lpa <= 8:
            return "[BOOKING_SLOTS]\nstatus=INELIGIBLE\nminimum_lpa=8"

        missing: list[str] = []
        for key, value in (
            ("employment_type", employment_type),
            ("annual_income", annual_income),
            ("city", city),
            ("consultation_mode", consultation_mode),
        ):
            if not value or str(value).strip().lower() in {"na", "n/a", "unknown", "nil", "none"}:
                missing.append(key)
        if missing:
            return "[BOOKING_SLOTS]\nstatus=NEEDS_PROFILE\nmissing=" + ",".join(missing)
        if income_lpa is None:
            return "[BOOKING_SLOTS]\nstatus=NEEDS_PROFILE\nmissing=annual_income_confirmation"

        result = await get_available_slots(
            date=date,
            time_24h=time_24h,
            timezone_str=tz,
            max_slots=max_slots,
            time_range_start=time_range_start,
            time_range_end=time_range_end,
            include_all=include_all,
            slot_strategy=slot_strategy,
        )
        if not result.get("success"):
            error = str(result.get("error") or "")
            status = "OUTSIDE_POLICY" if error in {"OUTSIDE_WORKING_DAYS", "OUTSIDE_WORKING_HOURS"} else "ERROR"
            lines = ["[BOOKING_SLOTS]", f"status={status}"]
            if error:
                lines.append(f"error={error}")
            message = str(result.get("message") or "").strip()
            if message:
                lines.append(f"message={message}")
            return "\n".join(lines)

        available = result.get("available")
        status = "AVAILABLE" if available is True else "UNAVAILABLE" if available is False else "SLOTS"
        lines = ["[BOOKING_SLOTS]", f"status={status}", f"timezone={tz}"]
        if date:
            lines.append(f"requested_date={result.get('requested_date') or date}")
        if time_24h:
            lines.append(f"requested_time_24h={result.get('requested_time_24h') or time_24h}")
        slots = result.get("slots") or []
        lines.append(f"slot_count={len(slots)}")
        for idx, slot in enumerate(slots, start=1):
            slot_time_24h = str(slot.get("time_24h", "")).strip()
            lines.append(
                "slot_{i}_date={date}\nslot_{i}_time_24h={time}\nslot_{i}_time_display={disp}\nslot_{i}_time_spoken_hinglish={spoken}\nslot_{i}_weekday={weekday}".format(
                    i=idx,
                    date=slot.get("date_iso", ""),
                    time=slot_time_24h,
                    disp=slot.get("time_display", ""),
                    spoken=_format_hinglish_spoken_time(slot_time_24h),
                    weekday=slot.get("weekday", ""),
                )
            )
        return "\n".join(lines)

    @function_tool
    async def cancel_consultation(
        self,
        event_uri: str,
        reason: str | None = None,
        confirm_cancel: bool = False,
    ) -> str:
        if not confirm_cancel:
            return (
                "[BOOKING_CANCEL_RESULT]\n"
                "status=NEEDS_CONFIRMATION\n"
                "success=false\n"
                "message=Cancellation requires explicit user confirmation. Ask the user to confirm cancellation first."
            )
        result = await cancel_calendly_appointment(event_uri=event_uri, reason=reason)
        if bool(result.get("success")):
            active_event_uri = str((self._active_booking or {}).get("event_uri") or "").strip()
            requested_event_uri = str(event_uri or "").strip()
            if active_event_uri and active_event_uri == requested_event_uri:
                self._active_booking = None
                self._active_booking_at = 0.0

        success = bool(result.get("success"))
        status = "CANCELLED" if success else "FAILED"
        lines = [
            "[BOOKING_CANCEL_RESULT]",
            f"status={status}",
            f"success={'true' if success else 'false'}",
        ]
        error = str(result.get("error") or "").strip()
        if error:
            lines.append(f"error={error}")
        message = str(result.get("message") or "").strip()
        if message:
            lines.append(f"message={message}")
        result_event_uri = str(result.get("event_uri") or "").strip()
        if result_event_uri:
            lines.append(f"event_uri={result_event_uri}")
        lines.append(f"result_json={json.dumps(result, ensure_ascii=False)}")
        return "\n".join(lines)


def _extract_session_identity(ctx: agents.JobContext) -> tuple[str, str]:
    email = ""
    name = ""
    room = getattr(ctx, "room", None)
    remote_participants = getattr(room, "remote_participants", None)
    participants = []
    if isinstance(remote_participants, dict):
        participants = list(remote_participants.values())
    elif isinstance(remote_participants, list):
        participants = remote_participants
    if not participants:
        return email, name

    participant = participants[0]
    identity = str(getattr(participant, "identity", "") or "").strip()
    if "@" in identity:
        email = identity

    attributes = getattr(participant, "attributes", None)
    if isinstance(attributes, dict):
        email = str(attributes.get("email") or email or "").strip()
        name = str(
            attributes.get("name")
            or attributes.get("full_name")
            or attributes.get("display_name")
            or name
            or ""
        ).strip()

    metadata = getattr(participant, "metadata", None)
    if isinstance(metadata, str) and metadata.strip():
        try:
            parsed = json.loads(metadata)
            if isinstance(parsed, dict):
                email = str(parsed.get("email") or email or "").strip()
                name = str(
                    parsed.get("name")
                    or parsed.get("full_name")
                    or parsed.get("display_name")
                    or name
                    or ""
                ).strip()
        except Exception:
            pass
    return email, name


def prewarm(proc: agents.JobProcess) -> None:
    settings = Settings.from_env()
    _build_instructions(settings)
    faq_index = FAQIndex(settings)
    faq_index.preload_local()
    proc.userdata["settings"] = settings
    proc.userdata["faq_index"] = faq_index


async def entrypoint(ctx: agents.JobContext) -> None:
    settings: Settings = ctx.proc.userdata.get("settings") or Settings.from_env()
    faq_index: FAQIndex = ctx.proc.userdata.get("faq_index") or FAQIndex(settings)
    session_email, session_name = _extract_session_identity(ctx)
    set_latest_session(email=session_email, name=session_name)

    stt_model = _build_deepgram_stt(settings)
    llm_model = _build_openai_llm(settings)

    tts_model = None
    if settings.tts_enabled:
        tts_model = _build_elevenlabs_tts(settings)

    session_kwargs: dict[str, object] = {
        "stt": stt_model,
        "llm": llm_model,
        "tts": tts_model,
        "vad": silero.VAD.load(
            min_speech_duration=0.30,
            min_silence_duration=0.75,
            prefix_padding_duration=0.15,
            activation_threshold=0.60,
        ),
        "preemptive_generation": settings.preemptive_generation,
    }
    try:
        session_params = inspect.signature(AgentSession).parameters
    except Exception:
        session_params = {}
    if settings.idle_timeout_enabled and "user_away_timeout" in session_params:
        session_kwargs["user_away_timeout"] = settings.idle_prompt_after_seconds

    session = AgentSession(**session_kwargs)

    idle_disconnect_task: asyncio.Task[None] | None = None
    idle_watchdog_task: asyncio.Task[None] | None = None
    idle_prompt_sent = False
    idle_closed = False
    last_user_activity_at = monotonic()

    def _cancel_idle_disconnect_task() -> None:
        nonlocal idle_disconnect_task
        if idle_disconnect_task and not idle_disconnect_task.done():
            idle_disconnect_task.cancel()
        idle_disconnect_task = None

    def _cancel_idle_watchdog_task() -> None:
        nonlocal idle_watchdog_task
        if idle_watchdog_task and not idle_watchdog_task.done():
            idle_watchdog_task.cancel()
        idle_watchdog_task = None

    def _mark_user_active() -> None:
        nonlocal idle_prompt_sent, last_user_activity_at
        idle_prompt_sent = False
        last_user_activity_at = monotonic()
        _cancel_idle_disconnect_task()

    async def _idle_watchdog_loop() -> None:
        while settings.idle_timeout_enabled and not idle_closed:
            try:
                await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                return
            if idle_prompt_sent:
                continue
            if (monotonic() - last_user_activity_at) < settings.idle_prompt_after_seconds:
                continue
            await _handle_user_away()

    async def _close_session_for_idle() -> None:
        nonlocal idle_closed
        try:
            await asyncio.sleep(settings.idle_disconnect_after_seconds)
            if idle_closed:
                return
            idle_closed = True
            logger.info(
                "Closing session due to user inactivity (prompt_after=%ss, disconnect_after=%ss)",
                settings.idle_prompt_after_seconds,
                settings.idle_disconnect_after_seconds,
            )
            await session.aclose()
            shutdown = getattr(ctx, "shutdown", None)
            if callable(shutdown):
                maybe_awaitable = shutdown("idle_timeout")
                if inspect.isawaitable(maybe_awaitable):
                    await maybe_awaitable
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Failed while closing idle session")

    async def _handle_user_away() -> None:
        nonlocal idle_prompt_sent, idle_disconnect_task
        if not settings.idle_timeout_enabled or idle_closed or idle_prompt_sent:
            return
        idle_prompt_sent = True
        try:
            await session.say(settings.idle_prompt_message, allow_interruptions=True)
        except Exception:
            logger.exception("Failed to send idle prompt")
        _cancel_idle_disconnect_task()
        idle_disconnect_task = asyncio.create_task(_close_session_for_idle())

    if settings.idle_timeout_enabled and hasattr(session, "on"):

        @session.on("user_state_changed")
        def _on_user_state_changed(event: object) -> None:
            if idle_closed:
                return
            new_state = str(getattr(event, "new_state", "") or "").lower()
            if new_state == "away":
                asyncio.create_task(_handle_user_away())
                return
            _mark_user_active()

        @session.on("user_input_transcribed")
        def _on_user_input_transcribed(_: object) -> None:
            if idle_closed:
                return
            _mark_user_active()

        @session.on("conversation_item_added")
        def _on_conversation_item_added(event: object) -> None:
            if idle_closed:
                return
            item = getattr(event, "item", None)
            role = str(getattr(item, "role", "") or "").lower()
            if role == "user":
                _mark_user_active()

        @session.on("close")
        def _on_session_close(_: object) -> None:
            nonlocal idle_closed
            idle_closed = True
            _cancel_idle_disconnect_task()
            _cancel_idle_watchdog_task()

    if settings.idle_timeout_enabled:
        idle_watchdog_task = asyncio.create_task(_idle_watchdog_loop())

    room_input_options = (
        RoomInputOptions(noise_cancellation=noise_cancellation.BVC())
        if settings.use_noise_cancellation
        else RoomInputOptions()
    )

    await session.start(
        room=ctx.room,
        agent=Assistant(settings=settings, faq_index=faq_index),
        room_input_options=room_input_options,
    )

    await session.say(_build_greeting(settings), allow_interruptions=True)


if __name__ == "__main__":
    agents.cli.run_app(
        agents.WorkerOptions(
            entrypoint_fnc=entrypoint,
            prewarm_fnc=prewarm,
        )
    )
