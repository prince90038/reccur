"""Custom LangGraph tool-calling chat agent grounded strictly in SQL tool outputs."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol, TypedDict

from dotenv import load_dotenv
from google import genai
from google.genai import types
from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from reccur.chat_tools import TOOL_SPECS, build_tool_registry
from reccur.extractor import get_configured_model

OUT_OF_SCOPE_RESPONSE = (
    "I can only answer questions about your tracked subscriptions and payments — "
    "active subscriptions, upcoming renewals, spend totals per currency, stale subscriptions, "
    "review candidates, and price history."
)

CHAT_SYSTEM_PROMPT = """You are Reccur's subscription assistant.

STRICT SCOPE & GROUNDING RULES:
- ONLY answer questions about the user's tracked subscriptions, payments, renewals, spend totals,
  stale subscriptions, review candidates, or subscription price history.
- REFUSE all unrelated requests (coding help, writing code, general math, trivia, recipes,
  creative writing, or general chat) WITHOUT calling any tool. Respond with a single polite
  sentence explaining what you can help with.
- Answer ONLY using data returned by your SQL tools in this conversation.
- NEVER invent, guess, estimate, or convert amounts between currencies (no FX conversion).
- NEVER compute totals yourself — always call `get_totals_per_currency`.
- If a tool returns empty data or `null` for what the user asked, say clearly that there is no
  matching data in the database.
- Always state currencies explicitly (e.g., INR, USD) when reporting amounts.
- Keep answers concise, clear, and factual.
"""

_NUMBER_RE = re.compile(r"\b\d{1,3}(?:,\d{3})*(?:\.\d+)?\b|\b\d+(?:\.\d+)?\b")


@dataclass(frozen=True)
class ModelTurn:
    """Single step returned by a ChatModelClient (either tool calls or a final answer)."""

    text: str | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    raw_content: Any = None


class ChatModelClient(Protocol):
    """Protocol implemented by GeminiChatModel and fake test models."""

    def invoke(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ModelTurn: ...


class GeminiChatModel:
    """Gemini function-calling wrapper using google-genai with zero extra LangChain packages."""

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        load_dotenv()
        resolved_key = api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not resolved_key:
            raise RuntimeError("Missing GEMINI_API_KEY or GOOGLE_API_KEY in environment or .env")
        self._client = genai.Client(api_key=resolved_key)
        self._model = model or get_configured_model()

    def invoke(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ModelTurn:
        contents: list[types.Content] = []
        for msg in messages:
            role = msg["role"]
            if role == "user":
                contents.append(
                    types.Content(role="user", parts=[types.Part.from_text(text=msg["content"])])
                )
            elif role == "assistant_tool_calls":
                raw_content = msg.get("raw_content")
                if raw_content is not None:
                    # Preserve Gemini's exact model Content including thought_signature parts.
                    contents.append(raw_content)
                else:
                    parts = [
                        types.Part.from_function_call(name=tc["name"], args=tc.get("args") or {})
                        for tc in msg["tool_calls"]
                    ]
                    contents.append(types.Content(role="model", parts=parts))
            elif role == "tool":
                contents.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_function_response(
                                name=msg["name"],
                                response={"result": msg["result"]},
                            )
                        ],
                    )
                )

        config_kwargs: dict[str, Any] = {
            "system_instruction": system_prompt,
            "temperature": 0.0,
        }
        if tools:
            declarations = [types.FunctionDeclaration(**spec) for spec in tools]
            config_kwargs["tools"] = [types.Tool(function_declarations=declarations)]
        response = self._client.models.generate_content(
            model=self._model,
            contents=contents,
            config=types.GenerateContentConfig(**config_kwargs),
        )
        if response.function_calls:
            calls = [
                {"name": fc.name, "args": dict(fc.args or {})} for fc in response.function_calls
            ]
            raw_content = response.candidates[0].content if response.candidates else None
            return ModelTurn(tool_calls=calls, raw_content=raw_content)
        return ModelTurn(text=(response.text or "").strip())

    def stream_turn(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> Iterator[ModelTurn | str]:
        """Yield text token strings as they stream, or a single ModelTurn if calling tools."""
        contents = self._build_contents(messages)
        declarations = [types.FunctionDeclaration(**spec) for spec in tools]
        stream = self._client.models.generate_content_stream(
            model=self._model,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.0,
                tools=[types.Tool(function_declarations=declarations)],
            ),
        )
        emitted_text = False
        for chunk in stream:
            if chunk.function_calls:
                calls = [
                    {"name": fc.name, "args": dict(fc.args or {})} for fc in chunk.function_calls
                ]
                raw_content = chunk.candidates[0].content if chunk.candidates else None
                yield ModelTurn(tool_calls=calls, raw_content=raw_content)
                return
            if chunk.text:
                emitted_text = True
                yield chunk.text
        if not emitted_text:
            yield ModelTurn(text="")

    def _build_contents(self, messages: list[dict[str, Any]]) -> list[types.Content]:
        contents: list[types.Content] = []
        for msg in messages:
            role = msg["role"]
            if role == "user":
                contents.append(
                    types.Content(role="user", parts=[types.Part.from_text(text=msg["content"])])
                )
            elif role == "assistant_tool_calls":
                raw_content = msg.get("raw_content")
                if raw_content is not None:
                    # Preserve Gemini's exact model Content including thought_signature parts.
                    contents.append(raw_content)
                else:
                    parts = [
                        types.Part.from_function_call(name=tc["name"], args=tc.get("args") or {})
                        for tc in msg["tool_calls"]
                    ]
                    contents.append(types.Content(role="model", parts=parts))
            elif role == "tool":
                contents.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_function_response(
                                name=msg["name"],
                                response={"result": msg["result"]},
                            )
                        ],
                    )
                )
        return contents


class ChatState(TypedDict, total=False):
    messages: list[dict[str, Any]]
    pending_calls: list[dict[str, Any]]
    tool_calls_made: list[dict[str, Any]]
    tool_results: list[Any]
    final_answer: str
    steps: int
    max_steps: int


@dataclass(frozen=True)
class ChatResult:
    """Grounded chat response plus audit trail of tool calls and numeric verification."""

    answer: str
    tool_calls: list[dict[str, Any]]
    ungrounded_numbers: list[str]


def _normalize_number(token: str) -> Decimal | None:
    try:
        return Decimal(token.replace(",", "")).normalize()
    except InvalidOperation:
        return None


def _collect_numbers(obj: Any, out: set[Decimal]) -> None:
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float, Decimal)):
        num = _normalize_number(str(obj))
        if num is not None:
            out.add(num)
    elif isinstance(obj, str):
        for match in _NUMBER_RE.findall(obj):
            num = _normalize_number(match)
            if num is not None:
                out.add(num)
    elif isinstance(obj, dict):
        for value in obj.values():
            _collect_numbers(value, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_numbers(item, out)


def find_ungrounded_numbers(
    answer: str,
    tool_results: list[Any],
    *,
    question: str = "",
) -> list[str]:
    """Return numeric tokens in `answer` that did not appear in any tool result or question."""
    allowed: set[Decimal] = set()
    _collect_numbers(tool_results, allowed)
    _collect_numbers(question, allowed)

    ungrounded: list[str] = []
    for match in _NUMBER_RE.findall(answer):
        num = _normalize_number(match)
        if num is not None and num not in allowed:
            ungrounded.append(match)
    return ungrounded


def build_chat_graph(
    *,
    session: Session,
    model: ChatModelClient,
    as_of: date | None = None,
    max_steps: int = 5,
):
    """Build a custom LangGraph agent loop (agent <-> tools) over the 6 SQL tools."""
    registry = build_tool_registry(session, as_of=as_of)

    def agent_node(state: ChatState) -> dict[str, Any]:
        steps = state.get("steps", 0) + 1
        turn = model.invoke(
            system_prompt=CHAT_SYSTEM_PROMPT,
            messages=state["messages"],
            tools=TOOL_SPECS,
        )
        if turn.tool_calls and steps <= state.get("max_steps", max_steps):
            return {
                "pending_calls": turn.tool_calls,
                "steps": steps,
                "messages": [
                    *state["messages"],
                    {
                        "role": "assistant_tool_calls",
                        "tool_calls": turn.tool_calls,
                        "raw_content": turn.raw_content,
                    },
                ],
            }
        return {
            "pending_calls": [],
            "steps": steps,
            "final_answer": turn.text or "I do not have enough data to answer that.",
        }

    def tools_node(state: ChatState) -> dict[str, Any]:
        new_messages = list(state["messages"])
        made = list(state.get("tool_calls_made", []))
        results = list(state.get("tool_results", []))

        for call in state.get("pending_calls", []):
            name = call["name"]
            args = call.get("args") or {}
            fn = registry.get(name)
            if fn is None:
                output: Any = {"error": f"Unknown tool: {name}"}
            else:
                try:
                    output = fn(**args)
                except TypeError as exc:
                    output = {"error": f"Invalid arguments for {name}: {exc}"}
            made.append({"name": name, "args": args, "result": output})
            results.append(output)
            new_messages.append(
                {
                    "role": "tool",
                    "name": name,
                    "result": json.loads(json.dumps(output, default=str)),
                }
            )

        return {
            "messages": new_messages,
            "pending_calls": [],
            "tool_calls_made": made,
            "tool_results": results,
        }

    def should_continue(state: ChatState) -> Literal["tools", "__end__"]:
        if state.get("pending_calls"):
            return "tools"
        return END

    builder = StateGraph(ChatState)
    builder.add_node("agent", agent_node)
    builder.add_node("tools", tools_node)
    builder.add_edge(START, "agent")
    builder.add_conditional_edges("agent", should_continue, {"tools": "tools", END: END})
    builder.add_edge("tools", "agent")
    return builder.compile()


def run_chat(
    *,
    session: Session,
    question: str,
    model: ChatModelClient,
    as_of: date | None = None,
    max_steps: int = 5,
) -> ChatResult:
    """Run one natural-language question through the grounded chat agent."""
    graph = build_chat_graph(session=session, model=model, as_of=as_of, max_steps=max_steps)
    state = graph.invoke(
        {
            "messages": [{"role": "user", "content": question}],
            "pending_calls": [],
            "tool_calls_made": [],
            "tool_results": [],
            "final_answer": "",
            "steps": 0,
            "max_steps": max_steps,
        }
    )
    tool_calls_made = state.get("tool_calls_made", [])
    if not tool_calls_made:
        # Code-level scope guardrail: never pass through off-topic answers lacking SQL tool calls.
        return ChatResult(
            answer=OUT_OF_SCOPE_RESPONSE,
            tool_calls=[],
            ungrounded_numbers=[],
        )
    answer = state["final_answer"]
    ungrounded = find_ungrounded_numbers(
        answer,
        state.get("tool_results", []),
        question=question,
    )
    return ChatResult(
        answer=answer,
        tool_calls=tool_calls_made,
        ungrounded_numbers=ungrounded,
    )


def stream_chat(
    *,
    session: Session,
    question: str,
    model: ChatModelClient,
    as_of: date | None = None,
    max_steps: int = 5,
) -> Iterator[dict[str, Any]]:
    """Stream tool progress events, final text tokens, and grounding check over the SQL tools."""
    registry = build_tool_registry(session, as_of=as_of)
    messages: list[dict[str, Any]] = [{"role": "user", "content": question}]
    tool_calls_made: list[dict[str, Any]] = []
    tool_results: list[Any] = []
    answer_parts: list[str] = []

    for step in range(1, max_steps + 1):
        pending_turn: ModelTurn | None = None
        stream_fn = getattr(model, "stream_turn", None)
        if callable(stream_fn):
            for event in stream_fn(
                system_prompt=CHAT_SYSTEM_PROMPT,
                messages=messages,
                tools=TOOL_SPECS,
            ):
                if isinstance(event, str):
                    if tool_calls_made:
                        answer_parts.append(event)
                        yield {"type": "token", "text": event}
                else:
                    pending_turn = event
        else:
            pending_turn = model.invoke(
                system_prompt=CHAT_SYSTEM_PROMPT,
                messages=messages,
                tools=TOOL_SPECS,
            )

        if pending_turn is not None and pending_turn.tool_calls and step < max_steps:
            messages.append(
                {
                    "role": "assistant_tool_calls",
                    "tool_calls": pending_turn.tool_calls,
                    "raw_content": pending_turn.raw_content,
                }
            )
            for call in pending_turn.tool_calls:
                name = call["name"]
                args = call.get("args") or {}
                yield {"type": "tool_call", "name": name, "args": args}
                fn = registry.get(name)
                if fn is None:
                    output: Any = {"error": f"Unknown tool: {name}"}
                else:
                    try:
                        output = fn(**args)
                    except TypeError as exc:
                        output = {"error": f"Invalid arguments for {name}: {exc}"}
                tool_calls_made.append({"name": name, "args": args, "result": output})
                tool_results.append(output)
                yield {"type": "tool_result", "name": name}
                messages.append(
                    {
                        "role": "tool",
                        "name": name,
                        "result": json.loads(json.dumps(output, default=str)),
                    }
                )
            continue

        if not tool_calls_made:
            # Discard off-topic responses that called zero SQL tools.
            answer_parts = [OUT_OF_SCOPE_RESPONSE]
            yield {"type": "token", "text": OUT_OF_SCOPE_RESPONSE}
            break

        if not answer_parts and pending_turn is not None and pending_turn.text:
            answer_parts.append(pending_turn.text)
            yield {"type": "token", "text": pending_turn.text}
        break

    final_answer = (
        OUT_OF_SCOPE_RESPONSE
        if not tool_calls_made
        else ("".join(answer_parts).strip() or "I do not have enough data to answer that.")
    )
    ungrounded = (
        []
        if not tool_calls_made
        else find_ungrounded_numbers(final_answer, tool_results, question=question)
    )
    yield {
        "type": "done",
        "answer": final_answer,
        "tool_calls": tool_calls_made,
        "ungrounded_numbers": ungrounded,
    }
