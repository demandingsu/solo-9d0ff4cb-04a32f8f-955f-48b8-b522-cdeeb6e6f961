"""播放通道排布的核心算法测试。"""

from __future__ import annotations

import pytest

from app.domain import ScriptLine
from app.scheduling import (
    CueSetting,
    ScheduleInfeasible,
    ScheduleInvalid,
    build_schedule,
)


def lines_with_cues(*cues: str, filler: int = 0) -> list[ScriptLine]:
    lines = [
        ScriptLine("甲", f"第{index}句", cue or None)
        for index, cue in enumerate(cues)
    ]
    for extra in range(filler):
        lines.append(ScriptLine("甲", f"补{extra}句"))
    return lines


def settings(*channels: int | None, stop: int | None = None) -> list[CueSetting]:
    return [
        CueSetting(cue_no=index + 1, stop_line=stop, fixed_channel=channel)
        for index, channel in enumerate(channels)
    ]


def test_single_cue_plays_from_its_line_until_stop():
    lines = lines_with_cues("A", "", "")
    plan = build_schedule(lines, 1, [CueSetting(1, stop_line=2)])
    cue = plan.assignments[0]
    assert (cue.start_line, cue.stop_line, cue.channel) == (0, 2, 1)
    assert plan.changed_cue_nos == ()
    assert plan.peak_concurrency == 1


def test_same_line_stop_then_start_shares_one_channel():
    # 口令 1 挂行 0，放到行 2 之前；口令 2 挂行 2。收声行 == 起播行，可同路。
    lines = lines_with_cues("A", "", "B")
    plan = build_schedule(
        lines,
        1,
        [CueSetting(1, stop_line=2), CueSetting(2, stop_line=3)],
    )
    assert [(c.cue_no, c.channel) for c in plan.assignments] == [(1, 1), (2, 1)]
    assert plan.peak_concurrency == 1


def test_stop_must_be_after_start():
    lines = lines_with_cues("", "A")
    with pytest.raises(ScheduleInvalid) as exc:
        build_schedule(lines, 1, [CueSetting(1, stop_line=1)])
    assert exc.value.code == "stop_not_after_start"


def test_stop_out_of_range():
    lines = lines_with_cues("A", "")
    with pytest.raises(ScheduleInvalid) as exc:
        build_schedule(lines, 1, [CueSetting(1, stop_line=3)])
    assert exc.value.code == "stop_out_of_range"


def test_scene_end_flag_and_explicit_line_are_exclusive():
    lines = lines_with_cues("A", "")
    with pytest.raises(ScheduleInvalid) as exc:
        build_schedule(
            lines,
            1,
            [CueSetting(1, stop_line=2, stop_at_scene_end=True)],
        )
    assert exc.value.code == "ambiguous_stop"

    plan = build_schedule(
        lines, 1, [CueSetting(1, stop_at_scene_end=True)]
    )
    assert plan.assignments[0].stop_line == 2
    assert plan.assignments[0].stop_kind == "scene_end"


def test_missing_and_unknown_cues_are_rejected():
    lines = lines_with_cues("A", "B")
    with pytest.raises(ScheduleInvalid) as exc:
        build_schedule(lines, 1, [CueSetting(1, stop_line=1)])
    assert exc.value.code == "cue_coverage_mismatch"
    assert exc.value.details["missing_cue_nos"] == [2]

    with pytest.raises(ScheduleInvalid) as exc:
        build_schedule(
            lines,
            1,
            [CueSetting(1, stop_line=1), CueSetting(2, stop_line=2), CueSetting(3, stop_line=2)],
        )
    assert exc.value.details["unknown_cue_nos"] == [3]


def test_duplicate_cue_settings_are_rejected():
    lines = lines_with_cues("A")
    with pytest.raises(ScheduleInvalid) as exc:
        build_schedule(
            lines,
            1,
            [CueSetting(1, stop_line=1), CueSetting(1, stop_line=1)],
        )
    assert exc.value.code == "duplicate_cue"


def test_channel_count_is_bounded():
    lines = lines_with_cues("A")
    for bad in (0, 5):
        with pytest.raises(ScheduleInvalid) as exc:
            build_schedule(lines, bad, [CueSetting(1, stop_line=1)])
        assert exc.value.code == "invalid_channel_count"


def test_overlap_beyond_capacity_is_infeasible_with_peak_info():
    lines = lines_with_cues("A", "B", filler=2)
    with pytest.raises(ScheduleInfeasible) as exc:
        build_schedule(
            lines,
            1,
            [CueSetting(1, stop_line=4), CueSetting(2, stop_line=4)],
        )
    assert exc.value.code == "channel_capacity"
    assert exc.value.details["peak_concurrency"] == 2
    assert exc.value.details["peak_line"] == 1
    assert exc.value.details["peak_cue_nos"] == [1, 2]


def test_fixed_channels_can_force_extra_channels():
    lines = lines_with_cues("A", "B", filler=2)
    plan = build_schedule(
        lines,
        2,
        [
            CueSetting(1, stop_line=4, fixed_channel=1),
            CueSetting(2, stop_line=4, fixed_channel=2),
        ],
    )
    assert [(c.cue_no, c.channel) for c in plan.assignments] == [(1, 1), (2, 2)]

    with pytest.raises(ScheduleInfeasible) as exc:
        build_schedule(
            lines,
            2,
            [
                CueSetting(1, stop_line=4, fixed_channel=1),
                CueSetting(2, stop_line=4, fixed_channel=1),
            ],
        )
    assert exc.value.code == "fixed_channel_conflict"
    conflict = exc.value.details["fixed_channel_conflicts"][0]
    assert (conflict["cue_no"], conflict["other_cue_no"]) == (1, 2)


def test_fixed_channel_above_requested_count_is_invalid():
    lines = lines_with_cues("A")
    with pytest.raises(ScheduleInvalid) as exc:
        build_schedule(
            lines, 2, [CueSetting(1, stop_line=1, fixed_channel=3)]
        )
    assert exc.value.code == "fixed_channel_out_of_range"


def test_same_cue_no_is_never_double_booked_on_one_channel():
    lines = lines_with_cues("A", "", "B", "", "")
    plan = build_schedule(
        lines,
        4,
        [CueSetting(1, stop_line=3), CueSetting(2, stop_line=5)],
    )
    assert plan.peak_concurrency == 2
    assert {c.channel for c in plan.assignments} == {1, 2}


def test_previous_table_is_kept_when_still_valid():
    lines = lines_with_cues("A", "B", "C", filler=2)
    first = build_schedule(
        lines,
        3,
        [
            CueSetting(1, stop_line=1),
            CueSetting(2, stop_line=2),
            CueSetting(3, stop_line=3),
        ],
    )
    previous = {c.cue_no: c.channel for c in first.assignments}
    assert previous == {1: 1, 2: 1, 3: 1}

    second = build_schedule(
        lines,
        3,
        [
            CueSetting(1, stop_line=1),
            CueSetting(2, stop_line=3),
            CueSetting(3, stop_line=3),
        ],
        previous_channels=previous,
    )
    # 只能保住两条；换通道的口令恰好 1 条。
    assert second.changed_cue_count == 1
    channels = {c.cue_no: c.channel for c in second.assignments}
    assert len(set(channels.values())) == 2


def test_minimal_change_prefers_keeping_every_cue_when_possible():
    lines = lines_with_cues("A", "B", "C", "D", filler=3)
    settings_now = [
        CueSetting(1, stop_line=4),
        CueSetting(2, stop_line=5),
        CueSetting(3, stop_line=6),
        CueSetting(4, stop_line=7),
    ]
    previous = {1: 4, 2: 2, 3: 3, 4: 1}
    plan = build_schedule(lines, 4, settings_now, previous_channels=previous)
    assert plan.changed_cue_nos == ()
    assert {c.cue_no: c.channel for c in plan.assignments} == previous


def test_change_count_is_minimal_not_just_first_fit():
    # 0 A, 1 D, 2 B, 4 C；A 播到 2，D 播到 5，B 播到 4，C 播到 6。
    # 上表把 1 放在通道 2、其余放在通道 1：A 播到 2 后 B 才起播，1 与 B/C/D
    # 都能同路，因此这张上表可行，最少换通道数应为 0。
    lines = [
        ScriptLine("甲", "第0句", "A"),
        ScriptLine("甲", "第1句", "D"),
        ScriptLine("甲", "第2句", "B"),
        ScriptLine("甲", "第3句"),
        ScriptLine("甲", "第4句", "C"),
        ScriptLine("甲", "第5句"),
        ScriptLine("甲", "第6句"),
    ]
    previous = {1: 2, 2: 1, 3: 2, 4: 2}
    plan = build_schedule(
        lines,
        2,
        [
            CueSetting(1, stop_line=2),
            CueSetting(2, stop_line=5),
            CueSetting(3, stop_line=4),
            CueSetting(4, stop_line=6),
        ],
        previous_channels=previous,
    )
    channels = {c.cue_no: c.channel for c in plan.assignments}
    # 上表本身可行：D 独占一路，A/B/C 依次在同一路的行 2、4 交接。
    # 因此最少换通道数必然是 0，实际排法可以重编号。
    assert plan.changed_cue_count == 0
    assert channels[2] != channels[3]
    assert channels[2] != channels[4]
    assert channels[1] != channels[2]

    # 换成另一张同样可行的上表，也应保持 0 换通道。
    other = {1: 1, 2: 2, 3: 1, 4: 1}
    plan2 = build_schedule(
        lines,
        2,
        [
            CueSetting(1, stop_line=2),
            CueSetting(2, stop_line=5),
            CueSetting(3, stop_line=4),
            CueSetting(4, stop_line=6),
        ],
        previous_channels=other,
    )
    assert plan2.changed_cue_count == 0


def test_reassignment_is_forced_only_when_previous_no_longer_fits():
    # 上表 3 条依次在通道 1；新收声行让 B 越过 C 的起播，同路不再可行。
    lines = lines_with_cues("A", "B", "C", filler=2)
    previous = {1: 1, 2: 1, 3: 1}
    plan = build_schedule(
        lines,
        2,
        [
            CueSetting(1, stop_line=1),
            CueSetting(2, stop_line=5),
            CueSetting(3, stop_line=5),
        ],
        previous_channels=previous,
    )
    channels = {c.cue_no: c.channel for c in plan.assignments}
    # B 与 C 重叠，必须分开；A 与 B 可在行 1 交接，因此只换一条即可。
    assert channels[2] != channels[3]
    assert plan.changed_cue_count == 1
    by_channel = {}
    for cue in plan.assignments:
        by_channel.setdefault(cue.channel, []).append(cue)
    for group in by_channel.values():
        group.sort(key=lambda cue: cue.start_line)
        for earlier, later in zip(group, group[1:]):
            assert earlier.stop_line <= later.start_line

    by_channel = {}
    for cue in plan.assignments:
        by_channel.setdefault(cue.channel, []).append(cue)
    for group in by_channel.values():
        group.sort(key=lambda cue: cue.start_line)
        for earlier, later in zip(group, group[1:]):
            assert earlier.stop_line <= later.start_line


def test_empty_cue_list_is_rejected():
    lines = lines_with_cues("", "")
    with pytest.raises(ScheduleInvalid) as exc:
        build_schedule(lines, 1, [])
    assert exc.value.code == "no_cues_in_scene"


def test_six_overlapping_cues_need_more_than_four_channels():
    lines = lines_with_cues("A", "B", "C", "D", "E", "F")
    with pytest.raises(ScheduleInfeasible) as exc:
        build_schedule(
            lines,
            4,
            [CueSetting(no, stop_line=6) for no in range(1, 7)],
        )
    assert exc.value.code == "channel_capacity"
    assert exc.value.details["peak_concurrency"] == 6
