"""Behaviour checks for truename."""


def agent_is_offered(ctx):
    """The namesmith agent is offered to Claude"""
    seen = ctx.session([], ctx.folder())
    if "truename:namesmith" not in (seen["init"] or {}).get("agents", []):
        return f"agents offered: {(seen['init'] or {}).get('agents')}"


CHECKS = [agent_is_offered]
