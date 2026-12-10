"""Command-line chat with the NovaMart support agent.

Run: uv run python -m novamart.chat [--debug]

Each run is one conversation. Foundry keeps the conversation history; this code
sends one message per turn, reads the response itself and prints the reply with
a "Source:" line built from file citations.

Tool calls run in our own loop (no automatic function calling): when the model
asks for a tool, tools.dispatch runs it against this conversation's Session (trust
state held in code), and the JSON result goes back on the same conversation, at
most MAX_TOOL_ROUNDS times per turn.

Guardrails (story 4), in the order a message meets them:
1. input_guard.check_message: empty or oversized messages never reach the model;
2. rate_limit.TokenBucket: too many messages too fast get "please slow down";
3. tools.dispatch: every tool argument is checked against the tool's schema;
4. reply_check.check_reply: a reply that breaks a rule is replaced by SAFE_REPLY.

Failures (story 7): every Foundry call goes through retry.call_with_retry (429, 5xx
and connection errors retried with backoff, logged); a failed file search replaces
the reply; and any error left over in a turn becomes a fallback reply pointing to
the Help Centre, never a stack trace. The chat carries on with the next message.

--debug prints an activity view (file searches and what they returned, tool calls
with their raw results, session state, cited files, blocked replies, tokens,
latency) before each reply, and says when a message was stopped before the model.
"""

import argparse
import sys
import logging
import time
from dataclasses import dataclass, field
from datetime import date

from azure.ai.projects import AIProjectClient
from azure.core.exceptions import ClientAuthenticationError, HttpResponseError
from azure.identity import DefaultAzureCredential
from openai import APIError, BadRequestError, OpenAI

from novamart import replies, reply_check, tools
from novamart.config import ConfigError, Settings, load_settings
from novamart.input_guard import Rejection, check_message
from novamart.logging_setup import log_event, set_conversation_id, setup_logging
from novamart.rate_limit import SLOW_DOWN_REPLY, TokenBucket
from novamart.retry import CLIENT_OPTIONS, call_with_retry
from novamart.session import MAX_FAILED_LOOKUPS, Session

EXIT_WORDS = {"quit", "exit", "bye"}
# A line holding only this starts a multi-line message; the next such line ends it.
PASTE_MARKER = '"""'

# Model calls that may ask for tools in one turn. One order lookup needs one round;
# the cap stops a model (or injected text) from looping on tools forever.
MAX_TOOL_ROUNDS = 5
# The result recorded for tool calls left over when the round limit stops the loop.
TOOL_ROUND_LIMIT = {"ok": False, "error": "tool_round_limit", "message": "Too many tool calls in one turn."}

# Shown when a turn fails after any retries: the customer never sees a stack trace
# or error text, and the chat carries on.
FAILED_TURN_REPLY = "Sorry, something went wrong on our side. Please try again, or contact the NovaMart Help Centre."
# File search failed, so any policy answer would be unchecked against the documents.
SEARCH_FAILED_REPLY = (
    "Sorry, I can't check our policy documents right now. Please try again in a moment, "
    "or contact the NovaMart Help Centre."
)
# The model returned no usable answer (cut off or empty); never show a Source line without an answer.
NO_ANSWER_REPLY = (
    "Sorry, I couldn't put together an answer to that. Please ask again, or contact the NovaMart Help Centre."
)
# Foundry's content filters or Prompt Shields refused the customer's message: a
# guardrail decision, not an error. Never repeats the message.
CONTENT_FILTERED_REPLY = (
    "I can't help with that message as it's written. If you have a question about returns, warranty, "
    "shipping or an order, please describe it in your own words and I'll be glad to help."
)


@dataclass
class ToolCall:
    """One tool call in a turn: what the model asked for and the exact JSON it got back."""

    name: str
    arguments: str
    output: str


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
    tool_calls: list[ToolCall]
    session: Session
    retrieved_files: list[str]  # what file search returned this turn
    blocked_rules: list[str]  # reply_check rules the model's reply broke; empty if shown as is
    blocked_text: str | None  # the replaced reply, for the --debug view only
    filtered_by: list[str] = field(default_factory=list)  # Foundry filters that refused the message
    failed_searches: int = 0  # file search calls that failed; any failure replaces the reply


def content_filters_fired(exc: APIError) -> list[str] | None:
    """The Foundry filters that refused a request (e.g. ["jailbreak"]), or None if exc is another error.

    The 400 body lists each filter's result; Prompt Shields appears as "jailbreak".
    """
    if not isinstance(exc, BadRequestError) or getattr(exc, "code", None) != "content_filter":
        return None
    body = exc.body if isinstance(exc.body, dict) else {}
    fired = [
        name
        for entry in body.get("content_filters") or []
        for name, result in ((entry or {}).get("content_filter_results") or {}).items()
        if isinstance(result, dict) and result.get("filtered")
    ]
    return fired or ["unknown"]


def start_conversation(openai: OpenAI, today: date) -> str:
    """Create a Foundry conversation that starts with today's date for the agent."""
    items = [{"type": "message", "role": "developer", "content": f"Today's date is {today:%A %d %B %Y}."}]
    conversation = call_with_retry(lambda: openai.conversations.create(items=items), "conversations.create")
    return conversation.id


def _agent_version(response: object) -> str:
    """The agent version Foundry ran, from the response's agent_reference (a dict extra field)."""
    agent_ref = getattr(response, "agent_reference", None)
    return str(agent_ref.get("version", "?")) if isinstance(agent_ref, dict) else "?"


def _ask_agent(openai: OpenAI, settings: Settings, conversation_id: str, input: object) -> object:
    """One model call on the conversation: customer text, or tool results as a list of items.

    Transient errors are retried (retry.py). A retry sends the same input again; for
    tool results that means the same JSON, so a tool never runs twice.
    """
    return call_with_retry(
        lambda: openai.responses.create(
            conversation=conversation_id,
            input=input,
            # Ask Foundry to say which files file search returned, so the reply check
            # can tell a real citation from a made-up one.
            include=["file_search_call.results"],
            extra_body={"agent_reference": {"name": settings.agent_name, "type": "agent_reference"}},
        ),
        "responses.create",
    )


def _record_outputs(openai: OpenAI, conversation_id: str, outputs: list[dict]) -> None:
    """Add tool results to the conversation without a model call.

    Foundry rejects every later message on a conversation that holds a function_call
    with no function_call_output ("No tool output found for function call"), so a
    call we stop answering must still be closed. Best effort: if this fails too, the
    original problem is the one worth reporting.
    """
    try:
        call_with_retry(
            lambda: openai.conversations.items.create(conversation_id, items=outputs), "conversations.items.create"
        )
    except APIError as exc:
        log_event("tool_outputs_not_recorded", level=logging.ERROR, error=type(exc).__name__)


def _token_counts(responses: list[object]) -> tuple[int, int, int]:
    """Input, output and reasoning tokens summed over a turn's model calls.

    getattr: a response without usage or token details must not cost the customer their answer.
    """
    usages = [r.usage for r in responses if getattr(r, "usage", None)]
    return (
        sum(u.input_tokens for u in usages),
        sum(u.output_tokens for u in usages),
        sum(getattr(getattr(u, "output_tokens_details", None), "reasoning_tokens", 0) or 0 for u in usages),
    )


def _filtered_turn(
    filters: list[str],
    session: Session,
    started: float,
    reply: str = CONTENT_FILTERED_REPLY,
    responses: list[object] | None = None,
    tool_calls: list[ToolCall] | None = None,
) -> Turn:
    """The turn for a request Foundry's filters refused: a fixed reply, logged as a guardrail outcome.

    With no earlier responses, the filter refused the customer's own message (round 1;
    CONTENT_FILTERED_REPLY asks them to rephrase). Otherwise it refused our tool
    results going back: the customer's message was fine, so they get the general
    fallback, and the earlier rounds' searches and tokens are kept for the debug view and log.
    """
    earlier = responses or []
    latency_ms = round((time.perf_counter() - started) * 1000)
    input_tokens, output_tokens, reasoning_tokens = _token_counts(earlier)
    log_event(
        "message_filtered",
        level=logging.WARNING,
        filters=filters,
        round=len(earlier) + 1,
        latency_ms=latency_ms,
        tool_calls=[call.name for call in tool_calls or []],
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )
    return Turn(
        reply=reply,
        file_search_queries=[q for r in earlier for q in replies.file_search_queries(r)],
        cited_files=[],
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        reasoning_tokens=reasoning_tokens,
        latency_ms=latency_ms,
        agent_version=_agent_version(earlier[-1]) if earlier else "?",
        status="content_filtered",
        source_shown=False,
        tool_calls=tool_calls or [],
        session=session,
        retrieved_files=list(dict.fromkeys(name for r in earlier for name in replies.retrieved_files(r))),
        blocked_rules=[],
        blocked_text=None,
        filtered_by=filters,
    )


def run_turn(openai: OpenAI, settings: Settings, conversation_id: str, user_text: str, session: Session) -> Turn:
    """Send one customer message, run any tools the model asks for, and build the reply."""
    started = time.perf_counter()
    # Counted in code for cancel_order's confirmation step: a cancellation needs the
    # customer's next message, not just a second tool call in the same turn.
    session.customer_turns += 1
    try:
        response = _ask_agent(openai, settings, conversation_id, user_text)
    except APIError as exc:
        # The platform guardrail refused the customer's message before the model saw
        # it. Answer politely; any other error goes up to chat()'s failure handling.
        filters = content_filters_fired(exc)
        if filters is None:
            raise
        return _filtered_turn(filters, session, started)
    responses = [response]
    tool_calls: list[ToolCall] = []

    # Our own tool loop: run each requested tool in code and send the results back,
    # until the model answers in text or the round limit is hit.
    for _ in range(MAX_TOOL_ROUNDS):
        calls = replies.function_calls(response)
        if not calls:
            break
        outputs = []
        for call in calls:
            output = tools.dispatch(call.name, call.arguments, session)
            tool_calls.append(ToolCall(call.name, call.arguments, output))
            outputs.append({"type": "function_call_output", "call_id": call.call_id, "output": output})
        try:
            response = _ask_agent(openai, settings, conversation_id, outputs)
        except APIError as exc:
            _record_outputs(openai, conversation_id, outputs)  # keep the conversation usable
            filters = content_filters_fired(exc)
            if filters is None:
                raise
            # A filter on a tool-result round: not the customer's wording, so no "rephrase" reply.
            return _filtered_turn(filters, session, started, FAILED_TURN_REPLY, responses, tool_calls)
        responses.append(response)
    latency_ms = round((time.perf_counter() - started) * 1000)

    # Still asking for tools after the last round: answer those calls with an error
    # (no model call, so no new tool calls) and show the fallback.
    pending = replies.function_calls(response)
    tool_limit_hit = bool(pending)
    if tool_limit_hit:
        limit_result = tools.to_json(TOOL_ROUND_LIMIT)
        _record_outputs(
            openai,
            conversation_id,
            [{"type": "function_call_output", "call_id": call.call_id, "output": limit_result} for call in pending],
        )

    cited = replies.cited_files(response)
    text = replies.reply_text(response)
    status = getattr(response, "status", None) or "completed"
    # A failed file search in any round: the answer could not be checked against the
    # policy documents (the model may have answered from general knowledge), so it is not shown.
    failed_searches = sum(replies.failed_file_searches(r) for r in responses)
    if failed_searches:
        log_event("file_search_failed", level=logging.WARNING, failed_searches=failed_searches)
    # A cut-off, empty or tool-looping answer gets a fixed fallback with no Source line.
    answered = status == "completed" and bool(text) and not tool_limit_hit and not failed_searches
    if answered:
        reply = replies.with_source(text, cited)
    else:
        reply = SEARCH_FAILED_REPLY if failed_searches else NO_ANSWER_REPLY
    # with_source strips any model-written source line, so a last line starting
    # "Source: " can only be the one our code added.
    source_shown = reply.rsplit("\n", 1)[-1].startswith("Source: ")

    # The last guardrail: check the model's reply before the customer sees it. Only
    # the files on the Source line count as citations ("not covered" replies have none).
    retrieved = list(dict.fromkeys(name for r in responses for name in replies.retrieved_files(r)))
    blocked_rules = (
        reply_check.check_reply(reply, cited if source_shown else [], retrieved, session.verified_email)
        if answered
        else []
    )
    blocked_text = None
    if blocked_rules:
        blocked_text, reply, source_shown = reply, reply_check.SAFE_REPLY, False
        # Rule names only: the blocked text may hold exactly what must not leak.
        log_event("reply_blocked", level=logging.WARNING, rules=blocked_rules)

    input_tokens, output_tokens, reasoning_tokens = _token_counts(responses)
    turn = Turn(
        reply=reply,
        file_search_queries=[q for r in responses for q in replies.file_search_queries(r)],
        cited_files=cited,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        reasoning_tokens=reasoning_tokens,
        latency_ms=latency_ms,
        agent_version=_agent_version(response),
        status=status,
        source_shown=source_shown,
        tool_calls=tool_calls,
        session=session,
        retrieved_files=retrieved,
        blocked_rules=blocked_rules,
        blocked_text=blocked_text,
        failed_searches=failed_searches,
    )
    log_event(
        "turn_completed",
        level=logging.INFO if answered else logging.WARNING,
        response_id=response.id,
        status=turn.status,
        fallback=not answered,
        model_calls=len(responses),
        tool_calls=[call.name for call in tool_calls],
        tool_limit_hit=tool_limit_hit,
        agent_version=turn.agent_version,
        latency_ms=turn.latency_ms,
        file_search_calls=len(turn.file_search_queries),
        file_search_failed=failed_searches,
        retrieved_files=turn.retrieved_files,
        cited_files=turn.cited_files,
        source_shown=turn.source_shown,
        reply_blocked=turn.blocked_rules,
        input_tokens=turn.input_tokens,
        output_tokens=turn.output_tokens,
        reasoning_tokens=turn.reasoning_tokens,
    )
    return turn


def print_activity(turn: Turn) -> None:
    """The --debug activity view, printed before the reply."""
    if turn.filtered_by and turn.tool_calls:
        # Filtered on a later round: the tools ran, their results were refused.
        print(f"  [activity] tool results blocked by Foundry content filter ({', '.join(turn.filtered_by)})")
    elif turn.filtered_by:
        print(f"  [activity] blocked by Foundry content filter ({', '.join(turn.filtered_by)}); the model never saw it")
    for queries in turn.file_search_queries:
        print(f"  [activity] file_search: {' | '.join(queries)}")
    if turn.file_search_queries:
        print(f"  [activity]   -> returned: {', '.join(turn.retrieved_files) or 'nothing'}")
    else:
        print("  [activity] no file search")
    if turn.failed_searches:
        print(f"  [activity] file search failed ({turn.failed_searches}); reply replaced with the fallback")
    # The raw arguments and result, exactly as exchanged with the model. This is the
    # author's own console; the log file masks emails.
    for call in turn.tool_calls:
        print(f"  [activity] tool {call.name} {call.arguments}")
        print(f"  [activity]   -> {call.output}")
    s = turn.session
    print(
        f"  [activity] session: verified email {s.verified_email or 'none'} · "
        f"order lookups {s.order_lookups} · failed lookups {s.failed_lookups}/{MAX_FAILED_LOOKUPS} · "
        f"escalated {s.escalation_reason or 'no'} · "
        f"cancellation awaiting confirmation {s.pending_cancellation or 'none'}"
    )
    print(f"  [activity] cited files: {', '.join(turn.cited_files) or 'none'}")
    if turn.blocked_rules:
        # The author's own console: show what was stopped and why. The log keeps rule names only.
        print(f"  [activity] reply blocked ({', '.join(turn.blocked_rules)}); the model wrote:")
        for line in (turn.blocked_text or "").splitlines():
            print(f"  [activity]   | {line}")
    print(
        f"  [activity] agent v{turn.agent_version} · {turn.latency_ms / 1000:.1f} s · "
        f"tokens in {turn.input_tokens}, out {turn.output_tokens} (reasoning {turn.reasoning_tokens})"
    )


def read_message() -> str:
    """One customer message: a single line, or several lines between two \"\"\" lines.

    At the end of input, input() raises EOFError and chat() ends; so an unclosed paste
    block is dropped, never half-sent.
    """
    line = input("\nYou: ")
    if line.strip() != PASTE_MARKER:
        return line.strip()
    lines = []
    while (line := input("")).strip() != PASTE_MARKER:  # EOFError here ends the chat
        lines.append(line)
    return "\n".join(lines).strip()


def screen_message(text: str, settings: Settings, limiter: TokenBucket) -> Rejection | None:
    """The guardrails before any model call: input check, then rate limit.

    A message the input check rejects never reaches the model, so it does not
    spend a rate-limit token.
    """
    rejection = check_message(text, settings.max_message_chars)
    if rejection is None and not limiter.allow():
        rejection = Rejection("rate_limited", SLOW_DOWN_REPLY)
    return rejection


def chat(openai: OpenAI, settings: Settings, debug: bool) -> None:
    conversation_id = start_conversation(openai, date.today())
    session = Session()  # trust state for this conversation only, never shown to the model
    limiter = TokenBucket(settings.rate_limit_per_minute, settings.rate_limit_burst)  # this conversation's allowance
    set_conversation_id(conversation_id)
    log_event("conversation_started", agent=settings.agent_name)
    print("NovaMart support. Type your question, or 'quit' to leave.")
    print(f'To send several lines at once, put {PASTE_MARKER} on its own line before and after them.')
    if debug:
        print(f"  [activity] conversation {conversation_id}")

    while True:
        try:
            user_text = read_message()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if user_text.lower() in EXIT_WORDS:
            break
        rejection = screen_message(user_text, settings, limiter)
        if rejection is not None:
            # The reason only: the message itself may hold anything.
            log_event("message_rejected", level=logging.WARNING, reason=rejection.reason)
            if debug:
                print(f"  [activity] not sent to the model: {rejection.reason} · no model call")
            print(f"\nNovaMart: {rejection.reply}")
            continue
        try:
            turn = run_turn(openai, settings, conversation_id, user_text, session)
        except KeyboardInterrupt:  # not an Exception: Ctrl+C still ends the chat
            print()
            break
        except Exception as exc:
            # Whatever went wrong (a Foundry error after retries, or a bug in our own
            # code), this turn ends in the fallback and the chat carries on. Log the
            # error type and HTTP status only: an error's text may echo customer text.
            log_event(
                "turn_failed",
                level=logging.ERROR,
                error=type(exc).__name__,
                status_code=getattr(exc, "status_code", None),
            )
            if debug:
                print(f"  [activity] turn failed: {type(exc).__name__} · fallback reply shown")
            print(f"\nNovaMart: {FAILED_TURN_REPLY}")
            continue
        if debug:
            print_activity(turn)
        print(f"\nNovaMart: {turn.reply}")

    log_event("conversation_ended")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chat with the NovaMart support agent.")
    parser.add_argument("--debug", action="store_true", help="show file searches and results, tool calls, session state, citations, blocked replies or messages, tokens and latency")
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
            # No hidden client retries: they happen in retry.py, where they are logged.
            project.get_openai_client(**CLIENT_OPTIONS) as openai,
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
