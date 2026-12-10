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


__all__ = ["register", "PLUGIN_ID"]
