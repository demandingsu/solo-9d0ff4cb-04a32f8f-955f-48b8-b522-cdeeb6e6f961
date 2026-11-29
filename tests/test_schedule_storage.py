"""通道表持久化：重启后仍在、旧库自动补列、失败不落库。"""

from __future__ import annotations

import sqlite3

import pytest

from app import domain
from app.schedule_storage import ScheduleStore
from app.scheduling import CueSetting, ScheduleInfeasible


def seed(store: ScheduleStore) -> str:
    scene = store.create_scene(
        title="通道持久化",
        max_skip=1,
        lines=[
            domain.ScriptLine("甲", "一。", "开门"),
            domain.ScriptLine("乙", "二。", "雨声"),
            domain.ScriptLine("甲", "三。"),
            domain.ScriptLine("乙", "四。"),
        ],
    )
    return scene.id


def settings() -> list[CueSetting]:
    return [CueSetting(1, stop_line=2), CueSetting(2, stop_at_scene_end=True)]


def test_schedule_survives_engine_restart(tmp_path):
    url = f"sqlite:///{tmp_path / 'nested' / 'schedule.db'}"
    (tmp_path / "nested").mkdir()
    first = ScheduleStore(url)
    sid = seed(first)
    plan = first.create_schedule(sid, 2, settings())
    assert plan is not None
    first.engine.dispose()

    second = ScheduleStore(url)
    record = second.get_schedule(sid)
    assert record is not None
    assert record["version"] == 1
    assert record["channel_count"] == 2
    assert [item["cue_no"] for item in record["assignments"]] == [1, 2]
    assert second.active_schedule_version(sid) == 1


def test_failed_reschedule_does_not_write(tmp_path):
    store = ScheduleStore(f"sqlite:///{tmp_path / 's.db'}")
    sid = seed(store)
    store.create_schedule(sid, 2, settings())
    before = store.get_schedule(sid)

    with pytest.raises(ScheduleInfeasible):
        store.create_schedule(
            sid,
            1,
            [CueSetting(1, stop_line=4), CueSetting(2, stop_line=4)],
        )
    assert store.get_schedule(sid) == before
    assert store.active_schedule_version(sid) == 1
    assert len(store.list_schedule_versions(sid)) == 1


def test_old_database_without_schedule_column_is_upgraded(tmp_path):
    db_path = tmp_path / "old.db"
    # 模拟上一个版本建的库：scenes 表没有 active_schedule_version 列。
    connection = sqlite3.connect(db_path)
    connection.executescript(
        """
        CREATE TABLE scenes (
            id VARCHAR(36) PRIMARY KEY,
            title VARCHAR(200) NOT NULL,
            max_skip INTEGER NOT NULL,
            lines JSON NOT NULL,
            possible_positions JSON NOT NULL,
            next_cue_index INTEGER NOT NULL,
            created_at VARCHAR(40) NOT NULL
        );
        CREATE TABLE notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scene_id VARCHAR(36) NOT NULL,
            seq INTEGER NOT NULL,
            character VARCHAR(200) NOT NULL,
            text VARCHAR(2000) NOT NULL,
            matched_positions JSON NOT NULL,
            recorded_at VARCHAR(40) NOT NULL
        );
        """
    )
    connection.commit()
    connection.close()

    store = ScheduleStore(f"sqlite:///{db_path}")
    sid = seed(store)
    plan = store.create_schedule(sid, 2, settings())
    assert plan is not None
    assert store.active_schedule_version(sid) == 1


def test_schedules_are_removed_with_scene(tmp_path):
    store = ScheduleStore(f"sqlite:///{tmp_path / 's.db'}")
    sid = seed(store)
    store.create_schedule(sid, 2, settings())
    assert store.delete_scene(sid) is True
    with pytest.raises(KeyError):
        store.get_schedule(sid)
