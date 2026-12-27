import asyncio
import json
import logging
import types
from contextlib import suppress

import httpx
import pytest

from tholos import telegram
from tholos import workspace as w
from tholos.db import now

runner_stub = types.SimpleNamespace(calls=[])


async def _decide(db, approval_id, approve, always=False):
    runner_stub.calls.append(("decide", approval_id, approve, always))


def _answer(db, approval_id, text):
    runner_stub.calls.append(("answer", approval_id, text))


runner_stub.decide = _decide
runner_stub.answer = _answer


@pytest.fixture(autouse=True)
def stub_runner(monkeypatch):
    monkeypatch.setattr(telegram, "runner", runner_stub)
    runner_stub.calls.clear()


def make_transport(calls, updates=None):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "getUpdates":
            return httpx.Response(200, json={"ok": True, "result": updates or []})
        if method == "sendMessage":
            result = {"message_id": 1000 + len(calls)}
            return httpx.Response(200, json={"ok": True, "result": result})
        if method == "answerCallbackQuery":
            return httpx.Response(200, json={"ok": True, "result": True})
        return httpx.Response(200, json={"ok": True, "result": None})

    return httpx.MockTransport(handler)


def make_poller(db, calls):
    return telegram.Poller(db, "token", "42", transport=make_transport(calls))


def payloads(calls, method):
    return [
        json.loads(request.content)
        for request in calls
        if request.url.path.endswith(f"/{method}")
    ]


def seed_approval(db, kind="approve"):
    agent = w.get_agent(db, "Scout")
    agent_id = agent["id"] if agent else w.save_agent(
        db, None, "Scout", "You check sources.", None, ["finish"], 12, False
    )
    run_id = w.queue_run(db, agent_id, "trigger", "task")
    step_id = db.execute(
        "INSERT INTO steps(run_id,n,thought,tool,args,result,status,ms,created_at) "
        "VALUES(?,1,'t','web_fetch','{}','{}','waiting',0,?)",
        (run_id, now()),
    ).lastrowid
    return db.execute(
        "INSERT INTO approvals(run_id,step_id,agent_id,kind,tool,args,args_hash,preview,"
        "status,created_at) VALUES(?,?,?,?,?,'{}','h','fetch example.com','pending',?)",
        (run_id, step_id, agent_id, kind, "web_fetch", now()),
    ).lastrowid


def test_owner_filter(db):
    calls = []
    poller = make_poller(db, calls)

    async def main():
        for _ in range(2):
            await poller.handle_update(
                {"update_id": 1, "message": {"message_id": 1, "chat": {"id": 999},
                                             "from": {"id": 42}, "text": "hello"}}
            )

    asyncio.run(main())
    assert payloads(calls, "sendMessage") == []
    assert poller.ignored_chats == {"999"}


@pytest.mark.parametrize("chat_id,sender_id", [(42, 999), (999, 42), (42, None)])
def test_callback_requires_owner_sender_and_chat(db, chat_id, sender_id):
    calls, wakes = [], []
    poller = make_poller(db, calls)
    poller.wake = lambda: wakes.append(True)
    approval_id = seed_approval(db)
    callback = {"id": "cb", "data": poller.callback("a", approval_id),
                "message": {"chat": {"id": chat_id}}}
    if sender_id is not None:
        callback["from"] = {"id": sender_id}

    async def main():
        await poller.handle_update({"update_id": 1, "callback_query": callback})
        await poller.stop()

    asyncio.run(main())
    assert not runner_stub.calls
    assert not calls and not wakes
    assert w.list_waiting(db)[0]["id"] == approval_id


@pytest.mark.parametrize("chat_id,sender_id", [(42, 999), (999, 42), (42, None)])
@pytest.mark.parametrize("reply", [False, True])
def test_message_requires_owner_sender_and_chat(db, chat_id, sender_id, reply):
    calls, wakes = [], []
    poller = make_poller(db, calls)
    poller.wake = lambda: wakes.append(True)
    question_id = seed_approval(db, kind="question")
    poller.question_messages[5] = question_id
    message = {"message_id": 7, "chat": {"id": chat_id}, "text": "Scout: check papers"}
    if sender_id is not None:
        message["from"] = {"id": sender_id}
    if reply:
        message["reply_to_message"] = {"message_id": 5}

    async def main():
        await poller.handle_update({"update_id": 1, "message": message})
        await poller.stop()

    asyncio.run(main())
    assert not runner_stub.calls
    assert not calls and not wakes
    assert not w.list_tasks(db)
    assert w.list_waiting(db)[0]["id"] == question_id


def test_callback_hmac_check(db):
    calls = []
    poller = make_poller(db, calls)
    approval_id = seed_approval(db)
    runner_stub.calls.clear()

    async def main():
        await poller.handle_update(
            {"update_id": 1, "callback_query": {
                "id": "cb1", "data": f"a:{approval_id}:000000000000", "from": {"id": 42},
                "message": {"chat": {"id": 42}}}})

    asyncio.run(main())
    assert runner_stub.calls == []
    answers = payloads(calls, "answerCallbackQuery")
    assert answers and "not valid" in answers[0]["text"]


def test_approve_flow_calls_decide(db):
    calls = []
    poller = make_poller(db, calls)
    seed_approval(db)
    runner_stub.calls.clear()

    async def main():
        for action, approve, always in (("a", True, False), ("d", False, False), ("w", True, True)):
            fresh_id = seed_approval(db)
            await poller.handle_update(
                {"update_id": 1, "callback_query": {
                    "id": "cb", "data": poller.callback(action, fresh_id), "from": {"id": 42},
                    "message": {"chat": {"id": 42}}}})
            assert ("decide", fresh_id, approve, always) in runner_stub.calls

    asyncio.run(main())
    answers = payloads(calls, "answerCallbackQuery")
    assert {a["text"] for a in answers} == {"Approved.", "Denied.", "Always allowed."}


def test_callback_answers_when_the_approval_was_decided_meanwhile(db, monkeypatch):
    calls = []
    poller = make_poller(db, calls)
    approval_id = seed_approval(db)

    async def decided(db, approval_id, approve, always=False):
        raise ValueError("Approval is not pending")

    monkeypatch.setattr(runner_stub, "decide", decided)

    async def main():
        await poller.handle_update(
            {"update_id": 1, "callback_query": {
                "id": "cb", "data": poller.callback("a", approval_id), "from": {"id": 42},
                "message": {"chat": {"id": 42}}}})

    asyncio.run(main())
    assert [a["text"] for a in payloads(calls, "answerCallbackQuery")] == ["Already decided."]


def test_message_creates_task_for_named_agent(db):
    calls = []
    poller = make_poller(db, calls)
    w.save_agent(db, None, "Scout", "You check sources.", None, ["finish"], 12, False)
    w.save_agent(db, None, "Analyst", "You score leads.", None, ["finish"], 12, False)

    async def main():
        await poller.handle_update(
            {"update_id": 1, "message": {"message_id": 5, "chat": {"id": 42}, "from": {"id": 42},
                                         "text": "Scout: check the new papers"}})
        await poller.handle_update(
            {"update_id": 2, "message": {"message_id": 6, "chat": {"id": 42}, "from": {"id": 42},
                                         "text": "plain note for the team"}})

    asyncio.run(main())
    scout = w.get_agent(db, "Scout")
    analyst = w.get_agent(db, "Analyst")
    tasks = w.list_tasks(db)
    assert tasks[1]["title"] == "check the new papers"
    assert tasks[1]["agent_id"] == scout["id"]
    assert tasks[1]["created_by"] == "telegram"
    assert tasks[0]["title"] == "plain note for the team"
    assert tasks[0]["agent_id"] == analyst["id"]  # first agent by name order
    confirms = payloads(calls, "sendMessage")
    assert any("Task added for Scout" in m["text"] for m in confirms)


def test_question_notify_and_reply(db):
    calls = []
    poller = make_poller(db, calls)
    approval_id = seed_approval(db, kind="question")
    runner_stub.calls.clear()

    async def main():
        await poller.notify()
        messages = payloads(calls, "sendMessage")
        assert len(messages) == 1
        assert "asks:" in messages[0]["text"]
        message_id = next(iter(poller.question_messages))
        assert poller.question_messages[message_id] == approval_id
        await poller.handle_update(
            {"update_id": 1, "message": {
                "message_id": 7, "chat": {"id": 42}, "from": {"id": 42}, "text": "yes, go ahead",
                "reply_to_message": {"message_id": message_id}}})

    asyncio.run(main())
    assert ("answer", approval_id, "yes, go ahead") in runner_stub.calls


def test_question_reply_survives_poller_restart(db, monkeypatch):
    calls = []
    poller1 = make_poller(db, calls)
    w.save_agent(db, None, "Scout", "You check sources.", None, ["finish"], 12, False)
    approval_id = seed_approval(db, kind="question")
    runner_stub.calls.clear()

    async def main():
        await poller1.notify()
        message_id = next(iter(poller1.question_messages))
        assert poller1.question_messages[message_id] == approval_id

        # Simulate a bot restart with a fresh Poller sharing only the SQLite database.
        poller2 = make_poller(db, calls)
        assert poller2.question_messages[message_id] == approval_id
        await poller2.handle_update(
            {"update_id": 1, "message": {
                "message_id": 8, "chat": {"id": 42}, "from": {"id": 42},
                "text": "answer after restart",
                "reply_to_message": {"message_id": message_id}}})
        assert ("answer", approval_id, "answer after restart") in runner_stub.calls
        assert w.list_tasks(db) == []

        # A reply to an already-answered or expired question returns the existing message.
        def already_answered(db, approval_id, text):
            raise ValueError("Question is not pending")

        monkeypatch.setattr(runner_stub, "answer", already_answered)
        await poller2.handle_update(
            {"update_id": 2, "message": {
                "message_id": 9, "chat": {"id": 42}, "from": {"id": 42},
                "text": "late reply",
                "reply_to_message": {"message_id": message_id}}})
        assert w.list_tasks(db) == []

        # An ordinary non-reply message still creates a task.
        await poller2.handle_update(
            {"update_id": 3, "message": {
                "message_id": 10, "chat": {"id": 42}, "from": {"id": 42},
                "text": "Scout: fresh task"}})

    asyncio.run(main())
    sent = [m["text"] for m in payloads(calls, "sendMessage")]
    assert "Answer sent." in sent
    assert "That question was already answered." in sent
    assert "Task added for Scout." in sent
    assert [t["title"] for t in w.list_tasks(db)] == ["fresh task"]


def test_question_reply_map_scoped_by_bot_and_chat(db):
    calls = []
    bot_a = telegram.Poller(db, "111:aaa", "42", transport=make_transport(calls))
    bot_b = telegram.Poller(db, "222:bbb", "42", transport=make_transport(calls))
    other_chat = telegram.Poller(db, "111:aaa", "99", transport=make_transport(calls))
    w.save_agent(db, None, "Scout", "You check sources.", None, ["finish"], 12, False)
    approval_id = seed_approval(db, kind="question")
    runner_stub.calls.clear()

    async def main():
        await bot_a.notify()
        message_id = next(iter(bot_a.question_messages))
        assert bot_a.question_messages[message_id] == approval_id

        # Switching bots or chats starts with its own empty map.
        bot_b_reloaded = telegram.Poller(db, "222:bbb", "42", transport=make_transport(calls))
        other_chat_reloaded = telegram.Poller(db, "111:aaa", "99", transport=make_transport(calls))
        assert bot_b_reloaded.question_messages == {}
        assert other_chat_reloaded.question_messages == {}
        assert bot_b.question_key != bot_a.question_key
        assert other_chat.question_key != bot_a.question_key

        # Replying to the same message_id on bot_b creates a task instead of answering bot_a.
        await bot_b_reloaded.handle_update(
            {"update_id": 1, "message": {
                "message_id": 11, "chat": {"id": 42}, "from": {"id": 42},
                "text": "Scout: task on bot b",
                "reply_to_message": {"message_id": message_id}}})
        assert runner_stub.calls == []
        assert [t["title"] for t in w.list_tasks(db)] == ["task on bot b"]

        # The original bot/chat still resolves its saved question after restart.
        bot_a_reloaded = telegram.Poller(db, "111:aaa", "42", transport=make_transport(calls))
        assert bot_a_reloaded.question_messages[message_id] == approval_id
        await bot_a_reloaded.handle_update(
            {"update_id": 2, "message": {
                "message_id": 12, "chat": {"id": 42}, "from": {"id": 42},
                "text": "answer on bot a",
                "reply_to_message": {"message_id": message_id}}})
        assert ("answer", approval_id, "answer on bot a") in runner_stub.calls

    asyncio.run(main())


def test_approval_notify_sends_buttons(db):
    calls = []
    poller = make_poller(db, calls)
    approval_id = seed_approval(db)

    async def main():
        await poller.notify()

    asyncio.run(main())
    messages = payloads(calls, "sendMessage")
    assert len(messages) == 1
    buttons = messages[0]["reply_markup"]["inline_keyboard"][0]
    assert [b["text"] for b in buttons] == ["Approve", "Deny", "Always allow"]
    assert buttons[0]["callback_data"] == poller.callback("a", approval_id)


def test_failed_send_is_retried_on_the_next_notify(db):
    calls, failed = [], []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if not failed:
            failed.append(request)
            return httpx.Response(500, json={"ok": False})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    poller = telegram.Poller(db, "token", "42", transport=httpx.MockTransport(handler))
    seed_approval(db)

    async def main():
        with pytest.raises(ValueError):
            await poller.notify()
        await poller.notify()

    asyncio.run(main())
    assert len(payloads(calls, "sendMessage")) == 2


def test_failed_run_and_owner_task_notify(db):
    calls = []
    poller = make_poller(db, calls)
    agent_id = w.save_agent(db, None, "Scout", "You check sources.", None, ["finish"], 12, False)
    run_id = w.queue_run(db, agent_id, "trigger", "task")
    db.execute(
        "UPDATE runs SET status='failed', error='step limit', ended_at=? WHERE id=?",
        (now(), run_id),
    )
    w.add_task(db, "look at this", to=None)

    async def main():
        await poller.notify()

    asyncio.run(main())
    texts = [m["text"] for m in payloads(calls, "sendMessage")]
    assert any(f"Run #{run_id}" in t and "failed" in t for t in texts)
    assert any("look at this" in t for t in texts)


def test_http_error_never_logs_the_token(db, caplog):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(401, json={"ok": False, "error_code": 401})

    poller = telegram.Poller(db, "secret-token-value", "42", transport=httpx.MockTransport(handler))

    async def main():
        task = asyncio.create_task(poller._loop())
        deadline = asyncio.get_running_loop().time() + 5
        while not calls and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await poller.client.aclose()

    with caplog.at_level(logging.WARNING, logger="tholos.telegram"):
        asyncio.run(main())
    assert calls
    assert "HTTP 401" in caplog.text
    assert "secret-token-value" not in caplog.text


def test_loop_survives_unexpected_errors(db, monkeypatch):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"ok": True, "result": []})

    poller = telegram.Poller(db, "token", "42", transport=httpx.MockTransport(handler))

    async def broken_notify():
        raise RuntimeError("database is locked")

    real_sleep = asyncio.sleep

    async def quick_sleep(delay, *args):
        await real_sleep(0.01 if delay == 5 else delay)

    monkeypatch.setattr(poller, "notify", broken_notify)
    monkeypatch.setattr(asyncio, "sleep", quick_sleep)

    async def main():
        task = asyncio.create_task(poller._loop())
        deadline = asyncio.get_running_loop().time() + 5
        while len(calls) < 2 and asyncio.get_running_loop().time() < deadline:
            await real_sleep(0.05)
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await poller.client.aclose()

    asyncio.run(main())
    assert len(calls) >= 2
