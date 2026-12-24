"""The trip workflow: one LangGraph StateGraph, persisted by a Postgres checkpointer.

    collect_details → check_details ⇄ ask_details                      (follow-up questions)
                          ↓ (first incomplete step)
    choose_mode → search_transport → pick_transport (outbound, then return)
    search_hotels → pick_hotel → calculate_budget ⇄ optimise_budget    (cheaper combination?)
    fetch_weather → retrieve_knowledge → write_itinerary → validate_plan ⇄ correct_plan
    review → save_booking → END

Nodes that need the traveller pause with `interrupt()`; the API resumes them. Edges that depend
on a node's decision are `Command(goto=...)` returns (declared in each node's return type).
"""

from contextlib import asynccontextmanager

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.graph import nodes
from app.graph.state import Deps, TripState


def build_graph(checkpointer: BaseCheckpointSaver | None = None) -> CompiledStateGraph:
    g = StateGraph(TripState, context_schema=Deps)
    for node in (nodes.collect_details, nodes.check_details, nodes.ask_details, nodes.choose_mode,
                 nodes.search_transport, nodes.pick_transport, nodes.search_hotels, nodes.pick_hotel,
                 nodes.calculate_budget, nodes.optimise_budget, nodes.fetch_weather, nodes.retrieve_knowledge,
                 nodes.write_itinerary, nodes.validate_plan, nodes.correct_plan, nodes.review,
                 nodes.save_booking):
        g.add_node(node.__name__, node)
    g.add_edge(START, "collect_details")
    g.add_edge("fetch_weather", "retrieve_knowledge")
    g.add_edge("retrieve_knowledge", "write_itinerary")
    g.add_edge("write_itinerary", "validate_plan")
    g.add_conditional_edges("validate_plan", nodes.after_validation)
    return g.compile(checkpointer=checkpointer)


@asynccontextmanager
async def postgres_checkpointer(conn_string: str):
    """LangGraph's Postgres saver on a small connection pool; creates its tables on first use."""
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    async with AsyncConnectionPool(conn_string, max_size=10, open=False,
                                   kwargs={"autocommit": True, "prepare_threshold": 0,
                                           "row_factory": dict_row}) as pool:
        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        yield saver
