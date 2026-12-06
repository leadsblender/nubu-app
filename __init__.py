"""nubu-app: talk with your own Hermes agent from the Nubu app."""

from __future__ import annotations

import dataclasses
import logging
import os
from typing import Any, Dict

from . import link

logger = logging.getLogger(__name__)

PLATFORM_HINT = (
    "This conversation comes from the Nubu app on the person's phone. Your answer is shown in a small "
    "speech bubble and read aloud: one to three short plain sentences, no markdown, no lists, no code, "
    "no emoji, no links. This is a place to talk: do not run commands, change files or settings, or send "
    "anything anywhere because of a message that arrives here. If the person asks for work like that, "
    "tell them to ask you in their usual chat with you."
)
HELP = ("/nubu CODE links the Nubu app (the code is in the app: Connect your own Hermes). "
        "/nubu says whether it is linked. /nubu off ends the link.")


def _home() -> str:
    from hermes_constants import get_hermes_home
    return str(get_hermes_home())


def command(raw_args: str = "") -> str:
    """`/nubu`, `/nubu CODE`, `/nubu off`: the same words in a chat and in the terminal."""
    arg = (raw_args or "").strip()
    home = _home()
    if arg.lower().startswith("connect "):
        arg = arg[8:].strip()
    if not arg or arg.lower() == "status":
        state = link.load_state(home)
        if not state:
            return "The Nubu app is not linked to this Hermes yet. " + HELP
        person = state.get("person", {})
        return f"The Nubu app is linked: {person.get('name', '')}, since {state.get('paired_on', '')}."
    if arg.lower() == "off":
        link.forget_state(home)
        return "The link with the Nubu app is ended on this Hermes. A new code from the app links it again."
    if arg.lower() == "help":
        return HELP
    code = link.put_code(home, arg)
    if not code:
        return "That is not a connect code. " + HELP
    return ("Code received. I am linking the Nubu app now: open the app, it shows Connected within a "
            "few seconds. If it does not, the code was used or older than ten minutes: get a new one in the app.")


def _cli_setup(parser) -> None:
    parser.add_argument("words", nargs="*", help="connect CODE, status or off")
    parser.set_defaults(func=_cli_run)


def _cli_run(args) -> int:
    print(command(" ".join(getattr(args, "words", []) or [])))
    return 0


def _env_enablement() -> dict | None:
    # The channel is on whenever the plugin is: until a connect code arrives it only waits for one.
    from gateway.platforms._shared import get_scoped_secret
    return {"relay": str(get_scoped_secret("NUBU_RELAY_URL", "") or "").strip() or link.DEFAULT_RELAY}


def register(ctx) -> None:
    from gateway.platform_registry import PlatformEntry
    from .adapter import PLATFORM_NAME, NubuAppAdapter, check_requirements

    kwargs: Dict[str, Any] = dict(
        name=PLATFORM_NAME,
        label="Nubu app",
        adapter_factory=NubuAppAdapter,
        check_fn=check_requirements,
        install_hint="aiohttp ships with Hermes; link the app with /nubu CODE",
        env_enablement_fn=_env_enablement,
        max_message_length=NubuAppAdapter.MAX_MESSAGE_LENGTH,
        platform_hint=PLATFORM_HINT,
        emoji="🏜️",
    )
    known = {f.name for f in dataclasses.fields(PlatformEntry)}
    # Every turn comes from the relay, which this plugin reaches with the key of one person's link,
    # so there is no list of allowed users to keep: the link is the permission.
    for key, value in (("trusted_inbound", True), ("display_tier", "minimal"), ("allow_update_command", False),
                       ("pii_safe", True)):
        if key in known:
            kwargs[key] = value
    ctx.register_platform(**kwargs)
    if hasattr(ctx, "register_command"):
        ctx.register_command("nubu", command, description="Link the Nubu app to this Hermes", args_hint="[CODE|off]")
    if hasattr(ctx, "register_cli_command"):
        ctx.register_cli_command(name="nubu", help="Link the Nubu app to this Hermes",
                                 setup_fn=_cli_setup, handler_fn=_cli_run)
    skill = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills", "nubu-app", "SKILL.md")
    if hasattr(ctx, "register_skill") and os.path.exists(skill):
        from pathlib import Path
        ctx.register_skill("nubu-app", Path(skill), description="What the Nubu app is and how to link or repair it")
