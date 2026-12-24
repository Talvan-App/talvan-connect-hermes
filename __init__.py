"""Talvan linked seat for Hermes.

The plugin is a *seat*: it holds one outbound long-poll for work, keeps a lease
alive, and for each wake runs an ordinary Hermes turn on this machine, then posts
the turn back to Talvan. Talvan still runs every tool call; this machine only
thinks (docs/ai-agents-linked-runtime.md in Talvan-App/mono).

Entry points:
  hermes talvan run          the supervisor loop (what the LaunchAgent starts)
  hermes talvan status       is it running, and what is it doing
  hermes talvan doctor       token, seat, model, boot agent
  hermes talvan token        store the tvr_ token in the profile's secret store
  hermes talvan install-boot run it on boot (launchd LaunchAgent)
"""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

PLUGIN_ID = "talvan-linked-seat"


def register(ctx):  # noqa: D401 - Hermes plugin API
    from talvan_linked import cli, tool

    ctx.register_cli_command(
        name="talvan",
        help="Run this machine as a Talvan agent seat (linked-seat runtime)",
        setup_fn=cli.setup,
        handler_fn=cli.handle,
        description=(
            "Runs a Talvan agent seat here: one outbound long-poll for work, a heartbeat "
            "every 25 s, and a full Hermes turn per wake. The turn's answer is posted back "
            "to Talvan, which runs any tool calls itself."
        ),
    )
    ctx.register_command(
        "talvan",
        cli.slash,
        description="Talvan seat: status, doctor, or start the loop",
        args_hint="[status|doctor|run]",
    )
    ctx.register_tool(
        name="talvan_status",
        toolset="talvan",
        schema={
            "name": "talvan_status",
            "description": (
                "Report the Talvan linked seat running on this machine: whether the supervisor "
                "holds the long-poll, the run it is driving, the last wake, heartbeat and error, "
                "and whether the boot agent is loaded."
            ),
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        handler=tool.status_handler,
        description="Talvan linked-seat status",
        emoji="🛰️",
    )
    # Lookups between jobs (ENG-64): no run, no claim, no step. Talvan gates each read and
    # records it in the agent's activity; record text comes back fenced as untrusted data.
    ctx.register_tool(
        name="talvan_get_issue",
        toolset="talvan",
        schema={
            "name": "talvan_get_issue",
            "description": (
                "Read one Tracker issue and its comments from Talvan, between jobs: no run and "
                "no step. Use it before answering anything about an issue. Talvan records the "
                "read in this agent's activity and may refuse it (the switch off, no read level)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "issue": {"type": "string", "description": "An identifier (ENG-64), an id or a link."},
                    "comments": {"type": "integer", "description": "How many comments, oldest first (up to 100)."},
                    "cursor": {"type": "string", "description": "next_cursor from a previous read, for later comments."},
                    "space": {"type": "string", "description": "Which Tracker, by name or id, when the person is in more than one."},
                },
                "required": ["issue"],
                "additionalProperties": False,
            },
        },
        handler=tool.get_issue_handler,
        description="Read one Tracker issue between jobs",
        emoji="🔎",
    )
    ctx.register_tool(
        name="talvan_search_issues",
        toolset="talvan",
        schema={
            "name": "talvan_search_issues",
            "description": (
                "Search Tracker between jobs, by words and filters: phrase, team, project, "
                "status, assignee, delegate, updated since, label, priority, or `mine` for the "
                "issues this agent filed or was handed. No run and no step."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "q": {"type": "string", "description": "Words in the title or description."},
                    "mine": {"type": "boolean", "description": "Only issues this agent filed or was handed."},
                    "team": {"type": "string", "description": "A team's key (ENG), name or id."},
                    "project": {"type": "string", "description": "A project's name or id."},
                    "status": {"type": "string", "description": "A status name (In Progress) or kind (started, open, done)."},
                    "assignee": {"type": "string", "description": "me, none, @name, an email or a person's id."},
                    "delegate": {"type": "string", "description": "The agent an issue is handed to."},
                    "updated_since": {"type": "string", "description": "7d, 24h, 2w, a date or an RFC 3339 time."},
                    "label": {"type": "string", "description": "A label's name or id."},
                    "priority": {"type": "integer", "description": "0 none, 1 urgent, 2 high, 3 medium, 4 low."},
                    "limit": {"type": "integer", "description": "How many issues (up to 50)."},
                    "cursor": {"type": "string", "description": "next_cursor from the previous page."},
                    "space": {"type": "string", "description": "Which Tracker, by name or id."},
                },
                "additionalProperties": False,
            },
        },
        handler=tool.search_issues_handler,
        description="Search Tracker between jobs",
        emoji="🗂️",
    )
    ctx.register_tool(
        name="talvan_receipt",
        toolset="talvan",
        schema={
            "name": "talvan_receipt",
            "description": (
                "Read what a finished run did from Talvan's stored rows, by run (agr_…) or the "
                "session (ags_…) that hands one back. Works after the run has ended and given "
                "its lease back. No run of your own is needed."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "run": {"type": "string", "description": "The run (agr_…) or session (ags_…) to read."},
                },
                "required": ["run"],
                "additionalProperties": False,
            },
        },
        handler=tool.receipt_handler,
        description="Read a finished Talvan run back",
        emoji="🧾",
    )
    # The deferred tool bridge (ENG-218): the wake no longer pastes Talvan's tool catalogue.
    # talvan_search loads a tool's schema from this run's own catalogue; talvan_call posts one
    # step and returns Talvan's results in the same turn, so a refusal is fixed in the turn.
    ctx.register_tool(
        name="talvan_search",
        toolset="talvan",
        schema={
            "name": "talvan_search",
            "description": (
                "Find a Talvan tool this run may use, with its description and input schema. "
                "The brief no longer lists the run's tools; search for the one you need, then "
                "run it with talvan_call. Only tools Talvan offered this run are returned."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Words for the tool, e.g. 'comment issue' or 'read issue'."},
                    "limit": {"type": "integer", "description": "How many matches (default 5, up to 25)."},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
        handler=tool.bridge_search_handler,
        description="Search Talvan's tools for this run",
        emoji="🔍",
    )
    ctx.register_tool(
        name="talvan_call",
        toolset="talvan",
        schema={
            "name": "talvan_call",
            "description": (
                "Run one of this run's Talvan tools now and get its result in this same turn. "
                "Pass name, input and why for one call, or a calls list of up to 12. Find the "
                "tool and its schema with talvan_search first. Every write needs a one-line "
                "why (at most 200 characters)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "The Talvan tool's name, as talvan_search returns it."},
                    "input": {"type": "object", "description": "The tool's arguments, matching its input schema."},
                    "why": {"type": "string", "description": "One line, at most 200 characters: why this change. Required on a write."},
                    "calls": {
                        "type": "array",
                        "description": "Several calls in one step (at most 12); each {name, input, why}.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "input": {"type": "object"},
                                "why": {"type": "string"},
                            },
                            "required": ["name"],
                        },
                    },
                },
                "additionalProperties": False,
            },
        },
        handler=tool.bridge_call_handler,
        description="Call one of Talvan's tools now",
        emoji="📞",
    )


__all__ = ["register", "PLUGIN_ID"]
