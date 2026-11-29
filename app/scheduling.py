"""播放通道排布。

每条口令在剧本上占一段播放区间：从所挂的台词行起播，到音效师填的收声行
停止。区间按半开区间 ``[start_line, stop_line)`` 处理，因此上一条口令的
收声行可以与下一条口令的起播行相同：同一行先收声、再起播，两段声音不
重叠。``stop_line == 行数`` 表示一直播到散场。

排布只做一件事：在 ``1~4`` 路通道里给每条口令选一路，使同一路上任意两段
区间不重叠；已接好线的口令只能落在指定通道。若上一张通道表存在，所有
可行排法中优先选"需要换通道的口令数最少"的那张。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .domain import ScriptLine, build_cues

MAX_CHANNELS = 4


class ScheduleInvalid(ValueError):
    """排通道请求本身不合法（缺口令、收声行越界等）；不修改任何表。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "invalid_schedule_request",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.details = dict(details or {})
        super().__init__(message)


class ScheduleInfeasible(ValueError):
    """在给定通道数、收声行和固定通道下无解；上一张通道表保持不变。"""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        details: Mapping[str, Any] | None = None,
        previous_version: int | None = None,
    ) -> None:
        self.code = code
        self.details = dict(details or {})
        self.previous_version = previous_version
        super().__init__(message)


@dataclass(frozen=True)
class CueSetting:
    """音效师为一条口令填的排布参数。"""

    cue_no: int
    stop_line: int | None = None
    stop_at_scene_end: bool = False
    fixed_channel: int | None = None

    def as_details(self) -> dict[str, Any]:
        return {
            "cue_no": self.cue_no,
            "stop_line": self.stop_line,
            "stop_at_scene_end": self.stop_at_scene_end,
            "fixed_channel": self.fixed_channel,
        }


@dataclass(frozen=True)
class CueSpec:
    """校验收声行之后、参与排布的口令区间。"""

    cue_no: int
    label: str
    start_line: int
    stop_line: int
    stop_kind: str  # "line" | "scene_end"
    fixed_channel: int | None


@dataclass(frozen=True)
class ScheduledCue:
    cue_no: int
    label: str
    start_line: int
    stop_line: int
    stop_kind: str
    fixed_channel: int | None
    channel: int
    previous_channel: int | None
    changed: bool


@dataclass(frozen=True)
class SchedulePlan:
    channel_count: int
    assignments: tuple[ScheduledCue, ...]
    changed_cue_nos: tuple[int, ...]
    peak_concurrency: int
    peak_line: int | None
    peak_cue_nos: tuple[int, ...] = field(default_factory=tuple)

    @property
    def changed_cue_count(self) -> int:
        return len(self.changed_cue_nos)


# -- 校验 -----------------------------------------------------------------


def _build_specs(
    lines: Sequence[ScriptLine],
    channel_count: int,
    settings: Sequence[CueSetting],
) -> list[CueSpec]:
    if not 1 <= channel_count <= MAX_CHANNELS:
        raise ScheduleInvalid(
            f"通道数必须在 1~{MAX_CHANNELS} 之间",
            code="invalid_channel_count",
            details={"channel_count": channel_count},
        )

    cues = build_cues(lines)
    if not cues:
        raise ScheduleInvalid(
            "本场剧本没有口令，没有可排的播放通道表",
            code="no_cues_in_scene",
        )
    by_no = {cue.cue_no: cue for cue in cues}
    seen: dict[int, CueSetting] = {}
    duplicates: list[int] = []
    for setting in settings:
        if setting.cue_no in seen:
            duplicates.append(setting.cue_no)
        else:
            seen[setting.cue_no] = setting
    if duplicates:
        raise ScheduleInvalid(
            "同一条口令不能在一次请求里填两次",
            code="duplicate_cue",
            details={"cue_nos": sorted(set(duplicates))},
        )

    unknown = sorted(set(seen) - set(by_no))
    missing = sorted(set(by_no) - set(seen))
    if unknown or missing:
        parts: list[str] = []
        if missing:
            parts.append(f"缺少口令 {missing} 的收声行")
        if unknown:
            parts.append(f"场次里没有口令 {unknown}")
        raise ScheduleInvalid(
            "；".join(parts) + "；每条口令都必须且只能填一次",
            code="cue_coverage_mismatch",
            details={"missing_cue_nos": missing, "unknown_cue_nos": unknown},
        )

    line_count = len(lines)
    specs: list[CueSpec] = []
    for cue in cues:
        setting = seen[cue.cue_no]
        if setting.stop_at_scene_end and setting.stop_line is not None:
            raise ScheduleInvalid(
                f"口令 {cue.cue_no} 同时填了收声行和散场，只能二选一",
                code="ambiguous_stop",
                details={"cue_no": cue.cue_no, **setting.as_details()},
            )
        if not setting.stop_at_scene_end and setting.stop_line is None:
            raise ScheduleInvalid(
                f"口令 {cue.cue_no} 既没有收声行，也没有选散场",
                code="missing_stop",
                details={"cue_no": cue.cue_no},
            )

        if setting.stop_at_scene_end:
            stop_line = line_count
        else:
            assert setting.stop_line is not None
            stop_line = setting.stop_line

        if stop_line <= cue.line_index:
            raise ScheduleInvalid(
                f"口令 {cue.cue_no} 的收声行 {stop_line} 必须在起播行 "
                f"{cue.line_index} 之后；若只想播完这句就收，请填 "
                f"{cue.line_index + 1}",
                code="stop_not_after_start",
                details={
                    "cue_no": cue.cue_no,
                    "start_line": cue.line_index,
                    "stop_line": stop_line,
                },
            )
        if stop_line > line_count:
            raise ScheduleInvalid(
                f"口令 {cue.cue_no} 的收声行 {stop_line} 超出本场剧本"
                f"（共 {line_count} 行，收声行最大为 {line_count}）",
                code="stop_out_of_range",
                details={
                    "cue_no": cue.cue_no,
                    "line_count": line_count,
                    "stop_line": stop_line,
                },
            )

        fixed_channel = setting.fixed_channel
        if fixed_channel is not None and fixed_channel > channel_count:
            raise ScheduleInvalid(
                f"口令 {cue.cue_no} 已接在通道 {fixed_channel}，但本场只开 "
                f"{channel_count} 路通道",
                code="fixed_channel_out_of_range",
                details={
                    "cue_no": cue.cue_no,
                    "fixed_channel": fixed_channel,
                    "channel_count": channel_count,
                },
            )

        specs.append(
            CueSpec(
                cue_no=cue.cue_no,
                label=cue.label,
                start_line=cue.line_index,
                stop_line=stop_line,
                stop_kind=(
                    "scene_end" if stop_line == line_count else "line"
                ),
                fixed_channel=fixed_channel,
            )
        )
    return specs


# -- 诊断 -----------------------------------------------------------------


def _peak_concurrency(
    specs: Sequence[CueSpec],
) -> tuple[int, int | None, tuple[int, ...]]:
    """最拥挤时同时播放的口令数及一个见证位置。"""

    events: list[tuple[int, int, int]] = []
    for index, spec in enumerate(specs):
        events.append((spec.start_line, 1, index))
        events.append((spec.stop_line, -1, index))
    # 同一行上先处理收声，再处理起播：允许"先收声再起播"。
    events.sort(key=lambda item: (item[0], item[1]))

    active: set[int] = set()
    best = 0
    best_line: int | None = None
    best_nos: tuple[int, ...] = ()
    for line, delta, index in events:
        if delta == -1:
            active.discard(index)
        else:
            active.add(index)
            if len(active) > best:
                best = len(active)
                best_line = line
                best_nos = tuple(
                    sorted(specs[item].cue_no for item in active)
                )
    return best, best_line, best_nos


def _fixed_cue_summary(
    specs: Sequence[CueSpec], limit: int = 50
) -> list[dict[str, Any]]:
    fixed = [spec for spec in specs if spec.fixed_channel is not None]
    return [
        {
            "cue_no": spec.cue_no,
            "label": spec.label,
            "channel": spec.fixed_channel,
            "start_line": spec.start_line,
            "stop_line": spec.stop_line,
        }
        for spec in fixed[:limit]
    ]


def _fixed_channel_conflicts(
    specs: Sequence[CueSpec], limit: int = 20
) -> list[dict[str, Any]]:
    groups: dict[int, list[CueSpec]] = {}
    for spec in specs:
        if spec.fixed_channel is not None:
            groups.setdefault(spec.fixed_channel, []).append(spec)

    conflicts: list[dict[str, Any]] = []
    for channel, group in sorted(groups.items()):
        group = sorted(
            group, key=lambda s: (s.start_line, s.stop_line, s.cue_no)
        )
        for earlier_index, earlier in enumerate(group):
            for later in group[earlier_index + 1 :]:
                if later.start_line >= earlier.stop_line:
                    break
                conflicts.append(
                    {
                        "channel": channel,
                        "cue_no": earlier.cue_no,
                        "label": earlier.label,
                        "start_line": earlier.start_line,
                        "stop_line": earlier.stop_line,
                        "other_cue_no": later.cue_no,
                        "other_label": later.label,
                        "other_start_line": later.start_line,
                        "other_stop_line": later.stop_line,
                    }
                )
                if len(conflicts) >= limit:
                    return conflicts
    return conflicts


# -- 求解 -----------------------------------------------------------------


def _solve_colors(
    specs: Sequence[CueSpec],
    channel_count: int,
    previous_channels: Mapping[int, int] | None,
) -> list[int] | None:
    """给每条口令选一路通道；无解返回 ``None``。

    按起播行扫描。同一时刻还在播的口令必然各占一路，因此 DP 的每个状态
    只是"当前活跃口令分别在哪一路"；通道数最多 4，状态数最多 ``4! = 24``。
    代价是（需要换通道的口令数，通道号之和），先保证换通道最少，再用
    通道号之和做稳定的次级排序。
    """

    order = sorted(
        range(len(specs)),
        key=lambda index: (
            specs[index].start_line,
            specs[index].stop_line,
            specs[index].cue_no,
        ),
    )
    free_state = (-1,) * channel_count
    # state -> (换通道数, 通道号之和)
    costs: dict[tuple[int, ...], tuple[int, int]] = {free_state: (0, 0)}
    # 每一步 state -> (上一步 state, 本步选的通道下标)
    parents: list[dict[tuple[int, ...], tuple[tuple[int, ...], int]]] = []

    for spec_index in order:
        spec = specs[spec_index]
        next_costs: dict[tuple[int, ...], tuple[int, int]] = {}
        next_parents: dict[
            tuple[int, ...], tuple[tuple[int, ...], int]
        ] = {}

        for state, (changes, channel_sum) in costs.items():
            cleared = list(state)
            for channel_index, occupant in enumerate(cleared):
                if (
                    occupant != -1
                    and specs[occupant].stop_line <= spec.start_line
                ):
                    cleared[channel_index] = -1
            cleared_state = tuple(cleared)

            if spec.fixed_channel is not None:
                allowed = [spec.fixed_channel - 1]
            else:
                allowed = [
                    channel_index
                    for channel_index, occupant in enumerate(cleared_state)
                    if occupant == -1
                ]

            for channel_index in allowed:
                if cleared_state[channel_index] != -1:
                    continue
                new_state = list(cleared_state)
                new_state[channel_index] = spec_index
                new_state_tuple = tuple(new_state)

                previous_channel = (
                    previous_channels.get(spec.cue_no)
                    if previous_channels is not None
                    else None
                )
                channel = channel_index + 1
                change = (
                    1
                    if previous_channel is not None
                    and previous_channel != channel
                    else 0
                )
                new_cost = (changes + change, channel_sum + channel)
                if (
                    new_state_tuple not in next_costs
                    or new_cost < next_costs[new_state_tuple]
                ):
                    next_costs[new_state_tuple] = new_cost
                    # 父状态保留"清理之前"的样子，便于回溯每一步的选择。
                    next_parents[new_state_tuple] = (state, channel_index)

        if not next_costs:
            return None
        parents.append(next_parents)
        costs = next_costs

    if not costs:
        return []

    best_state = min(costs, key=lambda state: (costs[state], state))
    assignment = [0] * len(specs)
    state = best_state
    for step in range(len(order) - 1, -1, -1):
        parent_state, channel_index = parents[step][state]
        assignment[order[step]] = channel_index + 1
        state = parent_state
    return assignment


def build_schedule(
    lines: Sequence[ScriptLine],
    channel_count: int,
    settings: Sequence[CueSetting],
    previous_channels: Mapping[int, int] | None = None,
) -> SchedulePlan:
    """校验并排出一张完整的播放通道表。

    请求不合法抛 :class:`ScheduleInvalid`；有校验通过但排不下时抛
    :class:`ScheduleInfeasible`，并附上最拥挤位置、固定通道冲突等诊断。
    两种情况都不会改动上一张表。
    """

    specs = _build_specs(lines, channel_count, settings)
    peak, peak_line, peak_nos = _peak_concurrency(specs)

    assignment = _solve_colors(specs, channel_count, previous_channels)
    if assignment is None:
        conflicts = _fixed_channel_conflicts(specs)
        details: dict[str, Any] = {
            "channel_count": channel_count,
            "cue_count": len(specs),
            "peak_concurrency": peak,
            "peak_line": peak_line,
            "peak_cue_nos": list(peak_nos),
            "fixed_cues": _fixed_cue_summary(specs),
            "fixed_channel_conflicts": conflicts,
        }

        if peak > channel_count:
            raise ScheduleInfeasible(
                f"第 {peak_line} 行同时有 {peak} 条口令在播"
                f"（口令 {list(peak_nos)}），超过本场 {channel_count} 路"
                "通道；请调整收声行或增加通道",
                code="channel_capacity",
                details=details,
            )
        if conflicts:
            first = conflicts[0]
            raise ScheduleInfeasible(
                f"口令 {first['cue_no']} 和 {first['other_cue_no']} 都固定在"
                f"通道 {first['channel']}，但播放区间重叠；固定通道的接线"
                "无法同时满足",
                code="fixed_channel_conflict",
                details=details,
            )
        raise ScheduleInfeasible(
            f"在 {channel_count} 路通道和既有固定通道约束下没有不重叠的"
            "排法；请调整收声行、增加通道，或解开相关口令的固定通道",
            code="no_valid_assignment",
            details=details,
        )

    scheduled = tuple(
        ScheduledCue(
            cue_no=spec.cue_no,
            label=spec.label,
            start_line=spec.start_line,
            stop_line=spec.stop_line,
            stop_kind=spec.stop_kind,
            fixed_channel=spec.fixed_channel,
            channel=assignment[index],
            previous_channel=(
                previous_channels.get(spec.cue_no)
                if previous_channels is not None
                else None
            ),
            changed=(
                previous_channels is not None
                and spec.cue_no in previous_channels
                and previous_channels[spec.cue_no] != assignment[index]
            ),
        )
        for index, spec in enumerate(specs)
    )
    changed_cue_nos = tuple(
        item.cue_no for item in scheduled if item.changed
    )
    return SchedulePlan(
        channel_count=channel_count,
        assignments=scheduled,
        changed_cue_nos=changed_cue_nos,
        peak_concurrency=peak,
        peak_line=peak_line,
        peak_cue_nos=peak_nos,
    )
