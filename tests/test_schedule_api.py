"""播放通道表的 HTTP 测试：排表、重排、无解与旧表可查。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


def make_scene(client: TestClient, lines: list[dict], **overrides) -> dict:
    payload = {"title": "通道测试场", "max_skip": 1, "lines": lines, **overrides}
    response = client.post("/scenes", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture()
def client():
    app = create_app("sqlite://")
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def scene(client):
    """六行、四条口令：

    0 A(cue1) 1 B(cue2) 2 C 3 D(cue3) 4 E 5 F(cue4)
    """

    return make_scene(
        client,
        [
            {"character": "甲", "text": "第0句", "cue": "开门"},
            {"character": "甲", "text": "第1句", "cue": "雨声"},
            {"character": "甲", "text": "第2句"},
            {"character": "甲", "text": "第3句", "cue": "雷声"},
            {"character": "甲", "text": "第4句"},
            {"character": "甲", "text": "第5句", "cue": "钟声"},
        ],
    )


def schedule(client: TestClient, scene_id: str, payload: dict):
    return client.post(f"/scenes/{scene_id}/schedule", json=payload)


def test_first_schedule_covers_every_cue_and_saves(client, scene):
    sid = scene["id"]
    response = schedule(
        client,
        sid,
        {
            "channel_count": 2,
            "cues": [
                {"cue_no": 1, "stop_line": 1},
                {"cue_no": 2, "stop_line": 3},
                {"cue_no": 3, "stop_line": 5},
                {"cue_no": 4, "stop_at_scene_end": True},
            ],
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["version"] == 1
    assert body["channel_count"] == 2
    assert body["line_count"] == 6
    assert body["cue_count"] == 4
    assert body["changed_cue_nos"] == []
    assert body["changed_cue_count"] == 0
    assert [c["cue_no"] for c in body["assignments"]] == [1, 2, 3, 4]
    assert [c["start_line"] for c in body["assignments"]] == [0, 1, 3, 5]
    assert [c["stop_line"] for c in body["assignments"]] == [1, 3, 5, 6]
    assert body["assignments"][-1]["stop_kind"] == "scene_end"
    assert all(1 <= c["channel"] <= 2 for c in body["assignments"])

    # 保存后可查
    got = client.get(f"/scenes/{sid}/schedule")
    assert got.status_code == 200
    assert got.json() == body


def test_no_schedule_yet_returns_404(client, scene):
    response = client.get(f"/scenes/{scene['id']}/schedule")
    assert response.status_code == 404
    assert client.get("/scenes/missing/schedule").status_code == 404


def test_minimal_changes_preferred_when_stop_points_move(client, scene):
    sid = scene["id"]
    first = schedule(
        client,
        sid,
        {
            "channel_count": 2,
            "cues": [
                {"cue_no": 1, "stop_line": 1},
                {"cue_no": 2, "stop_line": 3},
                {"cue_no": 3, "stop_line": 5},
                {"cue_no": 4, "stop_at_scene_end": True},
            ],
        },
    ).json()
    before = {
        item["cue_no"]: item["channel"] for item in first["assignments"]
    }

    # 把"雨声"(口令 2) 一直延长到散场：与所有后续口令重叠，必须独占一路。
    second = schedule(
        client,
        sid,
        {
            "channel_count": 2,
            "cues": [
                {"cue_no": 1, "stop_line": 1},
                {"cue_no": 2, "stop_at_scene_end": True},
                {"cue_no": 3, "stop_line": 5},
                {"cue_no": 4, "stop_line": 6},
            ],
        },
    )
    assert second.status_code == 201, second.text
    body = second.json()
    assert body["version"] == 2
    after = {item["cue_no"]: item["channel"] for item in body["assignments"]}
    changed = {
        cue_no
        for cue_no, channel in after.items()
        if before[cue_no] != channel
    }
    # 口令 2 拉长后与 3、4 重叠；最少只需挪动一条口令就能排开。
    assert len(changed) <= 1
    assert set(body["changed_cue_nos"]) == changed
    assert body["changed_cue_count"] == len(changed)
    for item in body["assignments"]:
        if item["cue_no"] in changed:
            assert item["changed"] is True
            assert item["previous_channel"] == before[item["cue_no"]]
        else:
            assert item["changed"] is False
            assert item["channel"] == before[item["cue_no"]]

    # 旧版本仍然查得到，当前表是新版本。
    old = client.get(f"/scenes/{sid}/schedule/versions/1")
    assert old.status_code == 200
    assert old.json() == first
    versions = client.get(f"/scenes/{sid}/schedule/versions")
    assert [item["version"] for item in versions.json()] == [2, 1]


def test_infeasible_returns_422_without_replacing_previous(client, scene):
    sid = scene["id"]
    first = schedule(
        client,
        sid,
        {
            "channel_count": 2,
            "cues": [
                {"cue_no": 1, "stop_line": 2},
                {"cue_no": 2, "stop_line": 3},
                {"cue_no": 3, "stop_line": 5},
                {"cue_no": 4, "stop_at_scene_end": True},
            ],
        },
    )
    assert first.status_code == 201

    # 1、2、3 全部拉到散场：三者在行 5 同时播放，2 路不够。
    failed = schedule(
        client,
        sid,
        {
            "channel_count": 2,
            "cues": [
                {"cue_no": 1, "stop_at_scene_end": True},
                {"cue_no": 2, "stop_at_scene_end": True},
                {"cue_no": 3, "stop_at_scene_end": True},
                {"cue_no": 4, "stop_at_scene_end": True},
            ],
        },
    )
    assert failed.status_code == 422
    detail = failed.json()["detail"]
    assert detail["error"] == "channel_capacity"
    assert detail["schedule_saved"] is False
    assert detail["previous_version"] == 1
    assert detail["peak_concurrency"] == 4
    assert detail["peak_line"] == 5
    assert detail["peak_cue_nos"] == [1, 2, 3, 4]
    assert "同时" in detail["message"]

    # 上一张表原样保留，版本号没有前进。
    still = client.get(f"/scenes/{sid}/schedule")
    assert still.status_code == 200
    assert still.json() == first.json()
    versions = client.get(f"/scenes/{sid}/schedule/versions").json()
    assert [item["version"] for item in versions] == [1]


def test_invalid_requests_are_rejected_and_previous_kept(client, scene):
    sid = scene["id"]
    first = schedule(
        client,
        sid,
        {
            "channel_count": 2,
            "cues": [
                {"cue_no": 1, "stop_line": 2},
                {"cue_no": 2, "stop_line": 3},
                {"cue_no": 3, "stop_line": 5},
                {"cue_no": 4, "stop_at_scene_end": True},
            ],
        },
    )
    assert first.status_code == 201

    missing = schedule(
        client,
        sid,
        {"channel_count": 2, "cues": [{"cue_no": 1, "stop_line": 2}]},
    )
    assert missing.status_code == 422
    assert missing.json()["detail"]["error"] == "cue_coverage_mismatch"
    assert missing.json()["detail"]["missing_cue_nos"] == [2, 3, 4]

    stop_before_start = schedule(
        client,
        sid,
        {
            "channel_count": 2,
            "cues": [
                {"cue_no": 1, "stop_line": 0},
                {"cue_no": 2, "stop_line": 3},
                {"cue_no": 3, "stop_line": 5},
                {"cue_no": 4, "stop_line": 6},
            ],
        },
    )
    assert stop_before_start.status_code == 422
    assert stop_before_start.json()["detail"]["error"] == "stop_not_after_start"

    too_many_channels = schedule(
        client,
        sid,
        {
            "channel_count": 5,
            "cues": [
                {"cue_no": 1, "stop_line": 2},
                {"cue_no": 2, "stop_line": 3},
                {"cue_no": 3, "stop_line": 5},
                {"cue_no": 4, "stop_line": 6},
            ],
        },
    )
    assert too_many_channels.status_code == 422

    assert client.get(f"/scenes/{sid}/schedule").json() == first.json()


def test_fixed_channels_are_honored(client, scene):
    sid = scene["id"]
    response = schedule(
        client,
        sid,
        {
            "channel_count": 3,
            "cues": [
                {"cue_no": 1, "stop_line": 2, "fixed_channel": 3},
                {"cue_no": 2, "stop_line": 4, "fixed_channel": 2},
                {"cue_no": 3, "stop_line": 5},
                {"cue_no": 4, "stop_line": 6},
            ],
        },
    )
    assert response.status_code == 201, response.text
    assignments = {
        item["cue_no"]: item for item in response.json()["assignments"]
    }
    assert assignments[1]["channel"] == 3
    assert assignments[2]["channel"] == 2
    assert assignments[1]["fixed_channel"] == 3

    # 同一路固定通道的两条口令重叠 → 清楚说明是固定通道冲突。
    conflict = schedule(
        client,
        sid,
        {
            "channel_count": 3,
            "cues": [
                {"cue_no": 1, "stop_line": 3, "fixed_channel": 1},
                {"cue_no": 2, "stop_line": 4, "fixed_channel": 1},
                {"cue_no": 3, "stop_line": 5},
                {"cue_no": 4, "stop_line": 6},
            ],
        },
    )
    assert conflict.status_code == 422
    detail = conflict.json()["detail"]
    assert detail["error"] == "fixed_channel_conflict"
    assert detail["fixed_channel_conflicts"][0]["channel"] == 1
    assert detail["fixed_channel_conflicts"][0]["cue_no"] == 1
    assert detail["fixed_channel_conflicts"][0]["other_cue_no"] == 2


def test_fixed_channel_beyond_requested_count_is_invalid(client, scene):
    response = schedule(
        client,
        scene["id"],
        {
            "channel_count": 2,
            "cues": [
                {"cue_no": 1, "stop_line": 2, "fixed_channel": 3},
                {"cue_no": 2, "stop_line": 3},
                {"cue_no": 3, "stop_line": 5},
                {"cue_no": 4, "stop_line": 6},
            ],
        },
    )
    assert response.status_code == 422
    assert (
        response.json()["detail"]["error"] == "fixed_channel_out_of_range"
    )


def test_same_line_stop_then_start_allowed(client):
    scene = make_scene(
        client,
        [
            {"character": "甲", "text": "第0句", "cue": "一"},
            {"character": "甲", "text": "第1句"},
            {"character": "甲", "text": "第2句", "cue": "二"},
        ],
    )
    sid = scene["id"]
    response = schedule(
        client,
        sid,
        {
            "channel_count": 1,
            "cues": [
                {"cue_no": 1, "stop_line": 2},
                {"cue_no": 2, "stop_line": 3},
            ],
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert [item["channel"] for item in body["assignments"]] == [1, 1]
    assert body["peak_concurrency"] == 1

    # 反过来，若口令 1 拖到行 3 才收，就会和口令 2 抢同一路。
    blocked = schedule(
        client,
        sid,
        {
            "channel_count": 1,
            "cues": [
                {"cue_no": 1, "stop_line": 3},
                {"cue_no": 2, "stop_line": 3},
            ],
        },
    )
    assert blocked.status_code == 422
    assert blocked.json()["detail"]["error"] == "channel_capacity"


def test_delete_scene_removes_schedules(client, scene):
    sid = scene["id"]
    schedule(
        client,
        sid,
        {
            "channel_count": 2,
            "cues": [
                {"cue_no": 1, "stop_line": 2},
                {"cue_no": 2, "stop_line": 3},
                {"cue_no": 3, "stop_line": 5},
                {"cue_no": 4, "stop_line": 6},
            ],
        },
    )
    assert client.delete(f"/scenes/{sid}").status_code == 204
    assert client.get(f"/scenes/{sid}/schedule").status_code == 404


def test_openapi_documents_schedule_endpoints(client):
    schema = client.get("/openapi.json").json()
    assert "/scenes/{scene_id}/schedule" in schema["paths"]
    assert "post" in schema["paths"]["/scenes/{scene_id}/schedule"]
    assert client.get("/docs").status_code == 200
