"""播放通道表的持久化。

通道表按场次保存为带版本号的整表快照：每次排成功就追加一个版本，
``scenes.active_schedule_version`` 指向当前生效的那一张。排不下时一行都
不写，因此上一张表始终可查。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import (
    JSON,
    ForeignKey,
    Integer,
    String,
    delete,
    select,
)
from sqlalchemy.orm import Mapped, mapped_column

from .domain import ScriptLine
from .scheduling import (
    CueSetting,
    SchedulePlan,
    build_schedule,
)
from .storage import Base, NoteRow, SceneRow, Store, utcnow


class ScheduleRow(Base):
    __tablename__ = "schedules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("scenes.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    channel_count: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[str] = mapped_column(String(40))
    settings: Mapped[list] = mapped_column(JSON)
    assignments: Mapped[list] = mapped_column(JSON)
    changed_cue_nos: Mapped[list] = mapped_column(JSON)
    peak_concurrency: Mapped[int] = mapped_column(Integer)
    peak_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    peak_cue_nos: Mapped[list] = mapped_column(JSON)


def _row_to_schedule(row: ScheduleRow) -> dict[str, Any]:
    return {
        "version": row.version,
        "channel_count": row.channel_count,
        "created_at": row.created_at,
        "settings": list(row.settings),
        "assignments": list(row.assignments),
        "changed_cue_nos": list(row.changed_cue_nos),
        "peak_concurrency": row.peak_concurrency,
        "peak_line": row.peak_line,
        "peak_cue_nos": list(row.peak_cue_nos),
    }


class ScheduleStore(Store):
    """在听记存储之上增加播放通道表。"""

    def __init__(self, url: str) -> None:
        super().__init__(url)
        # Store.__init__ 已经 create_all；新建的表需要补建一次。
        Base.metadata.create_all(self.engine)

    def delete_scene(self, scene_id: str) -> bool:
        with self._lock, self._sessions() as session:
            row = session.get(SceneRow, scene_id)
            if row is None:
                return False
            session.execute(
                delete(ScheduleRow).where(ScheduleRow.scene_id == scene_id)
            )
            session.execute(delete(NoteRow).where(NoteRow.scene_id == scene_id))
            session.delete(row)
            session.commit()
            return True

    def _latest_row(self, session, scene_id: str) -> ScheduleRow | None:  # noqa: ANN001
        return session.scalars(
            select(ScheduleRow)
            .where(ScheduleRow.scene_id == scene_id)
            .order_by(ScheduleRow.version.desc())
            .limit(1)
        ).first()

    def active_schedule_version(self, scene_id: str) -> int | None:
        with self._lock, self._sessions() as session:
            row = session.get(SceneRow, scene_id)
            return row.active_schedule_version if row is not None else None

    def get_schedule(self, scene_id: str) -> dict[str, Any] | None:
        """当前生效的通道表；没有排过返回 ``None``。"""

        with self._lock, self._sessions() as session:
            if session.get(SceneRow, scene_id) is None:
                raise KeyError(scene_id)
            row = self._latest_row(session, scene_id)
            return _row_to_schedule(row) if row is not None else None

    def list_schedule_versions(self, scene_id: str) -> list[dict[str, Any]] | None:
        """按版本倒序列出历史通道表。"""

        with self._lock, self._sessions() as session:
            if session.get(SceneRow, scene_id) is None:
                return None
            rows = session.scalars(
                select(ScheduleRow)
                .where(ScheduleRow.scene_id == scene_id)
                .order_by(ScheduleRow.version.desc())
            ).all()
            return [_row_to_schedule(row) for row in rows]

    def get_schedule_version(
        self, scene_id: str, version: int
    ) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            if session.get(SceneRow, scene_id) is None:
                raise KeyError(scene_id)
            row = session.scalars(
                select(ScheduleRow).where(
                    ScheduleRow.scene_id == scene_id,
                    ScheduleRow.version == version,
                )
            ).first()
            return _row_to_schedule(row) if row is not None else None

    def create_schedule(
        self,
        scene_id: str,
        channel_count: int,
        settings: list[CueSetting],
    ) -> SchedulePlan | None:
        """排一张新表并保存为下一版本。

        场次不存在返回 ``None``；校验失败或排不下时异常在任何写入之前
        抛出，上一张表原样保留。
        """

        with self._lock, self._sessions() as session:
            scene_row = session.get(SceneRow, scene_id)
            if scene_row is None:
                return None
            lines = [
                ScriptLine(
                    character=item["character"],
                    text=item["text"],
                    cue=item.get("cue"),
                )
                for item in scene_row.lines
            ]
            previous_row = self._latest_row(session, scene_id)
            previous_channels = (
                {
                    item["cue_no"]: item["channel"]
                    for item in previous_row.assignments
                }
                if previous_row is not None
                else None
            )
            plan = build_schedule(
                lines,
                channel_count,
                settings,
                previous_channels=previous_channels,
            )

            version = (previous_row.version if previous_row is not None else 0) + 1
            session.add(
                ScheduleRow(
                    scene_id=scene_id,
                    version=version,
                    channel_count=channel_count,
                    created_at=utcnow(),
                    settings=[
                        {
                            "cue_no": item.cue_no,
                            "stop_line": item.stop_line,
                            "stop_at_scene_end": item.stop_at_scene_end,
                            "fixed_channel": item.fixed_channel,
                        }
                        for item in settings
                    ],
                    assignments=[
                        {
                            "cue_no": item.cue_no,
                            "label": item.label,
                            "start_line": item.start_line,
                            "stop_line": item.stop_line,
                            "stop_kind": item.stop_kind,
                            "fixed_channel": item.fixed_channel,
                            "channel": item.channel,
                            "previous_channel": item.previous_channel,
                            "changed": item.changed,
                        }
                        for item in plan.assignments
                    ],
                    changed_cue_nos=list(plan.changed_cue_nos),
                    peak_concurrency=plan.peak_concurrency,
                    peak_line=plan.peak_line,
                    peak_cue_nos=list(plan.peak_cue_nos),
                )
            )
            scene_row.active_schedule_version = version
            session.commit()
            return plan
