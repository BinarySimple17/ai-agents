"""Юнит-тесты ValkeyCheckpointer (S08, ревью Minor-9): контракт BaseCheckpointSaver
на фейковом redis-клиенте — без инфры (S00 правило 7; живой Valkey — integration
test_clarify_resume.py).

Самый рискованный новый код S08 — рукописный контракт сейвера: здесь точечно
проверены roundtrip put/get_tuple (channel_values inline), latest-индекс,
first-wins put_writes (+ перезапись спец-каналов WRITES_IDX_MAP), порядок
pending_writes (writes_sort_key), delete_thread, TTL-истёк (ruling R3:
get_tuple → None — раннер синтезирует clarification) и граница ошибок хранилища
(ревью Important-2: redis-сбой → CheckpointStoreError, не сырой RedisError).
"""

import fnmatch
from collections.abc import Iterator
from typing import Any

import pytest
from redis.exceptions import RedisError

from text_to_sql_agent.application.ports.checkpointer import CheckpointStoreError
from text_to_sql_agent.infrastructure.cache import valkey_checkpointer as vc_module
from text_to_sql_agent.infrastructure.cache.valkey_checkpointer import (
    WRITES_IDX_MAP,
    ValkeyCheckpointer,
)

# --- Фейковый redis-клиент: dict-хранилище с TTL по управляемым часам ---


class _FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.t = float(start)


class _FakePipeline:
    def __init__(self, client: "_FakeRedis") -> None:
        self._client = client
        self._ops: list[tuple[str, str, bytes, int | None]] = []

    def set(self, key: str, value: bytes, ex: int | None = None) -> "_FakePipeline":
        self._ops.append(("set", key, value, ex))
        return self

    def execute(self) -> list[bool]:
        return [self._client.set(key, value, ex=ex) for _, key, value, ex in self._ops]


class _FakeRedis:
    """Мини-двойник redis: SETEX-семантика (value, expires_at), SCAN по glob."""

    def __init__(self, clock: _FakeClock, *, fail: bool = False) -> None:
        self._store: dict[str, tuple[bytes, float | None]] = {}
        self.clock = clock
        self.fail = fail  # True — все операции бросают RedisError (сбой хранилища)

    def _norm(self, key: bytes | str) -> str:
        # Контракт redis: SCAN отдаёт bytes — операции с ключами нормализуем
        return key.decode("ascii") if isinstance(key, bytes) else key

    def _expire_ok(self, key: str) -> bool:
        entry = self._store.get(key)
        if entry is None:
            return False
        _, expires_at = entry
        if expires_at is not None and self.clock.t >= expires_at:
            del self._store[key]  # TTL истёк — ключ исчез (ruling R3)
            return False
        return True

    def set(self, key: str, value: bytes | str, ex: int | None = None) -> bool:
        if self.fail:
            raise RedisError("соединение разорвано")
        # Контракт redis: SET хранит байты (str значения кодируются), GET
        # возвращает bytes — адаптер рассчитывает на .decode()
        raw = value.encode("ascii") if isinstance(value, str) else value
        expires_at = None if ex is None else self.clock.t + ex
        self._store[self._norm(key)] = (raw, expires_at)
        return True

    def get(self, key: bytes | str) -> bytes | None:
        if self.fail:
            raise RedisError("соединение разорвано")
        normalized = self._norm(key)
        if not self._expire_ok(normalized):
            return None
        return self._store[normalized][0]

    def exists(self, key: bytes | str) -> int:
        if self.fail:
            raise RedisError("соединение разорвано")
        return 1 if self._expire_ok(self._norm(key)) else 0

    def scan_iter(self, match: str = "") -> Iterator[bytes]:
        if self.fail:
            raise RedisError("соединение разорвано")
        for key in list(self._store):
            if fnmatch.fnmatchcase(key, match) and self._expire_ok(key):
                yield key.encode("ascii")

    def delete(self, *keys: bytes | str) -> int:
        if self.fail:
            raise RedisError("соединение разорвано")
        removed = 0
        for key in keys:  # SCAN отдаёт bytes — нормализуем к str-ключам хранилища
            normalized = key.decode("ascii") if isinstance(key, bytes) else key
            if self._store.pop(normalized, None) is not None:
                removed += 1
        return removed

    def pipeline(self) -> _FakePipeline:
        return _FakePipeline(self)

    def close(self) -> None:  # noqa: B027 — контракт, пустая реализация легальна
        ...


class _FakeRedisFactory:
    """Двойник класса Redis: адаптер вызывает Redis.from_url(url, …)."""

    def __init__(self, client: _FakeRedis) -> None:
        self.client = client

    def from_url(self, url: str, **kwargs: Any) -> _FakeRedis:
        return self.client


def _saver(monkeypatch: pytest.MonkeyPatch, clock: _FakeClock, *, fail: bool = False):
    client = _FakeRedis(clock, fail=fail)
    monkeypatch.setattr(vc_module, "Redis", _FakeRedisFactory(client))
    return ValkeyCheckpointer("redis://fake:6379/0", ttl_s=600), client


def _config(thread_id: str, checkpoint_id: str | None = None) -> dict[str, Any]:
    configurable: dict[str, Any] = {"thread_id": thread_id, "checkpoint_ns": ""}
    if checkpoint_id:
        configurable["checkpoint_id"] = checkpoint_id
    return {"configurable": configurable}


def _checkpoint(ckpt_id: str, value: str = "Q1") -> dict[str, Any]:
    return {
        "v": 1,
        "id": ckpt_id,
        "ts": "2026-11-22T00:00:00+00:00",
        "channel_values": {"question": value},
        "channel_versions": {},
        "versions_seen": {},
    }


CKPT1 = "00000001-0000-0000-0000-000000000000"
CKPT2 = "00000002-0000-0000-0000-000000000000"


class TestRoundtrip:
    def test_put_get_tuple_roundtrip(self, monkeypatch: pytest.MonkeyPatch) -> None:
        saver, _ = _saver(monkeypatch, _FakeClock())
        returned = saver.put(_config("t1"), _checkpoint(CKPT1), {"source": "loop"}, {})
        assert returned["configurable"]["checkpoint_id"] == CKPT1
        tuple_ = saver.get_tuple(_config("t1"))
        assert tuple_ is not None
        assert tuple_.checkpoint["channel_values"]["question"] == "Q1"
        assert tuple_.config["configurable"]["checkpoint_id"] == CKPT1
        assert tuple_.metadata == {"source": "loop"}

    def test_latest_index_returns_newest(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # get_tuple БЕЗ checkpoint_id — последний чекпоинт thread (порядок resume)
        saver, _ = _saver(monkeypatch, _FakeClock())
        saver.put(_config("t1"), _checkpoint(CKPT1), {}, {})
        saver.put(_config("t1", CKPT1), _checkpoint(CKPT2, value="Q2"), {}, {})
        tuple_ = saver.get_tuple(_config("t1"))
        assert tuple_ is not None
        assert tuple_.checkpoint["channel_values"]["question"] == "Q2"

    def test_parent_config_preserved(self, monkeypatch: pytest.MonkeyPatch) -> None:
        saver, _ = _saver(monkeypatch, _FakeClock())
        saver.put(_config("t1"), _checkpoint(CKPT1), {}, {})
        saver.put(_config("t1", CKPT1), _checkpoint(CKPT2), {}, {})
        tuple_ = saver.get_tuple(_config("t1", CKPT2))
        assert tuple_ is not None
        assert tuple_.parent_config is not None
        assert tuple_.parent_config["configurable"]["checkpoint_id"] == CKPT1


class TestWrites:
    def test_first_wins_per_task_and_idx(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # MemorySaver-семантика: повторная запись того же (task_id, idx) — skip
        saver, _ = _saver(monkeypatch, _FakeClock())
        saver.put(_config("t1"), _checkpoint(CKPT1), {}, {})
        saver.put_writes(_config("t1", CKPT1), [("question", "первая")], "task-a")
        saver.put_writes(_config("t1", CKPT1), [("question", "вторая")], "task-a")
        tuple_ = saver.get_tuple(_config("t1"))
        assert tuple_ is not None
        assert tuple_.pending_writes == [("task-a", "question", "первая")]

    def test_special_channels_always_overwrite(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # WRITES_IDX_MAP (отрицательные idx — спец-каналы __error__ и др.):
        # перезапись разрешена всегда (семантика MemorySaver)
        special = next(iter(WRITES_IDX_MAP))
        saver, _ = _saver(monkeypatch, _FakeClock())
        saver.put(_config("t1"), _checkpoint(CKPT1), {}, {})
        saver.put_writes(_config("t1", CKPT1), [(special, "раз")], "task-a")
        saver.put_writes(_config("t1", CKPT1), [(special, "два")], "task-a")
        tuple_ = saver.get_tuple(_config("t1"))
        assert tuple_ is not None
        assert tuple_.pending_writes == [("task-a", special, "два")]

    def test_pending_writes_sorted_by_sort_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Порядок pending_writes — writes_sort_key(task_path, task_id, idx)
        saver, _ = _saver(monkeypatch, _FakeClock())
        saver.put(_config("t1"), _checkpoint(CKPT1), {}, {})
        saver.put_writes(_config("t1", CKPT1), [("question", "b")], "task-2", task_path="p2")
        saver.put_writes(_config("t1", CKPT1), [("question", "a")], "task-1", task_path="p1")
        tuple_ = saver.get_tuple(_config("t1"))
        assert tuple_ is not None
        assert [w[0] for w in tuple_.pending_writes] == ["task-1", "task-2"]


class TestLifecycle:
    def test_ttl_expiry_yields_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Ruling R3: TTL истёк → ключей нет → get_tuple None (раннер синтезирует
        # clarification-исход, не исключение)
        clock = _FakeClock()
        saver, client = _saver(monkeypatch, clock)
        saver.put(_config("t1"), _checkpoint(CKPT1), {}, {})
        saver.put_writes(_config("t1", CKPT1), [("question", "w")], "task-a")
        assert list(client.scan_iter(match="ckptr:t1:*"))
        clock.t = 601.0  # TTL 600 истёк
        assert saver.get_tuple(_config("t1")) is None
        assert list(client.scan_iter(match="ckptr:t1:*")) == []

    def test_delete_thread_clears_everything(self, monkeypatch: pytest.MonkeyPatch) -> None:
        saver, client = _saver(monkeypatch, _FakeClock())
        saver.put(_config("t1"), _checkpoint(CKPT1), {}, {})
        saver.put_writes(_config("t1", CKPT1), [("question", "w")], "task-a")
        saver.delete_thread("t1")
        assert list(client.scan_iter(match="ckptr:t1:*")) == []
        assert saver.get_tuple(_config("t1")) is None

    def test_list_materializes_desc(self, monkeypatch: pytest.MonkeyPatch) -> None:
        saver, _ = _saver(monkeypatch, _FakeClock())
        saver.put(_config("t1"), _checkpoint(CKPT1), {}, {})
        saver.put(_config("t1", CKPT1), _checkpoint(CKPT2), {}, {})
        listed = list(saver.list(_config("t1")))
        assert [t.config["configurable"]["checkpoint_id"] for t in listed] == [CKPT2, CKPT1]


class TestStoreBoundary:
    def test_redis_failure_raises_typed_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Ревью S08 Important-2: сырой redis-сбой не выходит из адаптера —
        # типизированный CheckpointStoreError (раннер → валидный fail-исход)
        saver, _ = _saver(monkeypatch, _FakeClock(), fail=True)
        with pytest.raises(CheckpointStoreError, match="хранилище сессий недоступно"):
            saver.get_tuple(_config("t1"))
        with pytest.raises(CheckpointStoreError, match="хранилище сессий недоступно"):
            saver.put(_config("t1"), _checkpoint(CKPT1), {}, {})
        with pytest.raises(CheckpointStoreError, match="хранилище сессий недоступно"):
            saver.delete_thread("t1")

    def test_list_boundary_is_guarded_not_lazy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Re-review M-r4: list был генератором — тело мимо guard-декоратора;
        # материализация гарантирует, что redis-сбой ловится при ВЫЗОВЕ, а не
        # при первом next() (на генераторной версии тест не падал бы)
        saver, _ = _saver(monkeypatch, _FakeClock(), fail=True)
        with pytest.raises(CheckpointStoreError, match="хранилище сессий недоступно"):
            saver.list(_config("t1"))


# --- Allowlist msgpack-сериализации (S27, находка живого resume) ---
# Дефолтный JsonPlusSerializer пропускал незарегистрированные типы с
# deprecation-warning «will be blocked in a future version» — VO из AgentState
# (Assumption на interrupt-чекпоинте) десериализовались «на честном слове».
# Семантика allowlist (ревью S27 I1, проверено на живом serde): dump
# pydantic-VO список НЕ гейтит; гейтится LOAD — тип вне списка получает
# «Blocked deserialization» и СЫРОЙ dict вместо VO (тихий dict-дрейф на resume).


class _Foreign:
    """Несериализуемый объект (без model_dump/_asdict) — не про allowlist."""


def _checkpointer() -> ValkeyCheckpointer:
    # Redis.from_url ленив — соединения нет до первой команды; serde-тесты
    # используют только self.serde, инфра не нужна (S00 правило 7)
    return ValkeyCheckpointer("redis://localhost:6399/0", ttl_s=600)


def test_domain_vos_roundtrip_without_unregistered_warning(
    recwarn: pytest.WarningsRecorder,
) -> None:
    import warnings as _warnings

    from text_to_sql_agent.domain.entities import Assumption
    from text_to_sql_agent.domain.result_compact import ResultCompact
    from text_to_sql_agent.domain.skeleton import Skeleton

    ckpt = _checkpointer()
    assumption = Assumption(source="user_answer", text="за 2026 год")
    skeleton = Skeleton(
        tables=("orders", "customers"),
        from_table="orders",
        join_sections=("INNER JOIN customers ON orders.customer_id = customers.customer_id",),
        mandatory_predicates=(),
        skeleton_hash="abc123",
    )
    blob = ckpt.serde.dumps_typed((assumption, skeleton, None))
    with _warnings.catch_warnings():
        _warnings.simplefilter("error")  # «unregistered type» теперь ошибка теста
        assumption_back, skeleton_back, _ = ckpt.serde.loads_typed(blob)
    assert assumption_back == assumption
    assert skeleton_back == skeleton
    assert not [w for w in recwarn if "unregistered" in str(w.message)]
    # ResultCompact — тот же allowlist (pydantic-VO из state, S15)
    compact = ResultCompact(row_count=1, sample=[{"n": 5}])
    blob2 = ckpt.serde.dumps_typed((compact,))
    (compact_back,) = ckpt.serde.loads_typed(blob2)
    assert compact_back == compact
    from text_to_sql_agent.domain.sql_validation import SqlOnFilter

    on_filter = SqlOnFilter(sources=("child",), has_unqualified=True)
    blob3 = ckpt.serde.dumps_typed((on_filter,))
    (filter_back,) = ckpt.serde.loads_typed(blob3)
    assert filter_back == on_filter
    assert isinstance(filter_back, SqlOnFilter)


def test_solve_state_full_roundtrip_is_typed_without_unregistered_warning(
    recwarn: pytest.WarningsRecorder,
) -> None:
    import warnings as _warnings

    from text_to_sql_agent.domain.join_plan import JoinPlan
    from text_to_sql_agent.domain.query_plan import QueryPlan
    from text_to_sql_agent.domain.result_compact import ColumnAggregate, ResultCompact
    from text_to_sql_agent.domain.solve import (
        SolveAction,
        SolveArtifact,
        SolveCounters,
        SolveFinal,
        SolveState,
        SolveStatus,
        ToolObservation,
    )

    sql = "SELECT id FROM orders LIMIT 1000"
    plan = JoinPlan(tables=["orders"], edges=[], graph_version=7)
    query_plan = QueryPlan(join_plan=plan, required_tables=("orders",))
    compact = ResultCompact(
        row_count=2,
        sample=[],
        aggregates={"total": ColumnAggregate(sum=3.0, avg=1.5, min=1.0, max=2.0)},
    )
    artifact = (
        SolveArtifact()
        .with_validation(sql, query_plan=query_plan)
        .with_execution(sql, row_count=2, truncated=False, query_plan=query_plan, compact=compact)
    )
    state = SolveState(
        history=[
            ToolObservation.success("inspect_schema", {"tables": ["orders"]}),
            ToolObservation.failure("finish", error_class="finish_gate_failed", retryable=True),
        ],
        pending_action=SolveAction(reason="проверяю", tool="inspect_schema"),
        counters=SolveCounters(steps=2, llm_calls=2, tool_calls=2, elapsed_s=0.5),
        artifact=artifact,
        final=SolveFinal(summary="итог", sql=sql, row_count=2),
        status=SolveStatus.FINISH,
        plan_candidates=(query_plan,),
    )
    ckpt = _checkpointer()
    blob = ckpt.serde.dumps_typed((state,))
    with _warnings.catch_warnings():
        _warnings.simplefilter("error")
        (state_back,) = ckpt.serde.loads_typed(blob)
    assert isinstance(state_back, SolveState)
    assert isinstance(state_back.status, SolveStatus)
    assert state_back.status is SolveStatus.FINISH
    assert isinstance(state_back.artifact, SolveArtifact)
    assert isinstance(state_back.final, SolveFinal)
    assert isinstance(state_back.artifact.query_plan, QueryPlan)
    assert isinstance(state_back.artifact.query_plan.join_plan, JoinPlan)
    assert state_back.artifact.query_plan == query_plan
    assert len(state_back.plan_candidates) == 1
    assert isinstance(state_back.plan_candidates[0], QueryPlan)
    assert state_back.plan_candidates[0] == query_plan
    assert isinstance(state_back.artifact.execution.compact, ResultCompact)
    assert state_back.artifact.execution.compact == compact
    assert isinstance(state_back.artifact.execution.compact.aggregates["total"], ColumnAggregate)
    assert state_back.final == state.final
    assert state_back.artifact == state.artifact
    assert state_back.history == state.history
    assert state_back.pending_action == state.pending_action
    assert state_back.counters == state.counters
    assert not [w for w in recwarn if "unregistered" in str(w.message)]


def test_unregistered_vo_degrades_to_dict_on_load_not_vo() -> None:
    # Честный deny-семант (ревью S27 I1): pydantic-VO вне allowlist dump-ится,
    # но на LOAD возвращает сырой dict — НЕ экземпляр класса; «забытый» VO в
    # state дрейфует в dict после resume — добавление в _CHECKPOINT_MSGPACK_TYPES
    # обязательно тем же коммитом, что и VO в state (S00 контракт 1)
    from pydantic import BaseModel

    class _Unregistered(BaseModel):
        """First-party pydantic-VO, отсутствующий в allowlist."""

        x: int = 1

    ckpt = _checkpointer()
    blob = ckpt.serde.dumps_typed((_Unregistered(x=5),))  # dump всегда успешен
    (value,) = ckpt.serde.loads_typed(blob)
    assert not isinstance(value, _Unregistered)
    assert value == {"x": 5}  # сырой dict, не VO


def test_unserializable_object_rejected_on_dump() -> None:
    # НЕ про allowlist (ревью S27 I1): произвольный класс без model_dump/_asdict
    # отвергается движком ormsgpack на dump в любом режиме
    import pytest as _pytest

    ckpt = _checkpointer()
    with _pytest.raises(TypeError):
        ckpt.serde.dumps_typed((_Foreign(),))


def test_join_plan_edge_guard_fields_roundtrip_and_legacy() -> None:
    """feat-023 (ловушка 4 плана S32): guard-поля JoinPlanEdge в чекпойнте.

    join_plan в state живёт model_dump()-dict (S27): новые поля — bool/str,
    базовые типы msgpack (allowlist сериализатора не расширяется); старый
    чекпойнт без полей валидируется дефолтами (fanout_guard=False)."""
    from text_to_sql_agent.domain.join_plan import JoinPlanEdge

    edge = JoinPlanEdge(
        rel_id="e_orders_items",
        from_table="orders",
        to_table="order_items",
        from_columns=("order_id",),
        to_columns=("order_id",),
        join_type="inner",
        fanout_guard=True,
        fanout_one_side="orders",
    )
    ckpt = _checkpointer()
    blob = ckpt.serde.dumps_typed((edge.model_dump(),))
    (raw,) = ckpt.serde.loads_typed(blob)
    assert JoinPlanEdge.model_validate(raw) == edge

    legacy_payload = {k: v for k, v in raw.items() if k not in ("fanout_guard", "fanout_one_side")}
    legacy = JoinPlanEdge.model_validate(legacy_payload)
    assert legacy.fanout_guard is False
    assert legacy.fanout_one_side == ""
