"""State and memory. Port: open_memory(cfg) -> (checkpointer, store).

checkpointer = short-term (thread state; required by HITL and reconnect).
store        = long-term (facts about a user across threads), exposed as remember/recall tools.
"""

from __future__ import annotations

import contextlib
import uuid

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore


@contextlib.asynccontextmanager
async def open_memory(cfg: dict):
    kind = cfg.get("checkpointer", "memory")
    if kind == "memory":
        yield InMemorySaver(), InMemoryStore()
        return
    if kind == "postgres":
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from langgraph.store.postgres.aio import AsyncPostgresStore

        async with (
            AsyncPostgresSaver.from_conn_string(cfg["dsn"]) as saver,
            AsyncPostgresStore.from_conn_string(cfg["dsn"]) as store,
        ):
            await saver.setup()
            await store.setup()
            yield saver, store
        return
    raise ValueError(f"unknown checkpointer: {kind}")


def memory_tools(store) -> list:
    def ns(config: RunnableConfig) -> tuple:
        return ("memories", config["configurable"].get("user_id", "anonymous"))

    @tool
    async def remember(fact: str, config: RunnableConfig) -> str:
        """사용자가 다음 대화에서도 기억해 달라고 한 사실이나 선호를 저장한다."""
        await store.aput(ns(config), str(uuid.uuid4()), {"fact": fact})
        return "저장했습니다."

    @tool
    async def recall(config: RunnableConfig) -> str:
        """이전 대화에서 저장해 둔 사용자에 대한 사실·선호를 불러온다."""
        items = await store.asearch(ns(config), limit=20)
        return "\n".join(f"- {i.value['fact']}" for i in items) or "저장된 기억이 없습니다."

    return [remember, recall]
