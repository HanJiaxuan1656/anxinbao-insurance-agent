"""闲聊子图独立完成本轮回复。"""

from contextlib import AsyncExitStack

from langgraph.graph import END, StateGraph

from app.agents.chitchat import init_chitchat_agent


def register_chitchat_workflow(
    builder: StateGraph, *, resources: AsyncExitStack | None = None
) -> None:
    builder.add_node("chitchat", init_chitchat_agent(resources=resources))
    builder.add_edge("chitchat", END)
