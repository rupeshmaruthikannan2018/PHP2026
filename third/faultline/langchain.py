"""Use Faultline with LangChain and LangGraph agents.

    from faultline.langchain import chat_model, tool_node

    def agent(ctx, task):
        graph = build_my_graph(chat_model(ctx), tool_node(ctx))
        return graph.invoke({"messages": [("user", task["question"])]})["messages"][-1].content

``chat_model`` stands in for the graph's model and ``tool_node`` for its
ToolNode. Needs ``langchain-core``, which such an agent already has.
"""
from __future__ import annotations

import json
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage, convert_to_openai_messages
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool

from .replay import Context


class _ContextModel(BaseChatModel):
    ctx: Any
    tools: list = []

    @property
    def _llm_type(self) -> str:
        return "faultline"

    def bind_tools(self, tools, **_):
        return self.model_copy(update={"tools": [convert_to_openai_tool(t) for t in tools]})

    def _generate(self, messages, stop=None, run_manager=None, **_):
        reply = self.ctx.llm(convert_to_openai_messages(messages), tools=self.tools or None)
        calls = [{"id": c["id"], "name": c["function"]["name"], "args": json.loads(c["function"]["arguments"] or "{}")}
                 for c in reply.get("tool_calls") or []]
        return ChatResult(generations=[ChatGeneration(message=AIMessage(reply.get("content") or "", tool_calls=calls))])


def chat_model(ctx: Context) -> BaseChatModel:
    return _ContextModel(ctx=ctx)


def tool_node(ctx: Context):
    """Runs the calls of the last message through the harness, in order."""

    def run(state: dict) -> dict:
        return {"messages": [ToolMessage(ctx.tool(c["name"], c["args"]), tool_call_id=c["id"])
                             for c in state["messages"][-1].tool_calls]}

    return run
