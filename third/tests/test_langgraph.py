"""Runs only where langgraph is installed."""
from dataclasses import replace

import pytest

pytest.importorskip("langgraph")

from langgraph.graph import END, START, MessagesState, StateGraph  # noqa: E402

from faultline import Store, diagnose, record  # noqa: E402
from faultline.langchain import chat_model, tool_node  # noqa: E402

from .toy import TOOL, Walker, harness  # noqa: E402


def agent(ctx, task):
    model = chat_model(ctx).bind_tools([TOOL])
    graph = StateGraph(MessagesState)
    graph.add_node("think", lambda state: {"messages": [model.invoke(state["messages"])]})
    graph.add_node("act", tool_node(ctx))
    graph.add_edge(START, "think")
    graph.add_edge("think", "act")
    graph.add_conditional_edges("act", lambda s: END if len(s["messages"]) > 2 * task["length"] else "think")
    graph.compile().invoke({"messages": [("user", "walk")]}, {"recursion_limit": 100})
    return "arrived"


def test_a_langgraph_agent_can_be_recorded_replayed_and_diagnosed(tmp_path):
    graph_harness = replace(harness, agent=agent)
    run = record(graph_harness, {"length": 6}, Walker(at={3: 1.0}))
    assert not run.passed and len(run.steps) == 6
    store = Store(tmp_path / "g.db")
    store.add(run)
    d = diagnose(graph_harness, store.get(run.id), Walker())
    assert (d.verdict, d.step) == ("confirmed", 3)
