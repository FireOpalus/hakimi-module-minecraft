"""domestic MC adapter owns the fixed RPC surface and translates authenticated node events."""

from __future__ import annotations

import inspect
import logging
import math
from typing import Any, Literal

from ..security import Rejected
from ..world_state import WorldStateManager
from .base import sanitize_sensor_text
from .minecraft_slot import MinecraftSlotModule

_MC_DISPATCH_GOAL_RPC_TIMEOUT = 50.0
_TACTICAL_MC_EVENTS = frozenset(
    {
        "mc_health_alert",
        "mc_death",
        "mc_creeper_alert",
        "mc_combat_retreat",
        "mc_low_food",
    }
)
_MC_ALLOWED_DISPATCH_FIELDS = (
    "action_type",
    "intent",
    "topic",
    "block_type",
    "item_name",
    "fuel_name",
    "target_mob",
    "crop",
    "mode",
    "station_type",
    "count",
    "max_stacks",
    "radius",
    "max_distance",
    "target_y",
    "x",
    "y",
    "z",
    "xz_only",
    "target_player",
    "message",
    "sleep_server",
    "intent_note",
    "mood",
    "gate_condition",
)
_OPTIONAL_EMPTY_STR_FIELDS = frozenset(
    {
        "intent",
        "topic",
        "block_type",
        "item_name",
        "fuel_name",
        "target_mob",
        "crop",
        "mode",
        "station_type",
        "target_player",
    }
)
_STATUS_SYNC_KEYS = (
    "snapshot",
    "bridge_ready",
    "mc_enabled",
    "mc_configured",
    "paused",
    "connected",
    "activity",
    "phase",
    "combat_mode",
    "guard_target",
)
_PASSTHROUGH_ARTIFACT_KEYS = (
    "partial",
    "steps_completed",
    "smelted_count",
    "remaining_in_furnace",
    "moved_blocks",
    "fled_to",
    "block",
    "pos",
    "station_pos",
    "bed_pos",
    "chest_pos",
    "chest_summary",
    "uncollected_count",
    "signs",
    "rare_blocks",
    "missing_materials",
    "killed_count",
    "attacked_count",
    "harvested_count",
    "planted_count",
    "segments_completed",
    "remaining_distance",
    "heading",
    "bearing_deg",
    "used_cave_breadcrumb",
    "station_type",
    "furnace_pos",
    "placed_pos",
    "shelter_pos",
)


class MinecraftNodeAdapter:
    def __init__(self, module: MinecraftSlotModule, transport, background):
        self.module = module
        module.sync_node_switch = self.sync_switch
        self.s = module.settings
        self.world_state = module.world_state
        self.store = self.world_state.store
        self.transport = transport
        self.background = background

    async def _ensure_world_state_ready(self) -> WorldStateManager:
        async with self.store.lock:
            ready = await self.store.one(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='world_state'"
            )
        if not ready:
            await self.world_state.initialize()
        return self.world_state

    async def _sync_mc_world_focus(self, module):
        world = await self._ensure_world_state_ready()
        snap = module.snapshot
        if snap.connected and not module.paused and module.bridge_ready:
            task = snap.active_task or "online"
            disconnected = False
        else:
            task = ""
            disconnected = not snap.connected
        await world.experience.mc_snapshot(task, snap.updated_at, disconnected=disconnected)

    async def _apply_mc_status_data(
        self, mc_mod: MinecraftSlotModule, data: dict[str, Any]
    ) -> None:
        if isinstance(data.get("snapshot"), dict):
            snap = dict(data["snapshot"])
            for flag in ("bridge_ready", "mc_enabled", "mc_configured", "paused"):
                if flag in data:
                    snap[flag] = data[flag]
            await mc_mod.update_snapshot(snap)
        mc_mod.apply_status(data)
        await self._sync_mc_world_focus(mc_mod)

    async def _sync_mc_node_status(self) -> None:
        nt = self.transport()
        if nt is None or not nt.connected():
            return
        try:
            data = await nt.call("mc.status", {})
        except Exception:
            return
        mc_mod = self.module
        if isinstance(data, dict) and self.module.enabled:
            await self._apply_mc_status_data(mc_mod, data)

    async def on_state(self, connected: bool) -> None:
        if connected:
            self.background(self.sync_switch())
            return
        self.module.bridge_ready = False
        if self.module.snapshot.connected:
            await self.module.update_snapshot(
                {"connected": False, "bridge_ready": False, "activity": "节点连接断开"}
            )
        ws = await self._ensure_world_state_ready()
        await ws.experience.mc_snapshot("", ws.clock(), disconnected=True)

    async def sync_switch(self):
        transport = self.transport()
        if not transport or not transport.connected():
            return
        if self.module.enabled:
            await self._sync_mc_node_status()
        else:
            # Stop an existing goal without changing the operator's separate pause setting.
            try:
                result = await transport.call("mc.dispatch_goal", {"action_type": "stop"})
                if not isinstance(result, dict) or not result.get("ok"):
                    logging.getLogger("hakimi").warning("event=mc_module_stop_not_confirmed")
            except (Rejected, TimeoutError, ConnectionError):
                logging.getLogger("hakimi").warning("event=mc_module_stop_not_confirmed")

    async def dispatch(self, ticket: dict[str, Any]) -> dict[str, Any]:
        module, transport = self.module, self.transport()
        if not transport or not transport.connected():
            return {
                "ok": False,
                "reason": "node_disconnected",
                "artifacts": {"not_dispatched": True},
                "summary": await module.get_sensor_summary(),
            }
        verb = str(ticket["action_type"])
        try:
            if verb in {"status", "pause", "resume"}:
                data = await transport.call("mc." + verb, {})
            else:
                params = {
                    key: ticket[key]
                    for key in _MC_ALLOWED_DISPATCH_FIELDS
                    if ticket.get(key) is not None
                    and not (key in _OPTIONAL_EMPTY_STR_FIELDS and ticket.get(key) == "")
                }
                for axis in ("x", "y", "z", "max_distance"):
                    value = params.pop(axis, None)
                    if type(value) in (int, float) and math.isfinite(value):
                        params[axis] = float(value)
                for int_field in ("count", "max_stacks", "radius", "target_y"):
                    ival = params.pop(int_field, None)
                    if type(ival) is int:
                        params[int_field] = ival
                if "xz_only" in params:
                    if params["xz_only"] is True:
                        params["xz_only"] = True
                    else:
                        params.pop("xz_only", None)
                call_kwargs: dict[str, Any] = {}
                try:
                    sig = inspect.signature(transport.call)
                except (TypeError, ValueError):
                    sig = None
                if sig is not None and (
                    "timeout" in sig.parameters
                    or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
                ):
                    base_timeout = float(getattr(self.s, "node_ws_rpc_timeout", 15.0))
                    call_kwargs["timeout"] = max(base_timeout, _MC_DISPATCH_GOAL_RPC_TIMEOUT)
                data = await transport.call("mc.dispatch_goal", params, **call_kwargs)
        except Rejected as exc:
            return {"ok": False, "reason": str(exc), "summary": await module.get_sensor_summary()}

        if not isinstance(data, dict):
            return {
                "ok": False,
                "reason": "mc_invalid_receipt",
                "summary": await module.get_sensor_summary(),
            }
        if any(k in data for k in _STATUS_SYNC_KEYS):
            await self._apply_mc_status_data(module, data)
        if "ok" in data:
            ok = data["ok"] is True and data.get("accepted", True) is True
        elif verb == "status":
            ok = data.get("bridge_ready") is True
        else:
            ok = data.get("accepted") is True
        artifacts: dict[str, Any] = {
            k: getattr(module, k) for k in ("bridge_ready", "mc_enabled", "mc_configured", "paused")
        }
        artifacts["connected"] = module.snapshot.connected
        if "accepted" in data:
            artifacts["accepted"] = data["accepted"] is True
        if "phase" in data:
            artifacts["phase"] = sanitize_sensor_text(str(data["phase"]), self.s, max_tokens=12)
        for key in _PASSTHROUGH_ARTIFACT_KEYS:
            if key in data and data[key] is not None:
                artifacts[key] = data[key]
        return {
            "ok": ok,
            "summary": data.get("summary") or await module.get_sensor_summary(),
            "reason": data.get("reason") or (None if ok else "mc_invalid_receipt"),
            "artifacts": artifacts,
        }

    async def on_event(self, frame: dict[str, Any]) -> str:
        if not self.module.enabled:
            return "ignored"
        event_name = frame.get("event")
        payload = frame.get("payload") if isinstance(frame.get("payload"), dict) else {}
        if event_name == "mc.snapshot":
            mc_mod = self.module
            await mc_mod.update_snapshot(payload)
            await self._sync_mc_world_focus(mc_mod)
        elif event_name == "mc.milestone":
            raw_type = payload.get("event_type") or payload.get("type") or "mc_milestone"
            clean_type = (
                sanitize_sensor_text(str(raw_type), self.s, max_tokens=16) or "mc_milestone"
            )
            raw_imp = payload.get("importance", "normal")
            importance: Literal["low", "normal", "high"] = (
                raw_imp if raw_imp in ("low", "normal", "high") else "normal"
            )
            if clean_type in _TACTICAL_MC_EVENTS and importance == "high":
                importance = "normal"
            event_data = (
                dict(payload["payload"])
                if isinstance(payload.get("payload"), dict)
                else {
                    k: v
                    for k, v in payload.items()
                    if k not in {"event_type", "type", "importance", "event_id"}
                }
            )
            ws_mgr = await self._ensure_world_state_ready()
            await ws_mgr.publish_event(
                "minecraft",
                clean_type,
                event_data,
                importance=importance,
                business_key=payload.get("event_id") or frame.get("id"),
            )
        return "accepted"
