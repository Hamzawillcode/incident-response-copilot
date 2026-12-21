"""The copilot in the cloud: the web service (Cloud Run) and the fix service (next to the shop).

    service.app           receives alerts, runs the agent team, shows incidents, takes the human decision
    service.fixes         runs next to the shop and applies an approved fix
    service.remote_fixes  lets the web service send an approved fix to service.fixes

Nothing here changes what the agents see or do: prompts, tools and approval rules live in ``copilot``.
See DEPLOYMENT.md.
"""
