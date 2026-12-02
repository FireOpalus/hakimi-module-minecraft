"""Minecraft Mineflayer capability slot (CN node, HIGH attention)."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from hakimi_plugin_sdk.mc_common import (
    ADMIN_ONLY_VERBS as _ADMIN_ONLY_VERBS,
)
from hakimi_plugin_sdk.mc_common import (
    BRIDGE_FLAG_KEYS as _BRIDGE_FLAG_KEYS,
)
from hakimi_plugin_sdk.mc_common import (
    EFFORTFUL_VERBS as _EFFORTFUL_VERBS,
)
from hakimi_plugin_sdk.mc_common import (
    MACRO_PLANNER_VERBS as _MACRO_PLANNER_VERBS,
)
from hakimi_plugin_sdk.mc_common import (
    MICRO_GAME_VERBS as _MICRO_GAME_VERBS,
)
from hakimi_plugin_sdk.mc_common import (
    NON_SNAPSHOT_KEYS as _NON_SNAPSHOT_KEYS,
)
from hakimi_plugin_sdk.mc_common import (
    OWNER_CHAT_VERBS as _OWNER_CHAT_VERBS,
)
from hakimi_plugin_sdk.mc_common import (
    SNAPSHOT_FIELD_KEYS as _SNAPSHOT_FIELD_KEYS,
)
from hakimi_plugin_sdk.mc_common import (
    UNCERTAIN_REASONS as _UNCERTAIN_REASONS,
)
from hakimi_plugin_sdk.mc_common import (
    AcquireArgs,
    AttackArgs,
    BuildArgs,
    ChatArgs,
    ChestArgs,
    ConnectArgs,
    CraftArgs,
    DisconnectArgs,
    DropJunkArgs,
    FarmArgs,
    FollowArgs,
    GatherArgs,
    GiveArgs,
    GuardArgs,
    HuntArgs,
    InteractArgs,
    MineArgs,
    MinecraftSnapshot,
    PlaceArgs,
    PositionArgs,
    ShelterArgs,
    SmeltArgs,
    downgrade_tactical_importance,
    enrich_mc_milestone_payload,
    fmt_num,
    normalize_dimension,
    sanitize_snapshot_dict,
    serialize_pos,
)

from ..config import Settings
from .actions import AUTONOMOUS, Action, ActionCall, NoArgs, Outcome
from .base import AttentionLevel, BaseModule, GoalResult, NodeRegion, sanitize_sensor_text

if TYPE_CHECKING:
    from ..world_state import MilestoneEvent, WorldStateManager

_fmt_num = fmt_num


class MinecraftSlotModule(BaseModule):
    """Tracks sanitized remote Mineflayer snapshots and publishes MilestoneEvents."""

    module_id: str = "minecraft"
    admin_panel = "minecraft"
    display_name = "Minecraft"
    description = "游戏连接、活动目标与建造计划"
    node_region: NodeRegion = "CN"
    attention_level: AttentionLevel = "HIGH"
    session_exit_action: str | None = "mc.disconnect"

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        world_state: WorldStateManager | None = None,
        node_online: Callable[[], bool] | None = None,
        remote_dispatcher: Callable[..., Any] | None = None,
    ) -> None:
        super().__init__(settings)
        self.world_state = world_state
        self.remote_dispatcher = remote_dispatcher
        self.node_online = node_online
        self.snapshot = MinecraftSnapshot()
        self._has_snapshot = False
        self.bridge_ready: bool = False
        self.mc_enabled: bool = False
        self.mc_configured: bool = False
        self.paused: bool = False
        self.sync_node_switch = None

    async def on_switch(self, service):
        if not self.enabled:
            world = service.world_state
            await world.experience.mc_snapshot("", world.clock(), disconnected=True)
        if self.sync_node_switch:
            await self.sync_node_switch()

    def event_rules(self):
        from hakimi.life_rules import Rule
        from hakimi.modules.platforms.minecraft.inspiration import build_from_video

        return (Rule("bili.build_inspiration", build_from_video),)

    def actions(self) -> tuple[Action, ...]:
        verbs: dict[str, tuple[str, type[BaseModel]]] = {
            "connect": (
                "登录进入 Minecraft 服务器上线游玩（白天精力充沛、想自己挖矿盖房探索或"
                "陪玩家玩时均可安排；如服务端休眠会自动唤醒）",
                ConnectArgs,
            ),
            "disconnect": (
                "主动退出 Minecraft 服务器下线待机休息（玩够了、精力偏低或准备换其他活动时使用）",
                DisconnectArgs,
            ),
            "build_plan": ("在记事本里记下接下来想在 Minecraft 里搭的建筑点子", BuildArgs),
            "explore": ("在 Minecraft 世界里四处探索地形与新发现", NoArgs),
            "mine": ("在游戏里挖掘指定矿石或方块（支持矿脉/阶梯/鱼骨挖矿）", MineArgs),
            "gather": ("在游戏里收集指定资源方块", GatherArgs),
            "craft": (
                "在游戏里合成指定工具、武器、护甲或物品（支持2x2和3x3工作台）",
                CraftArgs,
            ),
            "acquire": (
                "0-Token 自动递归筹料、烧炼并合成目标生存装备或道具"
                "（木/石/铁/钻器、熔炉、火把、盾牌、面包、熟肉、床等）",
                AcquireArgs,
            ),
            "smelt": (
                "在游戏里用熔炉烧炼或收取粗矿、生肉或原木等物品",
                SmeltArgs,
            ),
            "hunt": (
                "在游戏里狩猎附近常见食用被动动物获取肉类与羊毛（严禁伤害玩家、村民与宠物）",
                HuntArgs,
            ),
            "attack": (
                "在游戏里主动讨伐附近敌对怪物获取掉落物（严禁攻击玩家、村民与受保护生物）",
                AttackArgs,
            ),
            "sleep": ("在游戏里寻找或放置床并入睡跳过黑夜与设置重生点", NoArgs),
            "chest": ("在游戏里操作附近箱子或木桶存入、取出或查看物资", ChestArgs),
            "drop_junk": (
                "安全丢弃背包中多余的泥土、枯叶、腐肉、花岗岩等低价值杂物腾出空格",
                DropJunkArgs,
            ),
            "place": (
                "在游戏里安全放置白名单照明、功能或基础方块（火把、工作台、熔炉、箱子、床等）",
                PlaceArgs,
            ),
            "give": ("在游戏里走到指定允许玩家身边并递出指定物品", GiveArgs),
            "shelter": (
                "夜晚无床遇险时就地挖建1x1x2安全掩体并封顶苟到天亮，或白天挖开离开掩体",
                ShelterArgs,
            ),
            "guard": ("在游戏里切换为贴身护卫模式保护玩家并击退敌对怪物", GuardArgs),
            "evade": ("在游戏里切换为安全躲避模式避免交战并优先保命", NoArgs),
            "farm": ("在游戏里收割成熟作物、补种种子或耕地种田", FarmArgs),
            "interact": (
                "在游戏里执行白名单世界交互（取水倒水、点亮或进入传送门、投掷末影之眼、回收床与工作站）",
                InteractArgs,
            ),
            "goto": ("在游戏里前往指定坐标位置", PositionArgs),
            "follow": ("在游戏里跟随指定玩家一起行动", FollowArgs),
            "chat": ("在游戏公屏里发一句短消息和在线玩家搭话（不可发/指令）", ChatArgs),
            "observe": ("在游戏里环顾观察周围环境与生物", NoArgs),
            "look_signs": ("在游戏里查看附近的告示牌文字", NoArgs),
            "stop": ("停下当前正在执行的 Minecraft 动作", NoArgs),
            "idle": ("在已连线的游戏世界里原地待机歇会儿", NoArgs),
            "status": ("读取桥接与游戏实时状态", NoArgs),
            "pause": ("暂停游戏自主动作", NoArgs),
            "resume": ("恢复游戏自主动作", NoArgs),
        }

        def declare(verb, description, schema):
            async def dispatch(call: ActionCall) -> Outcome:
                args = call.args.model_dump(exclude_none=True)
                if verb == "build_plan" and not args.get("topic") and call.evidence:
                    args["topic"] = sanitize_sensor_text(
                        str(call.evidence["payload"].get("title", "")), self.settings, max_tokens=20
                    )
                if verb == "disconnect":
                    exit_reason = str(call.ticket.get("exit_reason") or "").strip()
                    sleep_server = args.get("sleep_server")
                    if sleep_server is None:
                        args["sleep_server"] = bool(
                            exit_reason == "sleeping" and not self.snapshot.nearby_players
                        )
                    else:
                        args["sleep_server"] = bool(sleep_server)
                res = await self.dispatch_goal({"action_type": verb, **args})
                if res.ok:
                    status, reason = (
                        "done",
                        "plan_registered" if verb == "build_plan" else "mc_acknowledged",
                    )
                elif res.artifacts.get("not_dispatched") or res.reason == "node_not_dispatched":
                    status, reason = "not_dispatched", res.reason
                elif res.reason in _UNCERTAIN_REASONS:
                    status, reason = "uncertain", res.reason
                else:
                    status, reason = "gated_skip", res.reason
                return Outcome(
                    status, reason or "mc_rejected", {"result": res.model_dump(mode="json")}
                )

            admin_only = verb in _ADMIN_ONLY_VERBS
            if admin_only:
                origins: frozenset[str] = frozenset({"admin"})
            elif verb in _OWNER_CHAT_VERBS:
                origins = AUTONOMOUS | {"owner_chat", "admin"}
            elif verb in _MACRO_PLANNER_VERBS:
                origins = AUTONOMOUS | {"admin"}
            elif verb in _MICRO_GAME_VERBS:
                origins = frozenset({"rule", "legacy", "admin"})
            else:
                raise ValueError(f"unclassified_mc_verb:{verb}")
            return Action(
                name="mc." + verb,
                description=description,
                run=dispatch,
                arguments=schema,
                effortful=verb in _EFFORTFUL_VERBS,
                origins=origins,
                unavailable=lambda: self.action_unavailable(verb),
                aliases=() if admin_only else (("minecraft", verb, False),),
            )

        return tuple(declare(verb, *entry) for verb, entry in verbs.items())

    def action_unavailable(self, verb: str) -> str | None:
        if self.remote_dispatcher is None or (self.node_online and not self.node_online()):
            return "node_disconnected"
        if verb == "status":
            return None
        if not self.bridge_ready:
            return "mc_bridge_disconnected"
        if self.paused and verb not in {"stop", "idle", "resume", "pause", "disconnect"}:
            return "mc_paused"
        if verb == "connect":
            return "mc_already_connected" if self.snapshot.connected else None
        if verb not in {"build_plan", "pause", "resume"} and not self.snapshot.connected:
            return "mc_server_not_connected"
        return None

    def bind_world_state(self, world_state: WorldStateManager) -> None:
        """Attach a WorldStateManager for publishing MilestoneEvents."""
        self.world_state = world_state

    def _update_bridge_flags(self, raw: dict[str, Any] | MinecraftSnapshot) -> None:
        if not isinstance(raw, dict):
            return
        nested = raw.get("snapshot")
        if isinstance(nested, dict):
            for key in _BRIDGE_FLAG_KEYS:
                if key in nested:
                    setattr(self, key, bool(nested[key]))
        for key in _BRIDGE_FLAG_KEYS:
            if key in raw:
                setattr(self, key, bool(raw[key]))

    def _sanitize_text(self, text: str, max_tokens: int) -> str:
        return sanitize_sensor_text(text, self.settings, max_tokens=max_tokens)

    def _sanitize_snapshot(self, raw: dict[str, Any] | MinecraftSnapshot) -> MinecraftSnapshot:
        return sanitize_snapshot_dict(raw, text_sanitizer=self._sanitize_text)

    def apply_snapshot(self, raw: dict[str, Any] | MinecraftSnapshot) -> MinecraftSnapshot:
        """Sanitize and store a remote Mineflayer snapshot synchronously."""
        self._update_bridge_flags(raw)
        sanitized = self._sanitize_snapshot(raw)
        self.snapshot = sanitized
        self._has_snapshot = True
        return sanitized

    def apply_status(self, raw: dict[str, Any]) -> MinecraftSnapshot:
        """Apply bridge status flags and optional snapshot without altering _has_snapshot."""
        if not isinstance(raw, dict):
            return self.snapshot
        self._update_bridge_flags(raw)
        nested = raw.get("snapshot")
        if isinstance(nested, dict):
            sanitized = self._sanitize_snapshot(nested)
            self.snapshot = sanitized
            self._has_snapshot = True
            return sanitized
        stripped = {k: v for k, v in raw.items() if k not in _NON_SNAPSHOT_KEYS}
        snapshot_fields = {k: v for k, v in stripped.items() if k in _SNAPSHOT_FIELD_KEYS}
        if snapshot_fields:
            merged = {**self.snapshot.model_dump(), **snapshot_fields}
            sanitized = self._sanitize_snapshot(merged)
            self.snapshot = sanitized
            if sanitized.connected:
                self._has_snapshot = True
        return self.snapshot

    async def publish_milestone(
        self,
        event_type: str,
        payload: dict[str, Any] | None = None,
        importance: Literal["low", "normal", "high"] = "normal",
    ) -> MilestoneEvent | None:
        """Publish a sanitized MilestoneEvent via the attached WorldStateManager."""
        if self.world_state is None:
            return None
        macro_imp = downgrade_tactical_importance(event_type, importance)
        out_payload = enrich_mc_milestone_payload(
            event_type,
            payload if payload is not None else {},
            default_dimension=self.snapshot.dimension,
            text_sanitizer=self._sanitize_text,
        )
        return await self.world_state.publish_event(
            self.module_id,
            event_type,
            out_payload,
            importance=macro_imp,
        )

    async def update_snapshot(
        self,
        raw: dict[str, Any] | MinecraftSnapshot,
        *,
        milestone: dict[str, Any] | None = None,
    ) -> MinecraftSnapshot:
        """Sanitize snapshot, update local slot state, and publish milestone events."""
        prev = self.snapshot
        was_initialized = self._has_snapshot
        curr = self.apply_snapshot(raw)

        if self.world_state is not None:
            explicit = milestone or (raw.get("milestone") if isinstance(raw, dict) else None)
            exp_type = ""
            if isinstance(explicit, dict) and explicit.get("event_type"):
                imp_raw = explicit.get("importance", "normal")
                imp: Literal["low", "normal", "high"] = (
                    imp_raw if imp_raw in ("low", "normal", "high") else "normal"
                )
                exp_type = str(explicit["event_type"])
                await self.publish_milestone(
                    exp_type,
                    dict(explicit.get("payload") or {}),
                    importance=imp,
                )

            if not prev.connected and curr.connected and exp_type != "mc_connected":
                await self.publish_milestone(
                    "mc_connected",
                    {"dimension": curr.dimension, "activity": curr.activity},
                    importance="normal",
                )
            elif (
                was_initialized
                and prev.connected
                and not curr.connected
                and exp_type not in ("mc_disconnected", "mc_idle_disconnected")
            ):
                await self.publish_milestone(
                    "mc_disconnected",
                    {"activity": curr.activity},
                    importance="normal",
                )
            elif (
                prev.connected
                and curr.connected
                and prev.dimension
                and curr.dimension
                and prev.dimension != curr.dimension
                and exp_type != "dimension_changed"
            ):
                await self.publish_milestone(
                    "dimension_changed",
                    {"from": prev.dimension, "to": curr.dimension},
                    importance="normal",
                )

            if (
                curr.connected
                and curr.health is not None
                and prev.health is not None
                and (
                    (prev.health > 0 and curr.health <= 0) or (prev.health > 4 and curr.health <= 4)
                )
            ):
                await self.publish_milestone(
                    "mc_health_alert",
                    {"health": curr.health, "dimension": curr.dimension},
                    importance="normal",
                )
        return curr

    async def _raw_sensor_summary(self) -> str:
        snap = self.snapshot
        if not snap.connected:
            if self.bridge_ready:
                if not snap.activity or snap.activity == "待机":
                    return "MC躯干就绪(待机)"
                return f"MC待机 {snap.activity}".strip()
            if snap.activity:
                return "MC离线" if snap.activity == "离线" else f"MC离线 {snap.activity}".strip()
            return "MC离线" if self._has_snapshot else ""

        parts = ["MC在线"]
        if snap.dimension:
            parts.append(f"维度:{snap.dimension}")
        if snap.pos is not None:
            if isinstance(snap.pos, tuple):
                x, y, z = snap.pos
                parts.append(f"坐标:({_fmt_num(x)}, {_fmt_num(y)}, {_fmt_num(z)})")
            else:
                parts.append(f"坐标:{snap.pos}")
        if snap.health is not None:
            parts.append(f"生命:{_fmt_num(snap.health)}/20")
        if snap.activity:
            parts.append(f"正在:{snap.activity}")
        if snap.food is not None:
            parts.append(f"饱食:{_fmt_num(snap.food)}/20")
        if snap.nearby_entities:
            parts.append(f"附近:{','.join(snap.nearby_entities)}")
        if snap.recent_chat_or_sign:
            parts.append(f"见闻:{snap.recent_chat_or_sign}")
        if snap.combat_mode == "guard":
            parts.append(f"模式:护卫({snap.guard_target})" if snap.guard_target else "模式:护卫")
        if snap.time_of_day:
            parts.append(f"时段:{snap.time_of_day}")
        return " ".join(parts)

    def admin_status(self, request):
        return self.status_dict()

    def _serialize_pos(
        self, raw_pos: tuple[float, float, float] | str | None
    ) -> list[float] | str | None:
        return serialize_pos(raw_pos, text_sanitizer=self._sanitize_text)

    def status_dict(self) -> dict[str, Any]:
        """Return a strictly sanitized status dictionary for /admin and telemetry."""
        snap = self.snapshot
        return {
            "bridge_ready": bool(self.bridge_ready),
            "mc_enabled": bool(self.mc_enabled),
            "mc_configured": bool(self.mc_configured),
            "connected": bool(snap.connected),
            "paused": bool(self.paused),
            "dimension": normalize_dimension(snap.dimension, text_sanitizer=self._sanitize_text),
            "pos": self._serialize_pos(snap.pos),
            "health": snap.health,
            "food": snap.food,
            "active_task": sanitize_sensor_text(snap.active_task, self.settings, max_tokens=12),
            "activity": sanitize_sensor_text(snap.activity, self.settings, max_tokens=20),
            "nearby_entities": [
                clean
                for item in snap.nearby_entities[:5]
                if (clean := sanitize_sensor_text(item, self.settings, max_tokens=10))
            ],
            "nearby_players": [
                clean
                for item in snap.nearby_players[:6]
                if (clean := sanitize_sensor_text(item, self.settings, max_tokens=10))
            ],
            "recent_chat_or_sign": sanitize_sensor_text(
                snap.recent_chat_or_sign, self.settings, max_tokens=20
            ),
            "equipment": dict(snap.equipment),
            "inventory_summary": list(snap.inventory_summary[:16]),
            "free_slots": snap.free_slots,
            "safe_food_count": snap.safe_food_count,
            "in_water": bool(snap.in_water),
            "in_shelter": bool(snap.in_shelter),
            "sky_exposed": snap.sky_exposed,
            "sky_light": snap.sky_light,
            "combat_mode": snap.combat_mode,
            "guard_target": snap.guard_target,
            "time_of_day": snap.time_of_day,
            "nearby_resources": list(snap.nearby_resources[:12]),
            "reflex_modes": list(snap.reflex_modes[:8]),
            "last_death_pos": self._serialize_pos(snap.last_death_pos),
            "last_death_dimension": normalize_dimension(
                snap.last_death_dimension, text_sanitizer=self._sanitize_text
            ),
            "last_death_at": snap.last_death_at,
            "cave_entry_pos": self._serialize_pos(snap.cave_entry_pos),
            "wearing_gold_armor": bool(snap.wearing_gold_armor),
            "has_water_bucket": bool(snap.has_water_bucket),
            "updated_at": float(snap.updated_at),
        }

    async def dispatch_goal(self, ticket: dict[str, Any]) -> GoalResult:
        if not self.enabled:
            return GoalResult(ok=False, module_id=self.module_id, reason="module_disabled")
        action_type = str(ticket.get("action_type", "")).strip()
        if self.remote_dispatcher is None:
            if action_type == "status":
                return GoalResult(
                    ok=True,
                    module_id=self.module_id,
                    summary=await self.get_sensor_summary(),
                    artifacts={"connected": self.snapshot.connected},
                )
            return GoalResult(
                ok=False,
                module_id=self.module_id,
                summary=await self.get_sensor_summary(),
                reason=(
                    "remote_node_not_connected"
                    if not self.snapshot.connected
                    else "remote_dispatcher_unconfigured"
                ),
            )
        res = self.remote_dispatcher(ticket)
        if inspect.isawaitable(res):
            res = await res
        if isinstance(res, GoalResult):
            return GoalResult(
                ok=res.ok,
                module_id=self.module_id,
                summary=sanitize_sensor_text(res.summary, self.settings, max_tokens=90),
                artifacts=res.artifacts,
                reason=(
                    sanitize_sensor_text(res.reason, self.settings, max_tokens=20)
                    if res.reason is not None
                    else None
                ),
            )
        if isinstance(res, dict):
            summary = sanitize_sensor_text(
                str(res.get("summary", "")), self.settings, max_tokens=90
            )
            if not summary:
                summary = await self.get_sensor_summary()
            reason = (
                sanitize_sensor_text(str(res["reason"]), self.settings, max_tokens=20)
                if res.get("reason") is not None
                else None
            )
            return GoalResult(
                ok=res.get("ok") is True and res.get("accepted", True) is True,
                module_id=self.module_id,
                summary=summary,
                artifacts=dict(res.get("artifacts") or {}),
                reason=reason,
            )
        return GoalResult(
            ok=False,
            module_id=self.module_id,
            reason="mc_invalid_receipt",
            summary=await self.get_sensor_summary(),
        )
