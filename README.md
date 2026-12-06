# nubu-app: your own Hermes in the Nubu app

A Hermes plugin (kind `platform`). With it, the person who uses the Nubu app on their phone talks there
with their own Hermes agent, as the guide they chose in the app.

It is a small plugin, written for anyone's Hermes. Nothing in it names a person or a computer. The app
itself is at https://thinkabundant.io/nubu/ and needs a Think Abundant account.

## How it reaches the phone

It does not. The phone and the Hermes never see each other, so a Hermes needs no address, no open port
and no Tailscale. Both talk to the relay, the Nubu app's own server:

    app  --->  relay  <---  this plugin (outgoing HTTPS calls only)  --->  the agent

    POST {relay}/pair   {"code", "agent", "plugin"}             -> {"key", "person": {...}}
    GET  {relay}/inbox?wait=25        Bearer key                -> {"turns": [{"id", "kind", "context", "text"}], "person": {...}}
    POST {relay}/reply  {"id", "got"}   or   {"id", "text", "draft", "remember", "heard"}   or   {"id", "done", "ok", "error"}

`person` holds the nine fields of the brief (`link.FIELDS`). A reply without an `id` and with `push` is
something the agent says outside a turn. 401, 403 or 410 on a call with the key means the link is over:
the plugin forgets its key and waits for a new code.

The plugin tells the relay that a turn arrived (`got`) before it hands it to the agent. A relay that
hears no such word hands the turn over again, in case the call that carried it went to a connection
that was dead; the plugin remembers the last turns it took and drops a second copy. On any other error
it waits before it asks again (2 to 60 seconds), it leaves at least a second between two calls that
brought nothing, and a connect code the relay did not answer is offered again a few times.

## Linking

The app gives a connect code that works once. It reaches the plugin as `/nubu CODE` typed in any chat
with this Hermes, or as `hermes nubu connect CODE` in a terminal (what the agent runs when the person
sends it the app's connect message, `connect/connect-message.md`). The plugin trades the code for a key
at the relay and keeps the key in `nubu-app.json` in the Hermes home, readable by the owner only.
`/nubu` says whether the app is linked, `/nubu off` ends it.

A Hermes that does not have the plugin yet fetches it itself:

    hermes plugins install leadsblender/nubu-app --enable --yes-deps < /dev/null

## What the agent gets

- `brief/nubu-app.md`, filled in for the person, on top of every turn from the app (a channel prompt:
  it is never stored in the conversation). It says what the app is, who the person is and how to speak there.
- `skills/nubu-app/SKILL.md`: what the app is and how to link or repair it, for every other chat.
- Each turn: where the person is in the app (a block marked as information), what is asked for that kind
  of turn, and the person's own words.

## What the relay can and cannot do

The relay is trusted to say who is speaking: the channel has no list of allowed users, the link is the
permission (`trusted_inbound`). So whoever can sign in to the person's app account, or controls the
relay, can talk to this agent as that person, as with any chat service.

To keep that small: the relay sends data, never orders. It names a kind of turn out of a fixed list
(`link.KINDS`); what the agent is asked to do for each kind is written in this plugin. A kind the plugin
does not know never reaches the agent. Every field of the brief is cut to one plain line. The platform
hint tells the agent that this channel is for talking: no commands, no changes, no sending. That last
part is an instruction to the agent, not a lock: a Hermes that must be certain limits the tools of the
`nubu` platform in its own config.

## Checks

    python3 tests/test_link.py                                    the parts without Hermes
    ~/.hermes/hermes-agent/venv/bin/python tests/test_adapter.py  the whole loop, relay and agent faked
    hermes plugins validate .        hermes plugins doctor . --ci

State on 6 December 2026: both test files end with OK; Hermes's validator and doctor pass (security scan
"safe"); `hermes plugins install <git> --enable --yes-deps < /dev/null` into an empty stand in Hermes
home installed and enabled it without a question, and `hermes nubu status` and `hermes nubu connect`
worked there. The plugin ran unchanged against the relay's real server on a throwaway database, with
only the agent faked: linking with a code, a turn and its answer, the brief following the app, words
outside a turn, and the end of the link.

`/nubu off` ends the link on this side only: the app still shows the Hermes as linked, and as not
listening. To end it on both sides, use Disconnect in the app (More).

Not tested yet: the plugin inside a running gateway (whether Hermes starts it without a restart, as its
own code says), a real agent's answer, an agent that installs it from a chat message, and voice (turns
are text for now: the app sends the words).
