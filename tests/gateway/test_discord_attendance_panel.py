"""Tests for BiMAP Discord attendance button runtime support."""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from gateway.config import PlatformConfig
import plugins.platforms.discord.adapter as discord_adapter_module
from plugins.platforms.discord.adapter import DiscordAdapter


class _Response:
    def __init__(self):
        self._done = False
        self.send_message = AsyncMock()
        self.send_modal = AsyncMock()
        self.defer = AsyncMock(side_effect=self._mark_done)

    async def _mark_done(self, **_kwargs):
        self._done = True

    def is_done(self):
        return self._done


def _make_adapter(monkeypatch, tmp_path, *, now: datetime | None = None):
    monkeypatch.setenv("BIMAP_ATTENDANCE_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("BIMAP_ATTENDANCE_RUNTIME", "/opt/bimap-attendance/tools/attendance_runtime.py")
    config = PlatformConfig(enabled=True, token="test-token", extra={})
    adapter = DiscordAdapter(config)
    adapter._client = MagicMock()
    adapter._allowed_user_ids = set()
    adapter._allowed_role_ids = set()
    if now is not None:
        adapter._attendance_now = lambda: now
    return adapter


def _make_interaction(custom_id: str, *, user_id: str = "42"):
    user = SimpleNamespace(id=user_id, display_name="Tester", name="tester")
    return SimpleNamespace(
        user=user,
        response=_Response(),
        followup=SimpleNamespace(send=AsyncMock()),
        channel=SimpleNamespace(id=123, name="考勤"),
        channel_id=123,
        guild=SimpleNamespace(id=456),
        message=SimpleNamespace(id=999),
        data={"custom_id": custom_id},
    )


class TestAttendanceV3ButtonInteractions:
    @pytest.mark.asyncio
    async def test_daily_clock_v3_acknowledges_and_writes_formal_event_inside_window(self, tmp_path, monkeypatch):
        now = datetime(2026, 6, 17, 9, 0, tzinfo=ZoneInfo("Asia/Taipei"))
        adapter = _make_adapter(monkeypatch, tmp_path, now=now)
        interaction = _make_interaction("attendance:daily_clock:v3", user_id="42")

        handled = await adapter._handle_attendance_interaction(interaction)

        assert handled is True
        interaction.response.defer.assert_called_once_with(ephemeral=True, thinking=True)
        interaction.followup.send.assert_called_once()
        assert "已完成今日打卡" in interaction.followup.send.call_args.args[0]
        assert interaction.followup.send.call_args.kwargs["ephemeral"] is True
        lines = (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[-1])
        assert record["record_type"] == "attendance_event"
        assert record["action"] == "daily_attendance"
        assert record["metadata"]["custom_id"] == "attendance:daily_clock:v3"
        assert record["metadata"]["scheduled_work_hours"] == 8

    @pytest.mark.asyncio
    async def test_daily_clock_v3_after_window_acknowledges_without_record(self, tmp_path, monkeypatch):
        now = datetime(2026, 6, 17, 10, 0, tzinfo=ZoneInfo("Asia/Taipei"))
        adapter = _make_adapter(monkeypatch, tmp_path, now=now)
        interaction = _make_interaction("attendance:daily_clock:v3", user_id="42")

        handled = await adapter._handle_attendance_interaction(interaction)

        assert handled is True
        interaction.response.defer.assert_called_once_with(ephemeral=True, thinking=True)
        interaction.followup.send.assert_called_once()
        assert "補打卡" in interaction.followup.send.call_args.args[0]
        assert not (tmp_path / "events.jsonl").exists()

    @pytest.mark.asyncio
    async def test_field_work_v3_acknowledges_and_writes_formal_event(self, tmp_path, monkeypatch):
        now = datetime(2026, 6, 17, 15, 0, tzinfo=ZoneInfo("Asia/Taipei"))
        adapter = _make_adapter(monkeypatch, tmp_path, now=now)
        interaction = _make_interaction("attendance:field_work:v3", user_id="42")

        handled = await adapter._handle_attendance_interaction(interaction)

        assert handled is True
        interaction.response.defer.assert_called_once_with(ephemeral=True, thinking=True)
        interaction.followup.send.assert_called_once()
        lines = (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[-1])
        assert record["action"] == "field_work"
        assert record["metadata"]["custom_id"] == "attendance:field_work:v3"
        assert record["metadata"]["time_window_exempt"] is True

    @pytest.mark.asyncio
    async def test_leave_and_correction_v3_buttons_acknowledge_when_component_runtime_unavailable(self, tmp_path, monkeypatch):
        monkeypatch.setattr(discord_adapter_module, "DISCORD_AVAILABLE", False)
        adapter = _make_adapter(monkeypatch, tmp_path)

        for custom_id in ("attendance:leave_request:v3", "attendance:correction_request:v3"):
            interaction = _make_interaction(custom_id)
            handled = await adapter._handle_attendance_interaction(interaction)
            assert handled is True
            interaction.response.send_message.assert_called_once()
            assert "runtime 不可用" in interaction.response.send_message.call_args.args[0]
            interaction.response.send_modal.assert_not_called()
        assert not (tmp_path / "events.jsonl").exists()

    @pytest.mark.asyncio
    async def test_leave_v3_button_opens_leave_type_select(self, tmp_path, monkeypatch):
        adapter = _make_adapter(monkeypatch, tmp_path)
        interaction = _make_interaction("attendance:leave_request:v3")

        handled = await adapter._handle_attendance_interaction(interaction)

        assert handled is True
        interaction.response.send_message.assert_called_once()
        interaction.response.send_modal.assert_not_called()
        view = interaction.response.send_message.call_args.kwargs["view"]
        select = view.children[0]
        assert select.custom_id == "attendance:leave_type:v3"
        values = [option.value for option in select.options]
        labels = [option.label for option in select.options]
        assert "pregnancy_rest_leave" in values
        assert "安胎假" in labels

    @pytest.mark.asyncio
    async def test_leave_type_select_opens_modal_without_free_text_leave_type(self, tmp_path, monkeypatch):
        adapter = _make_adapter(monkeypatch, tmp_path)
        interaction = _make_interaction("attendance:leave_type:v3")
        interaction.data["values"] = ["pregnancy_rest_leave"]

        handled = await adapter._handle_attendance_interaction(interaction)

        assert handled is True
        interaction.response.send_modal.assert_called_once()
        modal = interaction.response.send_modal.call_args.args[0]
        assert modal.custom_id == "attendance:leave_modal:v3"
        assert [child.label for child in modal.children] == ["請假日期", "請假時數", "原因"]

    @pytest.mark.asyncio
    async def test_correction_v3_button_opens_designed_handling_select(self, tmp_path, monkeypatch):
        adapter = _make_adapter(monkeypatch, tmp_path)
        interaction = _make_interaction("attendance:correction_request:v3")

        handled = await adapter._handle_attendance_interaction(interaction)

        assert handled is True
        interaction.response.send_message.assert_called_once()
        view = interaction.response.send_message.call_args.kwargs["view"]
        select = view.children[0]
        assert select.custom_id == "attendance:correction_late_type:v3"
        assert [(option.label, option.value) for option in select.options] == [
            ("請假處理", "leave_required"),
            ("告知主管特殊原因", "supervisor_explained"),
        ]

    @pytest.mark.asyncio
    async def test_correction_v3_select_choice_is_handled(self, tmp_path, monkeypatch):
        monkeypatch.setattr(discord_adapter_module, "DISCORD_AVAILABLE", False)
        adapter = _make_adapter(monkeypatch, tmp_path)
        interaction = _make_interaction("attendance:correction_late_type:v3")
        interaction.data["values"] = ["leave_required"]

        handled = await adapter._handle_attendance_interaction(interaction)

        assert handled is True
        interaction.response.send_message.assert_called_once()
        assert "選單 runtime 不可用" in interaction.response.send_message.call_args.args[0]
        assert not (tmp_path / "events.jsonl").exists()

    @pytest.mark.asyncio
    async def test_correction_leave_type_select_opens_leave_required_modal(self, tmp_path, monkeypatch):
        adapter = _make_adapter(monkeypatch, tmp_path)
        interaction = _make_interaction("attendance:correction_leave_type:v3")
        interaction.data["values"] = ["pregnancy_rest_leave"]

        handled = await adapter._handle_attendance_interaction(interaction)

        assert handled is True
        interaction.response.send_modal.assert_called_once()
        modal = interaction.response.send_modal.call_args.args[0]
        assert modal.custom_id == "attendance:correction_modal:v3:leave_required"
        assert [child.label for child in modal.children] == ["補打卡日期", "補打卡時間", "請假時數", "補打卡原因"]


class TestAttendanceLegacyButtonInteractions:
    @pytest.mark.asyncio
    async def test_legacy_clock_in_still_writes_legacy_event(self, tmp_path, monkeypatch):
        now = datetime(2026, 6, 17, 9, 0, tzinfo=ZoneInfo("Asia/Taipei"))
        adapter = _make_adapter(monkeypatch, tmp_path, now=now)
        interaction = _make_interaction("attendance:clock_in:v1", user_id="42")

        handled = await adapter._handle_attendance_interaction(interaction)

        assert handled is True
        lines = (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[-1])
        assert record["action"] == "clock_in"
        assert record["metadata"]["custom_id"] == "attendance:clock_in:v1"
