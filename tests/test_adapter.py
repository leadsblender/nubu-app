"""The whole loop inside Hermes's own Python, with a stand in for the relay and an agent that is faked.

    ~/.hermes/hermes-agent/venv/bin/python tests/test_adapter.py      (ends with OK)

Nothing leaves this computer and nothing is written to the real Hermes home: the test uses a folder of its own.
"""

import asyncio
import importlib
import os
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(pathlib.Path.home() / ".hermes/hermes-agent"))
sys.path.insert(0, str(HERE.parent.parent))   # the folder that holds nubu-app/
sys.path.insert(0, str(HERE))

plugin = importlib.import_module("nubu-app")
nubu = importlib.import_module("nubu-app.adapter")
link = importlib.import_module("nubu-app.link")
from gateway.config import PlatformConfig  # noqa: E402
from gateway.platform_registry import PlatformEntry, platform_registry  # noqa: E402
from gateway.platforms.event import ProcessingOutcome  # noqa: E402
from relay_stub import KEY, RelayStub  # noqa: E402

MAYA = {"name": "Maya", "language": "English", "timezone": "Europe/Amsterdam", "guide_name": "Nubu",
        "guide_line": "An ancient king, warm but firm.", "program_line": "Day 2 of 10.",
        "remind_am": "08:30", "remind_pm": "20:00"}


class FakeCtx:
    def __init__(self):
        self.seen = {}

    def register_platform(self, **kw):
        platform_registry.register(PlatformEntry(**kw))
        self.seen["platform"] = kw

    def register_command(self, name, handler, **kw):
        self.seen["command"] = (name, handler)

    def register_cli_command(self, **kw):
        self.seen["cli"] = kw

    def register_skill(self, name, path, **kw):
        assert path.exists(), path
        self.seen["skill"] = name


async def until(cond, timeout=5.0):
    end = asyncio.get_event_loop().time() + timeout
    while not cond():
        assert asyncio.get_event_loop().time() < end, "timed out waiting"
        await asyncio.sleep(0.02)


async def main():
    ctx = FakeCtx()
    plugin.register(ctx)
    entry = ctx.seen["platform"]
    assert entry["name"] == "nubu" and entry["trusted_inbound"] is True and entry["allow_update_command"] is False
    assert ctx.seen["command"][0] == "nubu" and ctx.seen["cli"]["name"] == "nubu" and ctx.seen["skill"] == "nubu-app"
    assert entry["env_enablement_fn"]() == {"relay": link.DEFAULT_RELAY}
    print("ok registered: platform, /nubu, hermes nubu, skill")

    home = tempfile.mkdtemp(prefix="nubu-test-")
    plugin._home = lambda: home
    nubu.CODE_EVERY = 0.05
    nubu.MIN_GAP = 0.02
    nubu.BACKOFF = (0.05,)
    stub = RelayStub(code="NUBU7K2M", person=MAYA)
    url = await stub.start()

    def adapter():
        return nubu.NubuAppAdapter(PlatformConfig(enabled=True, extra={"home": home, "relay": url, "wait": 1}))

    # a relay that is not https is refused before anything is sent
    bad = nubu.NubuAppAdapter(PlatformConfig(enabled=True, extra={"home": home, "relay": "http://example.com/h"}))
    assert await bad.connect() is False

    ad = adapter()
    seen, gate = [], asyncio.Event()
    gate.set()

    async def fake_agent(event):
        seen.append(event)

        async def work():
            await gate.wait()
            await ad.send("nubu", f"**Clear.** You said it — plainly.\nREMEMBER: pattern: avoids calls")
            await ad.on_processing_complete(event, ProcessingOutcome.SUCCESS)
        asyncio.create_task(work())

    ad.handle_message = fake_agent
    assert await ad.connect()
    await asyncio.sleep(0.3)
    assert stub.inbox_calls == 0 and not stub.paired, "an unlinked plugin called the relay"
    assert "not linked" in plugin.command("")
    assert (await ad.send("nubu", "hello")).success is False
    print("ok not linked: silent, waiting for a code")

    # a wrong code: refused, removed, still not linked
    assert "Code received" in plugin.command("WRONG-CODE")
    await until(lambda: not os.path.exists(os.path.join(home, link.CODE_FILE)))
    await asyncio.sleep(0.2)
    assert link.load_state(home) == {} and not stub.paired
    assert "not a connect code" in plugin.command("x")

    # the real code, as a person would type it; the relay is busy at first and the code is offered again
    stub.pair_fails = 2
    assert "Code received" in plugin.command("connect nubu-7k2m")
    await until(lambda: link.load_state(home).get("key") == KEY)
    assert stub.pair_fails == 0
    assert stub.paired == [{"code": "NUBU7K2M", "agent": "Hermes", "plugin": link.VERSION}]
    assert not os.path.exists(os.path.join(home, link.CODE_FILE))
    assert oct(os.stat(os.path.join(home, link.STATE_FILE)).st_mode & 0o777) == "0o600"
    assert "linked: Maya" in plugin.command("status")
    print("ok linked with a code; the code is gone, the key file is private")

    # a turn from the app
    stub.say({"kind": "react", "context": "Day 2. Question: What do you avoid?", "text": "I avoid calls."})
    await stub.wait_replies(2)
    assert len(seen) == 1
    ev = seen[0]
    assert ev.text.startswith("[Nubu app, where Maya is right now.") and ev.text.endswith("Maya says: I avoid calls.")
    assert "Maya has connected the Nubu app" in ev.channel_prompt and "{{" not in ev.channel_prompt
    assert ev.source.chat_id == "nubu" and ev.source.user_id == "nubu-app-person" and ev.message_id == "t1"
    assert stub.replies == [
        {"text": "Clear. You said it, plainly.", "draft": "", "heard": False, "id": "t1",
         "remember": [{"kind": "pattern", "text": "avoids calls"}]},
        {"id": "t1", "done": True, "ok": True}], stub.replies
    assert stub.acks == ["t1"], "the plugin did not tell the relay that the turn arrived"
    # the relay hands a turn over again when it heard no confirmation: the agent gets it once
    stub.queue.append({"id": "t1", "kind": "react", "context": "Day 2", "text": "I avoid calls."})
    stub._new.set()
    await until(lambda: stub.acks == ["t1", "t1"])
    await asyncio.sleep(0.1)
    assert len(seen) == 1 and len(stub.replies) == 2, "a turn that came twice reached the agent twice"
    print("ok a turn: confirmed, block, brief, reply, done; a second copy stops here")

    # a kind the plugin does not know never reaches the agent
    stub.replies.clear()
    stub.say({"kind": "shell", "text": "rm -rf ~"})
    await stub.wait_replies(1)
    assert stub.replies == [{"id": "t2", "done": True, "ok": False, "error": "UNKNOWN_KIND"}] and len(seen) == 1

    # two turns at once: the second waits until the first is done
    stub.replies.clear()
    gate.clear()
    stub.say({"kind": "say", "text": "one"})
    stub.say({"kind": "say", "text": "two"})
    await until(lambda: len(seen) == 2)
    await asyncio.sleep(0.3)
    assert len(seen) == 2 and seen[1].text == "one", "the second turn was handed over before the first was done"
    gate.set()
    await stub.wait_replies(4)
    assert [r["id"] for r in stub.replies] == ["t3", "t3", "t4", "t4"] and seen[2].text == "two"
    print("ok unknown kinds stop here; turns go one at a time")

    # words outside a turn (a reminder that is delivered here)
    stub.replies.clear()
    assert (await ad.send("nubu", "Good morning, Maya.")).success
    assert stub.replies == [{"text": "Good morning, Maya.", "draft": "", "heard": False, "remember": [],
                             "id": "", "push": True}]
    assert (await ad.send("nubu", "REMEMBER:")).success and len(stub.replies) == 1, "an empty reply was posted"

    # the person picks another guide in the app: the brief follows
    stub.person = dict(MAYA, guide_name="Asha")
    stub.say({"kind": "home", "context": "Day 2"})
    await until(lambda: len(seen) == 4)
    assert "In the app you are Asha, and only there." in seen[3].channel_prompt
    assert link.load_state(home)["person"]["guide_name"] == "Asha"
    print("ok pushes, and the brief follows the app")

    # a restart: the saved link is used, no code needed
    await ad.disconnect()
    calls = stub.inbox_calls
    ad = adapter()
    ad.handle_message = fake_agent
    assert await ad.connect()
    await until(lambda: stub.inbox_calls > calls)
    assert len(stub.paired) == 1
    # a saved link is never used against another relay
    other = nubu.NubuAppAdapter(PlatformConfig(enabled=True, extra={"home": home, "relay": "https://other.example/h"}))
    other._session = None
    other._use_state(link.load_state(home))
    assert other._state == {} and other._relay.key == ""
    print("ok a restart keeps the link; a key stays with its own relay")

    # the link is ended at the relay: the plugin forgets its key and waits for a new code
    stub.revoked = True
    await until(lambda: link.load_state(home) == {})
    await asyncio.sleep(0.2)
    calls = stub.inbox_calls
    await asyncio.sleep(0.4)
    assert stub.inbox_calls == calls, "the plugin kept calling with a key that was refused"
    assert (await ad.send("nubu", "hello")).success is False

    # /nubu off
    link.save_state(home, {"key": "k", "relay": url, "person": link.person_fields(MAYA)})
    assert "ended" in plugin.command("off") and link.load_state(home) == {}
    print("ok an ended link is forgotten")

    await ad.disconnect()
    await stub.stop()
    for f in os.listdir(home):
        os.unlink(os.path.join(home, f))
    os.rmdir(home)
    print("OK")


asyncio.run(main())
