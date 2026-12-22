import logging
from collections.abc import Callable
from datetime import datetime, timezone

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from stock_research.agents.finalize_agent.finalize_agent import finalize_agent
from stock_research.agents.financial_agent.financial_agent import financial_agent
from stock_research.agents.financial_health_agent.financial_health_agent import (
    financial_health_agent,
)
from stock_research.agents.growth_potential_agent.growth_potential_agent import (
    growth_potential_agent,
)
from stock_research.agents.managment_governance_agent.management_governance_agent import (
    management_governance_agent,
)
from stock_research.agents.valuation_agent.valuation_agent import valuation_agent
from stock_research.agents.news_agent.news_agent import news_agent
from stock_research.progress import ON_PROGRESS, agent_scope
from stock_research.report.build_report import report_node
from stock_research.state import StockResearchState

logger = logging.getLogger(__name__)

# Key in config["configurable"] for a function that gets the result of every agent:
# (agent, result, started_at, finished_at)
ON_AGENT_RESULT = "on_agent_result"

# Register new independent agents here.
# Each agent must accept StockResearchState and return a partial state update.
AGENT_NODES = {
    "financial": financial_agent,
    "financial_health": financial_health_agent,
    "valuation": valuation_agent,
    "management_governance": management_governance_agent,
    "news": news_agent,
}


def _observed(name: str, agent: Callable[[StockResearchState], dict]) -> Callable:
    """Run an agent, turn a crash into an error result, and report the result."""

    def node(state: StockResearchState, config: RunnableConfig) -> dict:
        started_at = datetime.now(timezone.utc)
        sink = (config.get("configurable") or {}).get(ON_PROGRESS)
        if sink:
            sink(name, "start", "Started")
        try:
            with agent_scope(sink, name):
                update = agent(state)
        except Exception as exc:
            logger.exception("Agent %s failed", name)
            error = f"{type(exc).__name__}: {exc}"
            failed = {"status": "error", "stock_symbol": state["stock_symbol"], "error": error}
            update = (
                {
                    "research_status": "error",
                    "final_report": failed,
                    "errors": [*(state.get("errors") or []), error],
                }
                if name == "finalize"
                else {"agent_results": {name: failed}}
            )
        on_result = (config.get("configurable") or {}).get(ON_AGENT_RESULT)
        if on_result:
            result = (
                update.get("final_report")
                if name == "finalize"
                else (update.get("agent_results") or {}).get(name)
            )
            on_result(name, result or {}, started_at, datetime.now(timezone.utc))
        if sink:
            result = (update.get("final_report") if name == "finalize"
                      else (update.get("agent_results") or {}).get(name)) or {}
            status = result.get("status") or "completed"
            sink(name, "error" if status == "error" else "done",
                 f"Failed: {result.get('error')}" if status == "error" else f"Finished ({status})")
        return update

    return node


def _observed_report(state: StockResearchState, config: RunnableConfig) -> dict:
    sink = (config.get("configurable") or {}).get(ON_PROGRESS)
    if sink:
        sink("report", "start", "Creating the PDF and HTML report")
    with agent_scope(sink, "report"):
        update = report_node(state)
    if sink:
        sink("report", "done" if update.get("report_files") else "error",
             "Report ready" if update.get("report_files") else "No report: "
             + str((update.get("errors") or ["unknown error"])[-1]))
    return update


def build_research_graph():
    """Build and compile the parallel single-stock research graph."""
    builder = StateGraph(StockResearchState)

    for node_name, node_function in AGENT_NODES.items():
        builder.add_node(node_name, _observed(node_name, node_function))

    builder.add_node("growth_potential", _observed("growth_potential", growth_potential_agent))
    builder.add_node("finalize", _observed("finalize", finalize_agent))
    builder.add_node("report", _observed_report)

    # Fan out: all research agents receive the initial stock state.
    for node_name in AGENT_NODES:
        builder.add_edge(START, node_name)

    # Fan in: LangGraph waits until every listed agent has completed. The growth agent
    # then uses their results and searches the web only for what they do not contain.
    builder.add_edge(list(AGENT_NODES.keys()), "growth_potential")
    builder.add_edge("growth_potential", "finalize")
    builder.add_edge("finalize", "report")
    builder.add_edge("report", END)

    return builder.compile()
