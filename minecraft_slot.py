"""Minecraft Mineflayer capability slot (CN node, HIGH attention)."""

from __future__ import annotations

import inspect
import math
import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..config import Settings
from .actions import AUTONOMOUS, Action, ActionCall, NoArgs, Outcome
from .base import AttentionLevel, BaseModule, GoalResult, NodeRegion, sanitize_sensor_text

if TYPE_CHECKING:
    from ..world_state import MilestoneEvent, WorldStateManager


def _fmt_num(val: int | float) -> str:
    fval = float(val)
    return str(int(fval)) if fval.is_integer() else str(round(fval, 1))


def _normalize_pos(pos: Any, settings: Settings | None) -> tuple[float, float, float] | str | None:
    if pos is None:
        return None
    if isinstance(pos, dict) and all(k in pos for k in ("x", "y", "z")):
        try:
            vals = (pos["x"], pos["y"], pos["z"])
            if any(isinstance(v, bool) for v in vals):
                raise TypeError("bool_coord")
            x, y, z = float(vals[0]), float(vals[1]), float(vals[2])
            if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
                return (x, y, z)
        except (TypeError, ValueError):
            pass
        return sanitize_sensor_text(str(pos), settings, max_tokens=16) or None
    if isinstance(pos, (list, tuple)) and len(pos) == 3:
        try:
            if any(isinstance(v, bool) for v in pos):
                raise TypeError("bool_coord")
            x, y, z = float(pos[0]), float(pos[1]), float(pos[2])
            if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
                return (x, y, z)
        except (TypeError, ValueError):
            pass
        return sanitize_sensor_text(str(pos), settings, max_tokens=16) or None
    if isinstance(pos, str):
        cleaned = sanitize_sensor_text(pos, settings, max_tokens=16)
        return cleaned or None
    return sanitize_sensor_text(str(pos), settings, max_tokens=16) or None


def _normalize_dimension(raw: Any, settings: Settings | None) -> str:
    cleaned = sanitize_sensor_text(str(raw or ""), settings, max_tokens=12).strip()
    if cleaned.lower().startswith("minecraft:"):
        cleaned = cleaned[10:]
    return cleaned


_ITEM_ID_RE = re.compile(r"^[a-z0-9_]{1,48}\Z")
_INVENTORY_ENTRY_RE = re.compile(r"^[a-z0-9_]{1,48}:[1-9][0-9]{0,4}\Z")
_PLAYER_ID_RE = re.compile(r"^[A-Za-z0-9_]{1,16}\Z")
_EQUIPMENT_SLOTS = ("main_hand", "off_hand", "head", "chest", "legs", "feet")
_EMPTY_EQUIPMENT: dict[str, str] = {slot: "" for slot in _EQUIPMENT_SLOTS}
_VALID_TIME_OF_DAY = frozenset({"day", "sunset", "night", "sunrise"})
_VALID_REFLEX_MODES = frozenset(
    {
        "auto_eat",
        "shield_ready",
        "shield_raised",
        "auto_torch",
        "sheltered",
        "combat_retreat",
        "evade_active",
        "hazard_fire",
        "hazard_water",
        "hazard_lava",
        "hazard_suffocation",
        "hazard_void",
        "hazard_freeze",
        "hazard_contact",
        "hazard_powder_snow",
        "hazard_cactus",
        "hazard_berry_bush",
        "unstuck_blacklist",
    }
)


def _normalize_item_id(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = raw.strip().lower()
    if cleaned.startswith("minecraft:"):
        cleaned = cleaned[10:]
    return cleaned if _ITEM_ID_RE.fullmatch(cleaned) else ""


def _sanitize_equipment(raw: Any, *, connected: bool) -> dict[str, str]:
    out = dict(_EMPTY_EQUIPMENT)
    if not connected or not isinstance(raw, dict):
        return out
    for slot in _EQUIPMENT_SLOTS:
        out[slot] = _normalize_item_id(raw.get(slot))
    return out


def _sanitize_inventory_summary(raw: Any, *, connected: bool) -> list[str]:
    if not connected or not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for entry in raw:
        if len(out) >= 16:
            break
        if not isinstance(entry, str):
            continue
        stripped = entry.strip()
        item_part, sep, count_part = stripped.rpartition(":")
        if not sep:
            continue
        clean_item = _normalize_item_id(item_part)
        if not clean_item or clean_item in seen:
            continue
        formatted = f"{clean_item}:{count_part.strip()}"
        if _INVENTORY_ENTRY_RE.fullmatch(formatted):
            seen.add(clean_item)
            out.append(formatted)
    return out


def _sanitize_time_of_day(
    raw: Any, *, connected: bool
) -> Literal["", "day", "sunset", "night", "sunrise"]:
    if not connected or not isinstance(raw, str):
        return ""
    cleaned = raw.strip().lower()
    if cleaned == "day":
        return "day"
    if cleaned == "sunset":
        return "sunset"
    if cleaned == "night":
        return "night"
    if cleaned == "sunrise":
        return "sunrise"
    return ""


def _sanitize_nearby_resources(raw: Any, *, connected: bool) -> list[str]:
    if not connected or not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for entry in raw:
        if len(out) >= 12:
            break
        clean = _normalize_item_id(entry)
        if not clean or clean in seen:
            continue
        seen.add(clean)
        out.append(clean)
    return out


def _sanitize_reflex_modes(raw: Any, *, connected: bool) -> list[str]:
    if not connected or not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for entry in raw:
        if len(out) >= 8:
            break
        if not isinstance(entry, str):
            continue
        clean = entry.strip().lower()
        if clean in _VALID_REFLEX_MODES and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


_BRIDGE_FLAG_KEYS = ("bridge_ready", "mc_enabled", "mc_configured", "paused")
_NON_SNAPSHOT_KEYS = frozenset(
    {
        "bridge_ready",
        "mc_enabled",
        "mc_configured",
        "paused",
        "phase",
        "snapshot",
        "milestone",
        "reason",
        "accepted",
        "ok",
    }
)
_SNAPSHOT_FIELD_KEYS = frozenset(
    {
        "connected",
        "dimension",
        "pos",
        "health",
        "food",
        "activity",
        "active_task",
        "nearby_entities",
        "nearby_players",
        "recent_chat_or_sign",
        "equipment",
        "inventory_summary",
        "free_slots",
        "safe_food_count",
        "in_water",
        "in_shelter",
        "sky_exposed",
        "sky_light",
        "combat_mode",
        "guard_target",
        "time_of_day",
        "nearby_resources",
        "reflex_modes",
        "last_death_pos",
        "last_death_dimension",
        "last_death_at",
        "cave_entry_pos",
        "wearing_gold_armor",
        "has_water_bucket",
        "updated_at",
    }
)


class MinecraftSnapshot(BaseModel):
    """Sanitized snapshot of the remote CN Mineflayer agent."""

    model_config = ConfigDict(extra="forbid")

    connected: bool = False
    dimension: str = ""
    pos: tuple[float, float, float] | str | None = None
    health: float | None = Field(default=None, ge=0)
    food: float | None = Field(default=None, ge=0)
    active_task: str = ""
    activity: str = ""
    nearby_entities: list[str] = Field(default_factory=list)
    nearby_players: tuple[str, ...] = ()
    recent_chat_or_sign: str = ""
    equipment: dict[str, str] = Field(default_factory=lambda: dict(_EMPTY_EQUIPMENT))
    inventory_summary: list[str] = Field(default_factory=list, max_length=16)
    free_slots: int | None = Field(default=None, ge=0, le=36)
    safe_food_count: int | None = Field(default=None, ge=0, le=2304)
    in_water: bool = False
    in_shelter: bool = False
    sky_exposed: bool | None = None
    sky_light: int | None = Field(default=None, ge=0, le=15)
    combat_mode: Literal["evade", "guard"] = "evade"
    guard_target: str = Field(default="", max_length=16)
    time_of_day: Literal["", "day", "sunset", "night", "sunrise"] = ""
    nearby_resources: list[str] = Field(default_factory=list, max_length=12)
    reflex_modes: list[str] = Field(default_factory=list, max_length=8)
    last_death_pos: tuple[float, float, float] | str | None = None
    last_death_dimension: str = ""
    last_death_at: float | None = Field(default=None, ge=0)
    cave_entry_pos: tuple[float, float, float] | str | None = None
    wearing_gold_armor: bool = False
    has_water_bucket: bool = False
    updated_at: float = 0.0

    @field_validator("equipment")
    @classmethod
    def _validate_equipment(cls, value: dict[str, str]) -> dict[str, str]:
        if not isinstance(value, dict):
            raise ValueError("invalid_equipment")
        if set(value) - set(_EQUIPMENT_SLOTS):
            raise ValueError("unknown_equipment_slot")
        normalized: dict[str, str] = {}
        for slot in _EQUIPMENT_SLOTS:
            raw_item = value.get(slot, "")
            if not isinstance(raw_item, str):
                raise ValueError("invalid_equipment_item")
            if raw_item and not _ITEM_ID_RE.fullmatch(raw_item):
                raise ValueError("invalid_equipment_item")
            normalized[slot] = raw_item
        return normalized

    @field_validator("inventory_summary")
    @classmethod
    def _validate_inventory_summary(cls, value: list[str]) -> list[str]:
        if len(value) > 16:
            raise ValueError("inventory_summary_too_long")
        for entry in value:
            if not isinstance(entry, str) or not _INVENTORY_ENTRY_RE.fullmatch(entry):
                raise ValueError("invalid_inventory_entry")
        return value

    @field_validator("free_slots", "safe_food_count", "sky_light", "last_death_at", mode="before")
    @classmethod
    def _reject_bool_numeric(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("numeric_bool_forbidden")
        return value

    @field_validator("guard_target")
    @classmethod
    def _validate_guard_target(cls, value: str) -> str:
        if value and not _PLAYER_ID_RE.fullmatch(value):
            raise ValueError("invalid_guard_target")
        return value

    @field_validator("nearby_resources")
    @classmethod
    def _validate_nearby_resources(cls, value: list[str]) -> list[str]:
        if len(value) > 12:
            raise ValueError("nearby_resources_too_long")
        for entry in value:
            if not isinstance(entry, str) or not _ITEM_ID_RE.fullmatch(entry):
                raise ValueError("invalid_nearby_resource")
        return value

    @field_validator("reflex_modes")
    @classmethod
    def _validate_reflex_modes(cls, value: list[str]) -> list[str]:
        if len(value) > 8:
            raise ValueError("reflex_modes_too_long")
        for entry in value:
            if not isinstance(entry, str) or entry not in _VALID_REFLEX_MODES:
                raise ValueError("invalid_reflex_mode")
        return value


class ConnectArgs(NoArgs):
    intent: str = Field(default="", max_length=80)


class DisconnectArgs(NoArgs):
    sleep_server: bool | None = None


class BuildArgs(NoArgs):
    topic: str = Field(default="", max_length=80)


class BlockArgs(NoArgs):
    block_type: str = Field(default="", max_length=48, pattern=r"^[a-z0-9_:]*$")
    count: int = Field(default=1, ge=1, le=8)


class MineArgs(NoArgs):
    block_type: str = Field(default="", max_length=48, pattern=r"^[a-z0-9_:]*$")
    count: int = Field(default=1, ge=1, le=16)
    mode: Literal["vein", "staircase", "branch"] = "vein"
    target_y: int | None = Field(default=None, ge=-64, le=320)


class CraftArgs(NoArgs):
    item_name: str = Field(min_length=1, max_length=64)
    count: int = Field(default=1, ge=1, le=16)

    @field_validator("item_name")
    @classmethod
    def _validate_item_name(cls, value: str) -> str:
        cleaned = _normalize_item_id(value)
        if not cleaned:
            raise ValueError("invalid_item_name")
        return cleaned


class AcquireArgs(CraftArgs):
    """Arguments for 0-Token recursive resource gathering & crafting (`mc.acquire`)."""


class SmeltArgs(NoArgs):
    item_name: str = Field(default="", max_length=64)
    count: int = Field(default=1, ge=1, le=16)
    fuel_name: str = Field(default="", max_length=64)
    mode: Literal["smelt", "collect", "status"] = "smelt"

    @field_validator("item_name")
    @classmethod
    def _validate_item_name(cls, value: str) -> str:
        if not value.strip():
            return ""
        cleaned = _normalize_item_id(value)
        if not cleaned:
            raise ValueError("invalid_item_name")
        return cleaned

    @field_validator("fuel_name")
    @classmethod
    def _validate_fuel_name(cls, value: str) -> str:
        if not value.strip():
            return ""
        cleaned = _normalize_item_id(value)
        if not cleaned:
            raise ValueError("invalid_fuel_name")
        return cleaned

    @model_validator(mode="after")
    def _require_item_for_smelt(self) -> SmeltArgs:
        if self.mode == "smelt" and not self.item_name:
            raise ValueError("invalid_item_name")
        return self


class HuntArgs(NoArgs):
    target_mob: str = Field(default="", max_length=32)
    count: int = Field(default=1, ge=1, le=3)

    @field_validator("target_mob")
    @classmethod
    def _validate_target_mob(cls, value: str) -> str:
        if not value.strip():
            return ""
        cleaned = _normalize_item_id(value)
        if not cleaned:
            raise ValueError("invalid_target_mob")
        return cleaned


class AttackArgs(NoArgs):
    target_mob: str = Field(default="", max_length=32)
    count: int = Field(default=1, ge=1, le=5)
    max_distance: float | None = Field(default=None, ge=4.0, le=32.0)

    @field_validator("target_mob")
    @classmethod
    def _validate_target_mob(cls, value: str) -> str:
        if not value.strip():
            return ""
        cleaned = _normalize_item_id(value)
        if not cleaned:
            raise ValueError("invalid_target_mob")
        return cleaned


class ChestArgs(NoArgs):
    mode: Literal["deposit", "withdraw", "inspect"] = "deposit"
    item_name: str = Field(default="", max_length=64)
    count: int = Field(default=16, ge=1, le=64)

    @field_validator("item_name")
    @classmethod
    def _validate_item_name(cls, value: str) -> str:
        if not value.strip():
            return ""
        cleaned = _normalize_item_id(value)
        if not cleaned:
            raise ValueError("invalid_item_name")
        return cleaned


class DropJunkArgs(NoArgs):
    max_stacks: int | None = Field(default=None, ge=1, le=12)


class PlaceArgs(NoArgs):
    item_name: str = Field(min_length=1, max_length=64)
    x: float | None = Field(default=None, ge=-30000000, le=30000000)
    y: float | None = Field(default=None, ge=-2048, le=2048)
    z: float | None = Field(default=None, ge=-30000000, le=30000000)

    @field_validator("item_name")
    @classmethod
    def _validate_item_name(cls, value: str) -> str:
        cleaned = _normalize_item_id(value)
        if not cleaned:
            raise ValueError("invalid_item_name")
        return cleaned


class GiveArgs(NoArgs):
    target_player: str = Field(pattern=r"^[A-Za-z0-9_]{1,16}$")
    item_name: str = Field(min_length=1, max_length=64)
    count: int = Field(default=1, ge=1, le=64)

    @field_validator("item_name")
    @classmethod
    def _validate_item_name(cls, value: str) -> str:
        cleaned = _normalize_item_id(value)
        if not cleaned:
            raise ValueError("invalid_item_name")
        return cleaned


class ShelterArgs(NoArgs):
    mode: Literal["auto", "enter", "exit"] = "auto"


class GuardArgs(NoArgs):
    target_player: str = Field(default="", max_length=16)

    @field_validator("target_player")
    @classmethod
    def _validate_target_player(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned and not _PLAYER_ID_RE.fullmatch(cleaned):
            raise ValueError("invalid_target_player")
        return cleaned


class FarmArgs(NoArgs):
    mode: Literal["auto", "harvest", "plant", "till"] = "auto"
    crop: str = Field(default="", max_length=48)
    count: int = Field(default=8, ge=1, le=16)
    radius: int | None = Field(default=None, ge=2, le=24)

    @field_validator("crop")
    @classmethod
    def _validate_crop(cls, value: str) -> str:
        if not value.strip():
            return ""
        cleaned = _normalize_item_id(value)
        if not cleaned:
            raise ValueError("invalid_crop")
        return cleaned


class InteractArgs(NoArgs):
    mode: Literal[
        "fill_water",
        "place_water",
        "pickup_water",
        "light_portal",
        "enter_portal",
        "throw_eye",
        "reclaim_bed",
        "reclaim_station",
    ]
    item_name: str = Field(default="", max_length=64)
    station_type: str = Field(default="", max_length=64)
    x: float | None = Field(default=None, ge=-30000000, le=30000000)
    y: float | None = Field(default=None, ge=-2048, le=2048)
    z: float | None = Field(default=None, ge=-30000000, le=30000000)

    @field_validator("item_name", "station_type")
    @classmethod
    def _validate_item_name(cls, value: str) -> str:
        if not value.strip():
            return ""
        cleaned = _normalize_item_id(value)
        if not cleaned:
            raise ValueError("invalid_item_name")
        return cleaned


class PositionArgs(NoArgs):
    x: float = Field(ge=-30000000, le=30000000)
    y: float | None = Field(default=None, ge=-2048, le=2048)
    z: float = Field(ge=-30000000, le=30000000)
    xz_only: bool = False
    max_distance: float | None = Field(default=None, ge=1.0, le=2048.0)

    @model_validator(mode="after")
    def _require_y_unless_xz_only(self) -> PositionArgs:
        if not self.xz_only and self.y is None:
            raise ValueError("missing_y_coordinate")
        return self


class FollowArgs(NoArgs):
    target_player: str = Field(pattern=r"^[A-Za-z0-9_]{1,16}$")


class ChatArgs(NoArgs):
    message: str = Field(min_length=1, max_length=120)

    @field_validator("message")
    @classmethod
    def _validate_message(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("empty_chat_message")
        if cleaned.startswith("/"):
            raise ValueError("mc_command_forbidden")
        return cleaned


_EFFORTFUL_VERBS = frozenset(
    {
        "explore",
        "goto",
        "mine",
        "gather",
        "craft",
        "acquire",
        "smelt",
        "hunt",
        "attack",
        "sleep",
        "chest",
        "drop_junk",
        "place",
        "give",
        "shelter",
        "farm",
        "interact",
        "follow",
    }
)
_OWNER_CHAT_VERBS = frozenset({"connect", "disconnect"})
_MACRO_PLANNER_VERBS = frozenset({"build_plan"})
_MICRO_GAME_VERBS = frozenset(
    {
        "explore",
        "mine",
        "gather",
        "craft",
        "acquire",
        "smelt",
        "hunt",
        "attack",
        "farm",
        "interact",
        "sleep",
        "chest",
        "drop_junk",
        "place",
        "give",
        "shelter",
        "guard",
        "evade",
        "goto",
        "follow",
        "chat",
        "observe",
        "look_signs",
        "stop",
        "idle",
    }
)
_ADMIN_ONLY_VERBS = frozenset({"status", "pause", "resume"})
_TACTICAL_MC_EVENTS = frozenset(
    {
        "mc_health_alert",
        "mc_death",
        "mc_creeper_alert",
        "mc_combat_retreat",
        "mc_low_food",
    }
)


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
            "gather": ("在游戏里收集指定资源方块", BlockArgs),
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
                elif res.reason in {
                    "mc_rpc_timeout",
                    "mc_invalid_response",
                    "node_rpc_timeout",
                    "node_disconnected",
                    "mc_invalid_receipt",
                    "node_invalid_response",
                    "mc_bridge_timeout",
                    "mc_bridge_disconnected",
                    "mc_bridge_invalid_response",
                    "node_rpc_failed",
                }:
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

    def _sanitize_snapshot(self, raw: dict[str, Any] | MinecraftSnapshot) -> MinecraftSnapshot:
        raw_dict = raw.model_dump() if isinstance(raw, MinecraftSnapshot) else dict(raw)
        if isinstance(raw_dict.get("snapshot"), dict) and not any(
            k in raw_dict for k in _SNAPSHOT_FIELD_KEYS
        ):
            source = dict(raw_dict["snapshot"])
        else:
            source = raw_dict
        data = {k: v for k, v in source.items() if k not in _NON_SNAPSHOT_KEYS}
        connected = bool(data.get("connected", False))
        dimension = _normalize_dimension(data.get("dimension"), self.settings)
        pos = _normalize_pos(data.get("pos"), self.settings) if connected else None

        raw_health = data.get("health")
        health = (
            float(raw_health)
            if connected
            and isinstance(raw_health, (int, float))
            and not isinstance(raw_health, bool)
            and math.isfinite(float(raw_health))
            and float(raw_health) >= 0
            else None
        )
        raw_food = data.get("food")
        food = (
            float(raw_food)
            if connected
            and isinstance(raw_food, (int, float))
            and not isinstance(raw_food, bool)
            and math.isfinite(float(raw_food))
            and float(raw_food) >= 0
            else None
        )
        activity = sanitize_sensor_text(
            str(data.get("activity") or ""), self.settings, max_tokens=20
        )

        raw_entities = data.get("nearby_entities") or []
        entities: list[str] = []
        if connected:
            if isinstance(raw_entities, (list, tuple)):
                for item in raw_entities[:5]:
                    clean_item = sanitize_sensor_text(str(item), self.settings, max_tokens=10)
                    if clean_item:
                        entities.append(clean_item)
            elif isinstance(raw_entities, str) and raw_entities.strip():
                clean_item = sanitize_sensor_text(raw_entities, self.settings, max_tokens=12)
                if clean_item:
                    entities.append(clean_item)

        raw_players = data.get("nearby_players") or []
        players: list[str] = []
        if connected:
            if isinstance(raw_players, (list, tuple)):
                for item in raw_players[:6]:
                    clean_player = sanitize_sensor_text(str(item), self.settings, max_tokens=10)
                    if clean_player and clean_player not in players:
                        players.append(clean_player)
            elif isinstance(raw_players, str) and raw_players.strip():
                clean_player = sanitize_sensor_text(raw_players, self.settings, max_tokens=10)
                if clean_player:
                    players.append(clean_player)

        raw_chat = data.get("recent_chat_or_sign")
        if isinstance(raw_chat, (list, tuple)):
            joined = " / ".join(str(x) for x in raw_chat if x is not None)
        else:
            joined = str(raw_chat or "")
        recent_chat_or_sign = sanitize_sensor_text(joined, self.settings, max_tokens=20)

        raw_ts = data.get("updated_at")
        updated_at = (
            float(raw_ts)
            if isinstance(raw_ts, (int, float))
            and not isinstance(raw_ts, bool)
            and math.isfinite(float(raw_ts))
            else time.time()
        )
        active_task = (
            sanitize_sensor_text(str(data.get("active_task") or ""), self.settings, max_tokens=12)[
                :24
            ]
            .strip()
            .lower()
            if connected
            else ""
        )
        equipment = _sanitize_equipment(data.get("equipment"), connected=connected)
        inventory_summary = _sanitize_inventory_summary(
            data.get("inventory_summary"), connected=connected
        )
        raw_free = data.get("free_slots")
        free_slots = (
            raw_free
            if connected
            and isinstance(raw_free, int)
            and not isinstance(raw_free, bool)
            and 0 <= raw_free <= 36
            else None
        )
        raw_safe_food = data.get("safe_food_count")
        safe_food_count = (
            raw_safe_food
            if connected
            and isinstance(raw_safe_food, int)
            and not isinstance(raw_safe_food, bool)
            and 0 <= raw_safe_food <= 2304
            else None
        )
        in_water = bool(data.get("in_water")) if connected else False
        in_shelter = bool(data.get("in_shelter")) if connected else False
        raw_sky_exposed = data.get("sky_exposed")
        sky_exposed = raw_sky_exposed if connected and isinstance(raw_sky_exposed, bool) else None
        raw_sky_light = data.get("sky_light")
        sky_light = (
            raw_sky_light
            if connected
            and isinstance(raw_sky_light, int)
            and not isinstance(raw_sky_light, bool)
            and 0 <= raw_sky_light <= 15
            else None
        )
        raw_mode = data.get("combat_mode")
        combat_mode: Literal["evade", "guard"] = "guard" if raw_mode == "guard" else "evade"
        raw_guard_target = data.get("guard_target")
        guard_target = (
            raw_guard_target.strip()
            if connected
            and combat_mode == "guard"
            and isinstance(raw_guard_target, str)
            and _PLAYER_ID_RE.fullmatch(raw_guard_target.strip())
            else ""
        )
        time_of_day = _sanitize_time_of_day(data.get("time_of_day"), connected=connected)
        nearby_resources = _sanitize_nearby_resources(
            data.get("nearby_resources"), connected=connected
        )
        reflex_modes = _sanitize_reflex_modes(data.get("reflex_modes"), connected=connected)
        last_death_pos = (
            _normalize_pos(data.get("last_death_pos"), self.settings) if connected else None
        )
        last_death_dimension = (
            _normalize_dimension(data.get("last_death_dimension"), self.settings)
            if connected
            else ""
        )
        raw_death_at = data.get("last_death_at")
        last_death_at = (
            float(raw_death_at)
            if connected
            and isinstance(raw_death_at, (int, float))
            and not isinstance(raw_death_at, bool)
            and math.isfinite(float(raw_death_at))
            and float(raw_death_at) >= 0
            else None
        )
        cave_entry_pos = (
            _normalize_pos(data.get("cave_entry_pos"), self.settings) if connected else None
        )
        wearing_gold_armor = bool(data.get("wearing_gold_armor")) if connected else False
        has_water_bucket = bool(data.get("has_water_bucket")) if connected else False

        return MinecraftSnapshot(
            connected=connected,
            dimension=dimension,
            pos=pos,
            health=health,
            food=food,
            activity=activity,
            active_task=active_task,
            nearby_entities=entities,
            nearby_players=tuple(players),
            recent_chat_or_sign=recent_chat_or_sign,
            equipment=equipment,
            inventory_summary=inventory_summary,
            free_slots=free_slots,
            safe_food_count=safe_food_count,
            in_water=in_water,
            in_shelter=in_shelter,
            sky_exposed=sky_exposed,
            sky_light=sky_light,
            combat_mode=combat_mode,
            guard_target=guard_target,
            time_of_day=time_of_day,
            nearby_resources=nearby_resources,
            reflex_modes=reflex_modes,
            last_death_pos=last_death_pos,
            last_death_dimension=last_death_dimension,
            last_death_at=last_death_at,
            cave_entry_pos=cave_entry_pos,
            wearing_gold_armor=wearing_gold_armor,
            has_water_bucket=has_water_bucket,
            updated_at=updated_at,
        )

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
        macro_imp: Literal["low", "normal", "high"] = (
            "normal" if event_type in _TACTICAL_MC_EVENTS and importance == "high" else importance
        )
        return await self.world_state.publish_event(
            self.module_id,
            event_type,
            payload if payload is not None else {},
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
            if isinstance(explicit, dict) and explicit.get("event_type"):
                imp = explicit.get("importance", "normal")
                if imp not in ("low", "normal", "high"):
                    imp = "normal"
                await self.publish_milestone(
                    str(explicit["event_type"]),
                    dict(explicit.get("payload") or {}),
                    importance=imp,
                )
            elif not prev.connected and curr.connected:
                await self.publish_milestone(
                    "mc_connected",
                    {"dimension": curr.dimension, "activity": curr.activity},
                    importance="normal",
                )
            elif was_initialized and prev.connected and not curr.connected:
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
        if isinstance(raw_pos, tuple):
            return [float(v) for v in raw_pos]
        if isinstance(raw_pos, str):
            return sanitize_sensor_text(raw_pos, self.settings, max_tokens=16) or None
        return None

    def status_dict(self) -> dict[str, Any]:
        """Return a strictly sanitized status dictionary for /admin and telemetry."""
        snap = self.snapshot
        return {
            "bridge_ready": bool(self.bridge_ready),
            "mc_enabled": bool(self.mc_enabled),
            "mc_configured": bool(self.mc_configured),
            "connected": bool(snap.connected),
            "paused": bool(self.paused),
            "dimension": _normalize_dimension(snap.dimension, self.settings),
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
            "last_death_dimension": _normalize_dimension(snap.last_death_dimension, self.settings),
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
