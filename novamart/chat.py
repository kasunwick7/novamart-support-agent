"""Command-line chat with the NovaMart support agent.

Run: uv run python -m novamart.chat [--debug]

Each run is one conversation. Foundry keeps the conversation history; this code
sends one message per turn, reads the response itself (no automatic function
calling) and prints the reply with a "Source:" line built from file citations.
--debug prints an activity view (file searches, cited files, tokens, latency)
before each reply.
"""

import argparse
import sys
import logging
import time
from dataclasses import dataclass
from datetime import date

from azure.ai.projects import AIProjectClient
from azure.core.exceptions import ClientAuthenticationError, HttpResponseError
from azure.identity import DefaultAzureCredential
from openai import APIError, OpenAI

from novamart import replies
from novamart.config import ConfigError, Settings, load_settings
from novamart.logging_setup import log_event, set_conversation_id, setup_logging

EXIT_WORDS = {"quit", "exit", "bye"}

# Minimal safety net until story 7 adds retries: the customer never sees a stack trace.
FAILED_TURN_REPLY = "Sorry, something went wrong on our side. Please try again, or contact the NovaMart Help Centre."
# The model returned no usable answer (cut off or empty); never show a Source line without an answer.
NO_ANSWER_REPLY = (
    "Sorry, I couldn't put together an answer to that. Please ask again, or contact the NovaMart Help Centre."
)


@dataclass
class Turn:
    """What happened in one turn: the reply shown plus what the debug view needs."""

    reply: str
    file_search_queries: list[list[str]]
    cited_files: list[str]
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    latency_ms: int
    agent_version: str
    status: str
    source_shown: bool


def start_conversation(openai: OpenAI, today: date) -> str:
    """Create a Foundry conversation that starts with today's date for the agent."""
    conversation = openai.conversations.create(
        items=[{"type": "message", "role": "developer", "content": f"Today's date is {today:%A %d %B %Y}."}]
    )
    return conversation.id


def _agent_version(response: object) -> str:
    """The agent version Foundry ran, from the response's agent_reference (a dict extra field)."""
    agent_ref = getattr(response, "agent_reference", None)
    return str(agent_ref.get("version", "?")) if isinstance(agent_ref, dict) else "?"


def run_turn(openai: OpenAI, settings: Settings, conversation_id: str, user_text: str) -> Turn:
    """Send one customer message to the agent and build the reply from its response."""
    started = time.perf_counter()
    response = openai.responses.create(
        conversation=conversation_id,
        input=user_text,
        extra_body={"agent_reference": {"name": settings.agent_name, "type": "agent_reference"}},
    )
    latency_ms = round((time.perf_counter() - started) * 1000)

    cited = replies.cited_files(response)
    text = replies.reply_text(response)
    status = getattr(response, "status", None) or "completed"
    # A cut-off or empty answer gets a fixed fallback with no Source line.
    answered = status == "completed" and bool(text)
    reply = replies.with_source(text, cited) if answered else NO_ANSWER_REPLY
    usage = response.usage
    turn = Turn(
        reply=reply,
        file_search_queries=replies.file_search_queries(response),
        cited_files=cited,
        input_tokens=usage.input_tokens if usage else 0,
        output_tokens=usage.output_tokens if usage else 0,
        reasoning_tokens=usage.output_tokens_details.reasoning_tokens if usage else 0,
        latency_ms=latency_ms,
        agent_version=_agent_version(response),
        status=status,
        # with_source strips any model-written source line, so a last line starting
        # "Source: " can only be the one our code added.
        source_shown=reply.rsplit("\n", 1)[-1].startswith("Source: "),
    )
    log_event(
        "turn_completed",
        level=logging.INFO if answered else logging.WARNING,
        response_id=response.id,
        status=turn.status,
        fallback=not answered,
        agent_version=turn.agent_version,
        latency_ms=turn.latency_ms,
        file_search_calls=len(turn.file_search_queries),
        cited_files=turn.cited_files,
        source_shown=turn.source_shown,
        input_tokens=turn.input_tokens,
        output_tokens=turn.output_tokens,
        reasoning_tokens=turn.reasoning_tokens,
    )
    return turn


def print_activity(turn: Turn) -> None:
    """The --debug activity view, printed before the reply."""
    for queries in turn.file_search_queries:
        print(f"  [activity] file_search: {' | '.join(queries)}")
    if not turn.file_search_queries:
        print("  [activity] no file search")
    print(f"  [activity] cited files: {', '.join(turn.cited_files) or 'none'}")
    print(
        f"  [activity] agent v{turn.agent_version} · {turn.latency_ms / 1000:.1f} s · "
        f"tokens in {turn.input_tokens}, out {turn.output_tokens} (reasoning {turn.reasoning_tokens})"
    )


def chat(openai: OpenAI, settings: Settings, debug: bool) -> None:
    conversation_id = start_conversation(openai, date.today())
    set_conversation_id(conversation_id)
    log_event("conversation_started", agent=settings.agent_name)
    print("NovaMart support. Type your question, or 'quit' to leave.")
    if debug:
        print(f"  [activity] conversation {conversation_id}")

    while True:
        try:
            user_text = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not user_text:
            continue
        if user_text.lower() in EXIT_WORDS:
            break
        try:
            turn = run_turn(openai, settings, conversation_id, user_text)
        except APIError as exc:
            # Log the error type and HTTP status only: the message may echo customer text.
            log_event(
                "turn_failed",
                level=logging.ERROR,
                error=type(exc).__name__,
                status_code=getattr(exc, "status_code", None),
            )
            print(f"\nNovaMart: {FAILED_TURN_REPLY}")
            continue
        except KeyboardInterrupt:
            print()
            break
        if debug:
            print_activity(turn)
        print(f"\nNovaMart: {turn.reply}")

    log_event("conversation_ended")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chat with the NovaMart support agent.")
    parser.add_argument("--debug", action="store_true", help="show file searches, citations, tokens and latency")
    args = parser.parse_args(argv)

    # Windows consoles and pipes default to an old code page that cannot print
    # characters such as curly quotes or arrows; replies are always UTF-8.
    # Only real text streams can be reconfigured (test harnesses swap them out).
    for stream in (sys.stdout, sys.stdin):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    setup_logging()
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1

    try:
        with (
            DefaultAzureCredential() as credential,
            AIProjectClient(endpoint=settings.project_endpoint, credential=credential) as project,
            project.get_openai_client() as openai,
        ):
            chat(openai, settings, args.debug)
    except ClientAuthenticationError:
        print("Not signed in to Azure. Run: az login --tenant 3riveinterview.onmicrosoft.com", file=sys.stderr)
        return 1
    except (APIError, HttpResponseError) as exc:
        # Fails before the first turn, e.g. wrong endpoint or missing role on the project.
        print(f"Could not start a conversation with the agent ({type(exc).__name__}). "
              "Check FOUNDRY_PROJECT_ENDPOINT and your access to the project.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print()
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
