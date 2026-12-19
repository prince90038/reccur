"""Minimal two-node LangGraph example to illustrate state, nodes, and edges.

Run:
    uv run python scripts/toy_langgraph.py
"""

from typing import TypedDict

from langgraph.graph import END, START, StateGraph


class ToyState(TypedDict):
    text: str
    steps: list[str]


def normalize_node(state: ToyState) -> dict[str, object]:
    return {
        "text": state["text"].strip().lower(),
        "steps": [*state["steps"], "normalize"],
    }


def greet_node(state: ToyState) -> dict[str, object]:
    return {
        "text": f"hello, {state['text']}!",
        "steps": [*state["steps"], "greet"],
    }


def build_toy_graph():
    builder = StateGraph(ToyState)
    builder.add_node("normalize", normalize_node)
    builder.add_node("greet", greet_node)
    builder.add_edge(START, "normalize")
    builder.add_edge("normalize", "greet")
    builder.add_edge("greet", END)
    return builder.compile()


if __name__ == "__main__":
    graph = build_toy_graph()
    result = graph.invoke({"text": "  Reccur  ", "steps": []})
    print(result)
    print("\nMermaid diagram:\n")
    print(graph.get_graph().draw_mermaid())
