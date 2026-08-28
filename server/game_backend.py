import base64
import json
import os
import re
import secrets
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import bcrypt
import jwt
import psycopg
import redis
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg.rows import dict_row
from pydantic import BaseModel, Field, field_validator

router = APIRouter()
bearer = HTTPBearer(auto_error=False)
SESSION_SECONDS = 7 * 24 * 60 * 60
USERNAME_PATTERN = re.compile(r"^[\w\u4e00-\u9fff]{3,24}$", re.UNICODE)
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", "/var/lib/pet-battle/uploads"))


GEAR_CATALOG = [
    {"id": "leaf-crown", "name": "嫩叶头冠", "slot": "head", "rarity": "普通", "icon": "🌿", "bonus": {"hp": 8}},
    {"id": "runner-band", "name": "追风发带", "slot": "head", "rarity": "稀有", "icon": "🎗️", "bonus": {"speed": 6, "crit": 0.02}},
    {"id": "star-goggles", "name": "星光护目镜", "slot": "head", "rarity": "史诗", "icon": "🥽", "bonus": {"attack": 5, "crit": 0.04}},
    {"id": "cotton-vest", "name": "云朵背心", "slot": "body", "rarity": "普通", "icon": "☁️", "bonus": {"defense": 4}},
    {"id": "trail-cloak", "name": "远行披风", "slot": "body", "rarity": "稀有", "icon": "🧣", "bonus": {"hp": 12, "defense": 4}},
    {"id": "guardian-coat", "name": "守护战衣", "slot": "body", "rarity": "史诗", "icon": "🦺", "bonus": {"hp": 18, "defense": 7}},
    {"id": "bell-charm", "name": "铃铛挂件", "slot": "charm", "rarity": "普通", "icon": "🔔", "bonus": {"speed": 3}},
    {"id": "lucky-cookie", "name": "幸运饼干", "slot": "charm", "rarity": "稀有", "icon": "🍪", "bonus": {"crit": 0.03, "dodge": 0.02}},
    {"id": "moon-medal", "name": "月光勋章", "slot": "charm", "rarity": "史诗", "icon": "🌙", "bonus": {"attack": 6, "speed": 4}},
]
GEAR_BY_ID = {gear["id"]: gear for gear in GEAR_CATALOG}
ADVENTURE_STAGES = {
    "park": {"energy": 1, "power": 120, "coins": 80, "xp": 28, "rarity_boost": 0.0, "skill_chance": 0.22},
    "market": {"energy": 2, "power": 155, "coins": 140, "xp": 48, "rarity_boost": 0.02, "skill_chance": 0.40},
    "ruins": {"energy": 3, "power": 195, "coins": 200, "xp": 78, "rarity_boost": 0.05, "skill_chance": 0.57},
}

SPECIES_BASE_STATS = {
    "cat": {"hp": 104, "attack": 32, "defense": 20, "speed": 31, "crit": 0.08, "dodge": 0.05},
    "dog": {"hp": 118, "attack": 29, "defense": 24, "speed": 25, "crit": 0.06, "dodge": 0.03},
    "bird": {"hp": 92, "attack": 30, "defense": 17, "speed": 36, "crit": 0.09, "dodge": 0.07},
    "rabbit": {"hp": 101, "attack": 26, "defense": 21, "speed": 34, "crit": 0.06, "dodge": 0.08},
    "rodent": {"hp": 98, "attack": 28, "defense": 19, "speed": 33, "crit": 0.08, "dodge": 0.07},
    "reptile": {"hp": 112, "attack": 29, "defense": 29, "speed": 19, "crit": 0.05, "dodge": 0.02},
}

CAT_BREED_BONUSES = {
    "lihua": {"speed": 2, "defense": 1},
    "calico": {"crit": 0.01, "dodge": 0.01},
    "orange": {"hp": 6},
    "tuxedo": {"speed": 3},
    "black": {"dodge": 0.02},
    "white": {"crit": 0.02},
    "british-shorthair": {"hp": 4, "defense": 2},
    "american-shorthair": {"attack": 2, "hp": 2},
    "ragdoll": {"hp": 5, "defense": 1},
    "siamese": {"speed": 2, "crit": 0.01},
    "maine-coon": {"hp": 7, "speed": -1},
    "sphynx": {"speed": 4, "defense": -1},
    "other-cat": {},
}

PERSONALITY_PASSIVES = [
    {"id": "personality-brave", "name": "勇敢好胜", "description": "攻击 +5", "bonus": {"attack": 5}, "slot": "personality"},
    {"id": "personality-calm", "name": "沉着冷静", "description": "防御 +5", "bonus": {"defense": 5}, "slot": "personality"},
    {"id": "personality-curious", "name": "好奇探索", "description": "速度 +5", "bonus": {"speed": 5}, "slot": "personality"},
    {"id": "personality-clever", "name": "聪敏机灵", "description": "暴击率 +4%", "bonus": {"crit": 0.04}, "slot": "personality"},
]
BOND_PASSIVES = [
    {"id": "bond-trust", "name": "无条件信任", "description": "生命 +10、防御 +2", "bonus": {"hp": 10, "defense": 2}, "slot": "bond"},
    {"id": "bond-guardian", "name": "彼此守护", "description": "防御 +4、攻击 +2", "bonus": {"defense": 4, "attack": 2}, "slot": "bond"},
    {"id": "bond-adventure", "name": "远行默契", "description": "速度 +4", "bonus": {"speed": 4}, "slot": "bond"},
    {"id": "bond-heartbeat", "name": "心跳共鸣", "description": "暴击率 +3%、生命 +5", "bonus": {"crit": 0.03, "hp": 5}, "slot": "bond"},
]
SPECIES_PASSIVES = {
    "cat": [("cat-night", "夜行猎手", "暴击率 +6%", {"crit": 0.06}), ("cat-agile", "轻盈步伐", "速度 +8", {"speed": 8}), ("cat-nine", "九命韧性", "生命 +18", {"hp": 18})],
    "dog": [("dog-loyal", "忠诚守护", "生命 +14、防御 +4", {"hp": 14, "defense": 4}), ("dog-track", "敏锐追踪", "速度 +7", {"speed": 7}), ("dog-bite", "有力咬合", "攻击 +7", {"attack": 7})],
    "bird": [("bird-flight", "凌空飞羽", "闪避率 +7%", {"dodge": 0.07}), ("bird-eye", "鹰眼锁定", "暴击率 +7%", {"crit": 0.07}), ("bird-dive", "俯冲突袭", "攻击 +7、速度 +3", {"attack": 7, "speed": 3})],
    "rabbit": [("rabbit-foot", "幸运兔脚", "暴击率 +5%、闪避率 +3%", {"crit": 0.05, "dodge": 0.03}), ("rabbit-hop", "疾速跳跃", "速度 +10", {"speed": 10}), ("rabbit-burrow", "洞穴专家", "防御 +7", {"defense": 7})],
    "rodent": [("rodent-stash", "囤积本能", "生命 +16", {"hp": 16}), ("rodent-teeth", "门齿打磨", "攻击 +7", {"attack": 7}), ("rodent-tiny", "小巧身形", "闪避率 +7%", {"dodge": 0.07})],
    "reptile": [("reptile-scale", "坚韧鳞片", "防御 +9", {"defense": 9}), ("reptile-cold", "冷静伏击", "暴击率 +7%", {"crit": 0.07}), ("reptile-tail", "摆尾反制", "攻击 +5、防御 +3", {"attack": 5, "defense": 3})],
}
SPECIES_PASSIVES = {
    species: [{"id": item[0], "name": item[1], "description": item[2], "bonus": item[3], "slot": "species"} for item in items]
    for species, items in SPECIES_PASSIVES.items()
}

SKILL_CATALOG = {
    "cat": [("cat-paw", "迅影连爪", "猫科专属的轻快连击。", "quick", 0, "初始", "🐾"), ("cat-moon", "月下扑袭", "积蓄力量后发动高暴发扑击。", "power", 50, "稀有", "🌙"), ("cat-nine-lives", "九命架势", "蜷身卸力，降低本回合伤害。", "guard", 0, "史诗", "🧶")],
    "dog": [("dog-charge", "忠勇冲锋", "犬科专属的正面冲击。", "quick", 0, "初始", "🦴"), ("dog-fang", "追猎獠牙", "锁定目标后发动强力咬合。", "power", 50, "稀有", "⚡"), ("dog-guardian", "忠诚守护", "挺身护卫，降低本回合伤害。", "guard", 0, "史诗", "🛡️")],
    "bird": [("bird-feather", "飞羽急袭", "鸟类专属的高速俯冲。", "quick", 0, "初始", "🪶"), ("bird-tempest", "风暴俯冲", "借助气流发动猛烈坠击。", "power", 50, "稀有", "🌪️"), ("bird-wing", "羽翼屏障", "收拢羽翼抵挡来袭。", "guard", 0, "史诗", "🪽")],
    "rabbit": [("rabbit-kick", "跃步蹬击", "兔类专属的灵巧蹬击。", "quick", 0, "初始", "🥕"), ("rabbit-comet", "彗星后蹬", "蓄力跃起后重击目标。", "power", 50, "稀有", "☄️"), ("rabbit-burrow", "藏身洞穴", "借助地形避开猛烈攻击。", "guard", 0, "史诗", "🕳️")],
    "rodent": [("rodent-nibble", "灵牙速咬", "鼠类专属的快速啃咬。", "quick", 0, "初始", "🌰"), ("rodent-barrage", "坚果连弹", "把囤积的能量一次释放。", "power", 50, "稀有", "💥"), ("rodent-hide", "颊囊护体", "缩起身体抵挡本回合伤害。", "guard", 0, "史诗", "🐹")],
    "reptile": [("reptile-tail", "鳞尾横扫", "爬宠专属的迅捷摆尾。", "quick", 0, "初始", "🦎"), ("reptile-ambush", "日蚀伏击", "潜伏蓄能后发动致命突袭。", "power", 50, "稀有", "🌘"), ("reptile-scales", "坚鳞壁垒", "以鳞甲抵挡本回合伤害。", "guard", 0, "史诗", "🐉")],
}
SKILL_CATALOG = {
    species: [{"id": item[0], "speciesId": species, "name": item[1], "description": item[2], "move": item[3], "energyCost": item[4], "rarity": item[5], "icon": item[6]} for item in items]
    for species, items in SKILL_CATALOG.items()
}


def roll_innate_passives(species: str) -> list[dict[str, Any]]:
    if species not in SPECIES_PASSIVES:
        raise HTTPException(422, "暂不支持这个宠物物种")
    return [secrets.choice(SPECIES_PASSIVES[species]), secrets.choice(PERSONALITY_PASSIVES), secrets.choice(BOND_PASSIVES)]


def starter_skills(species: str) -> list[dict[str, Any]]:
    if species not in SKILL_CATALOG:
        raise HTTPException(422, "暂不支持这个宠物物种")
    return [skill for skill in SKILL_CATALOG[species] if skill["rarity"] == "初始"]


def experience_to_next(level: int) -> int:
    return 80 + level * 40


def apply_experience(level: int, experience: int, gained: int) -> tuple[int, int, int]:
    levels_gained = 0
    experience += max(0, gained)
    while level < 100 and experience >= experience_to_next(level):
        experience -= experience_to_next(level)
        level += 1
        levels_gained += 1
    if level >= 100:
        experience = 0
    return level, experience, levels_gained


def grant_pet_experience(conn, pet_id: uuid.UUID, gained: int) -> dict[str, Any]:
    pet = conn.execute("SELECT level, experience FROM pets WHERE id=%s FOR UPDATE", (pet_id,)).fetchone()
    if not pet:
        raise HTTPException(404, "宠物不存在")
    level, experience, levels_gained = apply_experience(pet["level"], pet["experience"], gained)
    conn.execute("UPDATE pets SET level=%s, experience=%s, updated_at=NOW() WHERE id=%s", (level, experience, pet_id))
    return {
        "xpGained": gained,
        "levelsGained": levels_gained,
        "level": level,
        "experience": experience,
        "nextLevelExperience": experience_to_next(level) if level < 100 else 0,
    }


def fighter_from_pet(pet: dict[str, Any]) -> dict[str, Any]:
    species = pet["species_id"]
    base = SPECIES_BASE_STATS.get(species)
    if not base:
        raise HTTPException(422, "宠物物种无法参加战斗")
    stats: dict[str, float] = {key: float(value) for key, value in base.items()}
    if species == "cat":
        for key, value in CAT_BREED_BONUSES.get(pet.get("breed_id"), {}).items():
            stats[key] += value
    bonuses = [item.get("bonus", {}) for item in (pet["traits"] or []) if isinstance(item, dict)]
    bonuses += [item.get("bonus", {}) for item in (pet["equipment"] or {}).values() if isinstance(item, dict)]
    for bonus in bonuses:
        for key, value in bonus.items():
            if key in stats and isinstance(value, (int, float)):
                stats[key] += value
    level_scale = 1 + max(0, pet["level"] - 1) * 0.035
    for key in ("hp", "attack", "defense", "speed"):
        stats[key] = round(stats[key] * level_scale)
    stats["crit"] = min(0.35, stats["crit"])
    stats["dodge"] = min(0.25, stats["dodge"])
    return {
        "name": pet["name"], **stats, "maxHp": stats["hp"], "energy": 25,
    }


def enemy_for_level(level: int) -> dict[str, Any]:
    scale = max(1, level)
    hp = 112 + scale * 8
    return {
        "name": "影爪", "hp": hp, "maxHp": hp, "attack": 27 + scale * 2,
        "defense": 21 + scale, "speed": 26 + scale, "crit": 0.07,
        "dodge": 0.04, "energy": 25,
    }


def choose_server_enemy_move(enemy: dict[str, Any], random_value) -> str:
    if enemy["hp"] / enemy["maxHp"] < 0.32 and random_value() < 0.38:
        return "guard"
    if enemy["energy"] >= 50 and random_value() < 0.48:
        return "power"
    return "quick"


def perform_server_round(state: dict[str, Any], player_move: str, random_value=None) -> dict[str, Any]:
    if state.get("winner"):
        return state
    random_value = random_value or (lambda: secrets.randbelow(10000) / 10000)
    player = state["player"]
    enemy = state["enemy"]
    enemy_move = choose_server_enemy_move(enemy, random_value)
    state["log"] = []
    player_guard = player_move == "guard"
    enemy_guard = enemy_move == "guard"
    if player_guard:
        player["energy"] = min(100, player["energy"] + 15)
        state["log"].append(f'{player["name"]}摆出防守姿态。')
    if enemy_guard:
        enemy["energy"] = min(100, enemy["energy"] + 15)
        state["log"].append(f'{enemy["name"]}摆出防守姿态。')

    def strike(actor_key: str, target_key: str, move: str, guarded: bool) -> None:
        actor = state[actor_key]
        target = state[target_key]
        if actor["hp"] <= 0 or move == "guard":
            return
        actual_move = "quick" if move == "power" and actor["energy"] < 50 else move
        if random_value() < target["dodge"]:
            state["log"].append(f'{target["name"]}闪开了{actor["name"]}的攻击！')
        else:
            power = 1.45 if actual_move == "power" else 0.92
            variance = 0.9 + random_value() * 0.2
            critical = random_value() < actor["crit"]
            raw = actor["attack"] * power * variance - target["defense"] * 0.48
            damage = max(1, round(raw * (1.5 if critical else 1) * (0.5 if guarded else 1)))
            target["hp"] = max(0, target["hp"] - damage)
            state["log"].append(f'{actor["name"]}造成 {damage} 点伤害' + ('（暴击）' if critical else '') + ('（已格挡）' if guarded else '') + '。')
        actor["energy"] = max(0, actor["energy"] - 50) if actual_move == "power" else min(100, actor["energy"] + 25)
        if target["hp"] == 0:
            state["winner"] = actor_key

    order = [("player", "enemy", player_move, enemy_guard), ("enemy", "player", enemy_move, player_guard)]
    if enemy["speed"] > player["speed"]:
        order.reverse()
    for actor_key, target_key, move, guarded in order:
        if state.get("winner"):
            break
        strike(actor_key, target_key, move, guarded)
    state["turn"] += 1
    return state


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY,
    username VARCHAR(24) NOT NULL,
    display_name VARCHAR(32) NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS users_username_lower_idx ON users (LOWER(username));

CREATE TABLE IF NOT EXISTS player_state (
    user_id UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    coins INTEGER NOT NULL DEFAULT 240 CHECK (coins >= 0),
    tickets INTEGER NOT NULL DEFAULT 3 CHECK (tickets >= 0),
    energy INTEGER NOT NULL DEFAULT 5 CHECK (energy >= 0),
    energy_refreshed_on DATE NOT NULL DEFAULT CURRENT_DATE,
    active_pet_id UUID,
    onboarding_step VARCHAR(32) NOT NULL DEFAULT 'create_pet',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE player_state ADD COLUMN IF NOT EXISTS energy_refreshed_on DATE NOT NULL DEFAULT CURRENT_DATE;
ALTER TABLE player_state ADD COLUMN IF NOT EXISTS active_pet_id UUID;
ALTER TABLE player_state ADD COLUMN IF NOT EXISTS onboarding_step VARCHAR(32) NOT NULL DEFAULT 'create_pet';

CREATE TABLE IF NOT EXISTS pets (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name VARCHAR(32) NOT NULL,
    species VARCHAR(64) NOT NULL,
    element VARCHAR(16) NOT NULL,
    level INTEGER NOT NULL DEFAULT 1 CHECK (level BETWEEN 1 AND 100),
    experience INTEGER NOT NULL DEFAULT 0 CHECK (experience >= 0),
    hp INTEGER NOT NULL,
    attack INTEGER NOT NULL,
    species_id VARCHAR(24) NOT NULL,
    breed_id VARCHAR(64),
    breed_name VARCHAR(64),
    traits JSONB NOT NULL DEFAULT '[]'::jsonb,
    equipment JSONB NOT NULL DEFAULT '{}'::jsonb,
    skills JSONB NOT NULL DEFAULT '[]'::jsonb,
    equipped_skill_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    image_url TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE pets ADD COLUMN IF NOT EXISTS skills JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE pets ADD COLUMN IF NOT EXISTS equipped_skill_ids JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE pets ADD COLUMN IF NOT EXISTS experience INTEGER NOT NULL DEFAULT 0;
ALTER TABLE pets DROP CONSTRAINT IF EXISTS pets_user_id_key;
CREATE INDEX IF NOT EXISTS pets_user_id_idx ON pets(user_id);
UPDATE player_state state SET active_pet_id = (
    SELECT pet.id FROM pets pet WHERE pet.user_id = state.user_id ORDER BY pet.updated_at DESC LIMIT 1
) WHERE state.active_pet_id IS NULL;
UPDATE player_state state SET onboarding_step = 'first_adventure'
WHERE state.onboarding_step = 'create_pet' AND EXISTS (
    SELECT 1 FROM pets pet WHERE pet.user_id = state.user_id
);

CREATE TABLE IF NOT EXISTS cards (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    pet_id UUID NOT NULL REFERENCES pets(id) ON DELETE CASCADE,
    rarity VARCHAR(16) NOT NULL DEFAULT 'common',
    is_locked BOOLEAN NOT NULL DEFAULT FALSE,
    acquired_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, pet_id, rarity)
);

CREATE TABLE IF NOT EXISTS inventory (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    gear_id VARCHAR(64) NOT NULL,
    gear_data JSONB NOT NULL,
    acquired_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS checkins (
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    checkin_date DATE NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, checkin_date)
);

CREATE TABLE IF NOT EXISTS battle_settlements (
    battle_id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    reward JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""


class Credentials(BaseModel):
    username: str
    password: str = Field(min_length=8, max_length=72)
    display_name: str | None = Field(default=None, max_length=32)

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str) -> str:
        value = value.strip()
        if not USERNAME_PATTERN.fullmatch(value):
            raise ValueError("用户名需为 3–24 位中文、字母、数字或下划线")
        return value

    @field_validator("password")
    @classmethod
    def validate_password_bytes(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 72:
            raise ValueError("密码不能超过 72 个 UTF-8 字节")
        return value

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, value: str | None) -> str | None:
        value = value.strip() if value else None
        return value or None


class PetPayload(BaseModel):
    id: uuid.UUID | None = None
    createNew: bool = False
    name: str = Field(min_length=1, max_length=32)
    species: str = Field(min_length=1, max_length=64)
    element: str = Field(min_length=1, max_length=16)
    level: int = Field(ge=1, le=100)
    hp: int = Field(ge=1, le=100000)
    attack: int = Field(ge=1, le=10000)
    speciesId: str = Field(min_length=1, max_length=24)
    breedId: str | None = Field(default=None, max_length=64)
    breedName: str | None = Field(default=None, max_length=64)
    traits: list[dict[str, Any]] = Field(default_factory=list, max_length=12)
    equipment: dict[str, dict[str, Any]] = Field(default_factory=dict)
    skills: list[dict[str, Any]] = Field(default_factory=list, max_length=24)
    equippedSkillIds: list[str] = Field(default_factory=list, max_length=3)
    image: str | None = None


class AdventurePayload(BaseModel):
    stageId: str


class BattleActionPayload(BaseModel):
    battleId: uuid.UUID
    move: str

    @field_validator("move")
    @classmethod
    def validate_move(cls, value: str) -> str:
        if value not in {"quick", "power", "guard"}:
            raise ValueError("未知战斗行动")
        return value


@dataclass
class AuthContext:
    user_id: uuid.UUID
    jti: str


def database_url() -> str:
    value = os.getenv("DATABASE_URL")
    if not value:
        raise RuntimeError("DATABASE_URL is not configured")
    return value


def redis_client() -> redis.Redis:
    value = os.getenv("REDIS_URL")
    if not value:
        raise RuntimeError("REDIS_URL is not configured")
    return redis.Redis.from_url(value, decode_responses=True)


def connect():
    return psycopg.connect(database_url(), row_factory=dict_row)


def init_backend() -> None:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.execute(SCHEMA)
    redis_client().ping()


def close_backend() -> None:
    return None


def public_user(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "username": row["username"],
        "displayName": row["display_name"],
        "createdAt": row["created_at"].isoformat() if row.get("created_at") else None,
    }


def issue_token(user_id: str | uuid.UUID) -> str:
    secret = os.environ["JWT_SECRET"]
    now = datetime.now(timezone.utc)
    jti = secrets.token_urlsafe(24)
    user_id_text = str(user_id)
    payload = {"sub": user_id_text, "jti": jti, "iat": now, "exp": now + timedelta(seconds=SESSION_SECONDS)}
    token = jwt.encode(payload, secret, algorithm="HS256")
    redis_client().setex(f"session:{jti}", SESSION_SECONDS, user_id_text)
    return token


def auth_context(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> AuthContext:
    if not credentials:
        raise HTTPException(401, "请先登录")
    try:
        payload = jwt.decode(credentials.credentials, os.environ["JWT_SECRET"], algorithms=["HS256"])
        user_id = uuid.UUID(payload["sub"])
        jti = payload["jti"]
    except Exception as exc:
        raise HTTPException(401, "登录状态已失效") from exc
    if redis_client().get(f"session:{jti}") != str(user_id):
        raise HTTPException(401, "登录状态已退出")
    return AuthContext(user_id=user_id, jti=jti)


def rate_limit_login(username: str, request: Request) -> str:
    address = request.client.host if request.client else "unknown"
    key = f"auth-attempt:{address}:{username.lower()}"
    client = redis_client()
    attempts = client.incr(key)
    if attempts == 1:
        client.expire(key, 600)
    if attempts > 10:
        raise HTTPException(429, "登录尝试过多，请十分钟后再试")
    return key


def auth_response(user: dict[str, Any]) -> dict[str, Any]:
    return {"token": issue_token(str(user["id"])), "user": public_user(user)}


@router.post("/auth/register", status_code=201)
def register(body: Credentials, request: Request):
    rate_key = rate_limit_login(body.username, request)
    user_id = uuid.uuid4()
    password_hash = bcrypt.hashpw(body.password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("ascii")
    try:
        with connect() as conn:
            user = conn.execute(
                "INSERT INTO users (id, username, display_name, password_hash) VALUES (%s, %s, %s, %s) RETURNING *",
                (user_id, body.username, body.display_name or body.username, password_hash),
            ).fetchone()
            conn.execute("INSERT INTO player_state (user_id) VALUES (%s)", (user_id,))
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(409, "这个用户名已被使用") from exc
    redis_client().delete(rate_key)
    return auth_response(user)


@router.post("/auth/login")
def login(body: Credentials, request: Request):
    rate_key = rate_limit_login(body.username, request)
    with connect() as conn:
        user = conn.execute("SELECT * FROM users WHERE LOWER(username) = LOWER(%s)", (body.username,)).fetchone()
    if not user or not bcrypt.checkpw(body.password.encode("utf-8"), user["password_hash"].encode("ascii")):
        raise HTTPException(401, "用户名或密码错误")
    redis_client().delete(rate_key)
    return auth_response(user)


@router.post("/auth/logout", status_code=204)
def logout(context: AuthContext = Depends(auth_context)):
    redis_client().delete(f"session:{context.jti}")
    return None


@router.delete("/auth/account", status_code=204)
def delete_account(context: AuthContext = Depends(auth_context)):
    with connect() as conn:
        deleted = conn.execute("DELETE FROM users WHERE id=%s RETURNING id", (context.user_id,)).fetchone()
    if not deleted:
        raise HTTPException(404, "用户不存在")
    redis_client().delete(f"session:{context.jti}")
    upload_dir = (UPLOAD_DIR / str(context.user_id)).resolve()
    if upload_dir.parent == UPLOAD_DIR.resolve() and upload_dir.exists():
        shutil.rmtree(upload_dir)
    return None


@router.get("/auth/me")
def me(context: AuthContext = Depends(auth_context)):
    with connect() as conn:
        user = conn.execute("SELECT * FROM users WHERE id = %s", (context.user_id,)).fetchone()
    if not user:
        raise HTTPException(404, "用户不存在")
    return public_user(user)


def save_image(user_id: str, pet_id: str, image: str | None) -> str | None:
    if not image:
        return None
    expected_prefix = f"/uploads/{user_id}/{pet_id}."
    image_path = image.split("?", 1)[0]
    if image_path.startswith(expected_prefix) or image_path.endswith(expected_prefix + "png") or image_path.endswith(expected_prefix + "webp"):
        return image_path[image_path.rfind("/uploads/"):]
    if not image.startswith("data:image/"):
        return None
    try:
        header, encoded = image.split(",", 1)
        raw = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise HTTPException(422, "宠物立绘数据无效") from exc
    if len(raw) > 6 * 1024 * 1024:
        raise HTTPException(413, "宠物立绘不能超过 6 MB")
    extension = "webp" if "webp" in header else "png"
    user_dir = UPLOAD_DIR / user_id
    user_dir.mkdir(parents=True, exist_ok=True)
    destination = user_dir / f"{pet_id}.{extension}"
    destination.write_bytes(raw)
    return f"/uploads/{user_id}/{destination.name}"


def pet_to_public(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return None
    return {
        "id": str(row["id"]), "name": row["name"], "species": row["species"], "element": row["element"],
        "level": row["level"], "experience": row.get("experience", 0),
        "nextLevelExperience": experience_to_next(row["level"]) if row["level"] < 100 else 0,
        "hp": row["hp"], "attack": row["attack"], "speciesId": row["species_id"],
        "breedId": row["breed_id"], "breedName": row["breed_name"], "traits": row["traits"],
        "equipment": row["equipment"], "skills": row.get("skills") or starter_skills(row["species_id"]),
        "equippedSkillIds": row.get("equipped_skill_ids") or [starter_skills(row["species_id"])[0]["id"]],
        "image": row["image_url"],
    }


def load_game_state(user_id: str) -> dict[str, Any]:
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    with connect() as conn:
        conn.execute(
            "UPDATE player_state SET energy=5, energy_refreshed_on=%s, updated_at=NOW() WHERE user_id=%s AND energy_refreshed_on < %s",
            (today, user_id, today),
        )
        state = conn.execute("SELECT * FROM player_state WHERE user_id = %s", (user_id,)).fetchone()
        pets = conn.execute("SELECT * FROM pets WHERE user_id = %s ORDER BY updated_at DESC", (user_id,)).fetchall()
        active_pet_id = state.get("active_pet_id")
        pet = next((item for item in pets if item["id"] == active_pet_id), pets[0] if pets else None)
        if pet and active_pet_id != pet["id"]:
            conn.execute("UPDATE player_state SET active_pet_id=%s WHERE user_id=%s", (pet["id"], user_id))
        cards = conn.execute("SELECT * FROM cards WHERE user_id = %s ORDER BY acquired_at", (user_id,)).fetchall()
        inventory = conn.execute("SELECT gear_data FROM inventory WHERE user_id = %s ORDER BY acquired_at DESC", (user_id,)).fetchall()
        checked_in = bool(conn.execute("SELECT 1 FROM checkins WHERE user_id = %s AND checkin_date = %s", (user_id, today)).fetchone())
    return {
        "player": {
            "coins": state["coins"], "tickets": state["tickets"], "energy": state["energy"],
            "checkedIn": checked_in, "onboardingStep": state["onboarding_step"],
        },
        "pet": pet_to_public(pet),
        "pets": [pet_to_public(item) for item in pets],
        "activePetId": str(pet["id"]) if pet else None,
        "cards": [{"id": str(card["id"]), "petId": str(card["pet_id"]), "rarity": card["rarity"], "locked": card["is_locked"], "acquiredAt": card["acquired_at"].isoformat()} for card in cards],
        "inventory": [row["gear_data"] for row in inventory],
    }


@router.get("/game/state")
def game_state(context: AuthContext = Depends(auth_context)):
    return load_game_state(context.user_id)


@router.put("/game/pet")
def save_pet(body: PetPayload, context: AuthContext = Depends(auth_context)):
    with connect() as conn:
        player_state = conn.execute("SELECT active_pet_id, onboarding_step FROM player_state WHERE user_id=%s FOR UPDATE", (context.user_id,)).fetchone()
        current = None
        if body.id:
            current = conn.execute("SELECT * FROM pets WHERE id=%s AND user_id=%s", (body.id, context.user_id)).fetchone()
            if not current:
                raise HTTPException(404, "宠物不存在")
        elif not body.createNew and player_state and player_state["active_pet_id"]:
            current = conn.execute("SELECT * FROM pets WHERE id=%s AND user_id=%s", (player_state["active_pet_id"], context.user_id)).fetchone()
        if body.createNew:
            current = None
        if not current:
            pet_count = conn.execute("SELECT COUNT(*) AS count FROM pets WHERE user_id=%s", (context.user_id,)).fetchone()["count"]
            if pet_count >= 20:
                raise HTTPException(409, "宠物收藏已达到 20 只上限")
        pet_id = current["id"] if current else uuid.uuid4()
        saved_image = save_image(str(context.user_id), str(pet_id), body.image) if body.image else None
        image_url = saved_image or (current["image_url"] if current else None)
        owned_gear_ids = {row["gear_id"] for row in conn.execute("SELECT gear_id FROM inventory WHERE user_id=%s", (context.user_id,)).fetchall()}
        equipment: dict[str, dict[str, Any]] = {}
        for slot, supplied in body.equipment.items():
            gear_id = supplied.get("id")
            canonical = GEAR_BY_ID.get(gear_id)
            if slot not in {"head", "body", "charm"} or not canonical or canonical["slot"] != slot or gear_id not in owned_gear_ids:
                raise HTTPException(422, "装备数据与云端背包不一致")
            equipment[slot] = canonical
        same_species = bool(current and current["species_id"] == body.speciesId)
        current_traits = current["traits"] if same_species else []
        trait_slots = {trait.get("slot") for trait in current_traits if isinstance(trait, dict)}
        traits = current_traits if len(current_traits) == 3 and trait_slots == {"species", "personality", "bond"} else roll_innate_passives(body.speciesId)
        canonical_skills = {skill["id"]: skill for skill in SKILL_CATALOG.get(body.speciesId, [])}
        current_skill_ids = [skill.get("id") for skill in ((current["skills"] or []) if same_species else []) if isinstance(skill, dict)]
        known_skill_ids = [skill_id for skill_id in current_skill_ids if skill_id in canonical_skills]
        if not known_skill_ids:
            known_skill_ids = [skill["id"] for skill in starter_skills(body.speciesId)]
        skills = [canonical_skills[skill_id] for skill_id in known_skill_ids]
        equipped_skill_ids = [skill_id for skill_id in body.equippedSkillIds if skill_id in known_skill_ids][:3]
        if not equipped_skill_ids:
            equipped_skill_ids = [known_skill_ids[0]]
        canonical_base = SPECIES_BASE_STATS.get(body.speciesId)
        if not canonical_base:
            raise HTTPException(422, "暂不支持这个宠物物种")
        breed_bonus = CAT_BREED_BONUSES.get(body.breedId, {}) if body.speciesId == "cat" else {}
        hp = round(canonical_base["hp"] + breed_bonus.get("hp", 0))
        attack = round(canonical_base["attack"] + breed_bonus.get("attack", 0))
        level = current["level"] if current else 1
        experience = current["experience"] if current else 0
        values = (
            pet_id, context.user_id, body.name.strip(), body.species, body.element, level, experience, hp, attack,
            body.speciesId, body.breedId, body.breedName, json.dumps(traits, ensure_ascii=False),
            json.dumps(equipment, ensure_ascii=False), json.dumps(skills, ensure_ascii=False),
            json.dumps(equipped_skill_ids, ensure_ascii=False), image_url,
        )
        pet = conn.execute(
            """INSERT INTO pets (id, user_id, name, species, element, level, experience, hp, attack, species_id, breed_id, breed_name, traits, equipment, skills, equipped_skill_ids, image_url)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s)
               ON CONFLICT (id) DO UPDATE SET name=EXCLUDED.name, species=EXCLUDED.species, element=EXCLUDED.element,
               hp=EXCLUDED.hp, attack=EXCLUDED.attack, species_id=EXCLUDED.species_id,
               breed_id=EXCLUDED.breed_id, breed_name=EXCLUDED.breed_name, traits=EXCLUDED.traits,
               equipment=EXCLUDED.equipment, skills=EXCLUDED.skills, equipped_skill_ids=EXCLUDED.equipped_skill_ids,
               image_url=EXCLUDED.image_url, updated_at=NOW() RETURNING *""",
            values,
        ).fetchone()
        conn.execute(
            "INSERT INTO cards (id, user_id, pet_id, rarity) VALUES (%s, %s, %s, 'common') ON CONFLICT (user_id, pet_id, rarity) DO NOTHING",
            (uuid.uuid4(), context.user_id, pet_id),
        )
        onboarding_step = player_state["onboarding_step"] if player_state else "create_pet"
        if onboarding_step == "create_pet":
            onboarding_step = "first_adventure"
        elif onboarding_step == "equip_reward" and equipment:
            onboarding_step = "first_battle"
        conn.execute(
            "UPDATE player_state SET active_pet_id=%s, onboarding_step=%s, updated_at=NOW() WHERE user_id=%s",
            (pet_id, onboarding_step, context.user_id),
        )
    state = load_game_state(context.user_id)
    return {
        "pet": pet_to_public(pet), "pets": state["pets"], "activePetId": state["activePetId"],
        "cards": state["cards"], "onboardingStep": state["player"]["onboardingStep"],
    }


@router.patch("/game/pets/{pet_id}/active")
def set_active_pet(pet_id: uuid.UUID, context: AuthContext = Depends(auth_context)):
    with connect() as conn:
        pet = conn.execute("SELECT * FROM pets WHERE id=%s AND user_id=%s", (pet_id, context.user_id)).fetchone()
        if not pet:
            raise HTTPException(404, "宠物不存在")
        conn.execute("UPDATE player_state SET active_pet_id=%s, updated_at=NOW() WHERE user_id=%s", (pet_id, context.user_id))
    return {"pet": pet_to_public(pet), "activePetId": str(pet_id)}


@router.post("/game/check-in")
def check_in(context: AuthContext = Depends(auth_context)):
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    with connect() as conn:
        inserted = conn.execute(
            "INSERT INTO checkins (user_id, checkin_date) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING checkin_date",
            (context.user_id, today),
        ).fetchone()
        if not inserted:
            raise HTTPException(409, "今天已经签到过了")
        state = conn.execute(
            "UPDATE player_state SET coins = coins + 120, tickets = tickets + 1, updated_at=NOW() WHERE user_id=%s RETURNING *",
            (context.user_id,),
        ).fetchone()
    return {
        "message": "签到成功：金币 ×120、装备券 ×1",
        "player": {
            "coins": state["coins"], "tickets": state["tickets"], "energy": state["energy"],
            "checkedIn": True, "onboardingStep": state["onboarding_step"],
        },
    }


@router.post("/game/equipment/draw")
def equipment_draw(context: AuthContext = Depends(auth_context)):
    roll = secrets.randbelow(10000) / 10000
    rarity = "史诗" if roll < 0.08 else "稀有" if roll < 0.36 else "普通"
    choices = [gear for gear in GEAR_CATALOG if gear["rarity"] == rarity]
    gear = secrets.choice(choices)
    with connect() as conn:
        state = conn.execute("SELECT tickets FROM player_state WHERE user_id=%s FOR UPDATE", (context.user_id,)).fetchone()
        if not state or state["tickets"] < 1:
            raise HTTPException(409, "装备券不足")
        player = conn.execute("UPDATE player_state SET tickets=tickets-1, updated_at=NOW() WHERE user_id=%s RETURNING *", (context.user_id,)).fetchone()
        conn.execute("INSERT INTO inventory (id, user_id, gear_id, gear_data) VALUES (%s, %s, %s, %s::jsonb)", (uuid.uuid4(), context.user_id, gear["id"], json.dumps(gear, ensure_ascii=False)))
    return {
        "gear": gear,
        "player": {
            "coins": player["coins"], "tickets": player["tickets"], "energy": player["energy"],
            "onboardingStep": player["onboarding_step"],
        },
    }


@router.post("/game/adventure")
def adventure(body: AdventurePayload, context: AuthContext = Depends(auth_context)):
    stage = ADVENTURE_STAGES.get(body.stageId)
    if not stage:
        raise HTTPException(404, "冒险地点不存在")
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    with connect() as conn:
        conn.execute(
            "UPDATE player_state SET energy=5, energy_refreshed_on=%s, updated_at=NOW() WHERE user_id=%s AND energy_refreshed_on < %s",
            (today, context.user_id, today),
        )
        player = conn.execute("SELECT * FROM player_state WHERE user_id=%s FOR UPDATE", (context.user_id,)).fetchone()
        pet = conn.execute("SELECT * FROM pets WHERE id=%s AND user_id=%s FOR UPDATE", (player["active_pet_id"], context.user_id)).fetchone() if player["active_pet_id"] else None
        if not pet:
            raise HTTPException(409, "请先创建并保存一只宠物")
        if player["energy"] < stage["energy"]:
            raise HTTPException(409, "冒险体力不足，明日会恢复")
        fighter = fighter_from_pet(pet)
        power = round(fighter["maxHp"] * 0.42 + fighter["attack"] * 2.1 + fighter["defense"] * 1.6 + fighter["speed"] * 1.1 + (fighter["crit"] + fighter["dodge"]) * 100)
        win_chance = max(0.25, min(0.95, 0.58 + (power - stage["power"]) / 180))
        first_adventure = player["onboarding_step"] == "first_adventure"
        won = first_adventure or secrets.randbelow(10000) / 10000 <= win_chance
        gear = None
        skill = None
        coins = stage["coins"] if won else 0
        if won:
            roll = secrets.randbelow(10000) / 10000
            boost = stage["rarity_boost"]
            rarity = "史诗" if roll < 0.08 + boost else "稀有" if roll < 0.36 + boost else "普通"
            gear = secrets.choice([item for item in GEAR_CATALOG if item["rarity"] == rarity])
            conn.execute(
                "INSERT INTO inventory (id, user_id, gear_id, gear_data) VALUES (%s, %s, %s, %s::jsonb)",
                (uuid.uuid4(), context.user_id, gear["id"], json.dumps(gear, ensure_ascii=False)),
            )
            known_skills = pet["skills"] or starter_skills(pet["species_id"])
            known_ids = {item.get("id") for item in known_skills if isinstance(item, dict)}
            available_skills = [item for item in SKILL_CATALOG[pet["species_id"]] if item["rarity"] != "初始" and item["id"] not in known_ids]
            if available_skills and secrets.randbelow(10000) / 10000 <= stage["skill_chance"]:
                epic = [item for item in available_skills if item["rarity"] == "史诗"]
                rare = [item for item in available_skills if item["rarity"] == "稀有"]
                drop_pool = epic if epic and secrets.randbelow(10000) / 10000 < 0.25 + stage["rarity_boost"] else (rare or available_skills)
                skill = secrets.choice(drop_pool)
                known_skills = [*known_skills, skill]
                conn.execute("UPDATE pets SET skills=%s::jsonb, updated_at=NOW() WHERE id=%s", (json.dumps(known_skills, ensure_ascii=False), pet["id"]))
        growth = grant_pet_experience(conn, pet["id"], stage["xp"] if won else max(5, stage["xp"] // 5))
        next_onboarding_step = "equip_reward" if first_adventure else player["onboarding_step"]
        player = conn.execute(
            """UPDATE player_state SET energy=energy-%s, coins=coins+%s, onboarding_step=%s,
               updated_at=NOW() WHERE user_id=%s RETURNING *""",
            (stage["energy"], coins, next_onboarding_step, context.user_id),
        ).fetchone()
        updated_pet = conn.execute("SELECT * FROM pets WHERE id=%s", (pet["id"],)).fetchone()
    return {
        "won": won,
        "gear": gear,
        "skill": skill,
        "coins": coins,
        "power": power,
        "growth": growth,
        "pet": pet_to_public(updated_pet),
        "player": {
            "coins": player["coins"], "tickets": player["tickets"], "energy": player["energy"],
            "onboardingStep": player["onboarding_step"],
        },
    }


def public_battle(state: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in state.items() if key not in {"userId", "petId", "settled"}}


@router.post("/game/battle/start")
def start_battle(context: AuthContext = Depends(auth_context)):
    with connect() as conn:
        player_state = conn.execute("SELECT active_pet_id FROM player_state WHERE user_id=%s", (context.user_id,)).fetchone()
        pet = conn.execute("SELECT * FROM pets WHERE id=%s AND user_id=%s", (player_state["active_pet_id"], context.user_id)).fetchone() if player_state and player_state["active_pet_id"] else None
    if not pet:
        raise HTTPException(409, "请先选择一只出战宠物")
    battle_id = uuid.uuid4()
    state = {
        "id": str(battle_id), "userId": str(context.user_id), "petId": str(pet["id"]),
        "player": fighter_from_pet(pet), "enemy": enemy_for_level(pet["level"]),
        "turn": 1, "log": ["服务器已创建训练战斗，速度更快的一方先行动。"],
        "winner": None, "reward": None, "settled": False,
    }
    redis_client().setex(f"battle:{battle_id}", 15 * 60, json.dumps(state, ensure_ascii=False))
    return public_battle(state)


@router.post("/game/battle/action")
def battle_action(body: BattleActionPayload, context: AuthContext = Depends(auth_context)):
    client = redis_client()
    key = f"battle:{body.battleId}"
    lock_key = f"battle-action:{body.battleId}"
    if not client.set(lock_key, str(context.user_id), nx=True, ex=15):
        raise HTTPException(409, "战斗行动处理中，请稍候")
    try:
        encoded = client.get(key)
        if not encoded:
            raise HTTPException(404, "战斗已结束或超时")
        state = json.loads(encoded)
        if state["userId"] != str(context.user_id):
            raise HTTPException(403, "这不是你的战斗")
        if not state.get("winner"):
            perform_server_round(state, body.move)
        if state.get("winner") and not state.get("settled"):
            won = state["winner"] == "player"
            xp = 42 if won else 12
            coins = 55 if won else 0
            with connect() as conn:
                existing = conn.execute("SELECT reward FROM battle_settlements WHERE battle_id=%s AND user_id=%s", (body.battleId, context.user_id)).fetchone()
                if existing:
                    reward = existing["reward"]
                else:
                    pet = conn.execute("SELECT * FROM pets WHERE id=%s AND user_id=%s FOR UPDATE", (state["petId"], context.user_id)).fetchone()
                    if not pet:
                        raise HTTPException(404, "出战宠物不存在")
                    growth = grant_pet_experience(conn, pet["id"], xp)
                    player = conn.execute(
                        """UPDATE player_state SET coins=coins+%s,
                           onboarding_step=CASE WHEN onboarding_step='first_battle' THEN 'complete' ELSE onboarding_step END,
                           updated_at=NOW() WHERE user_id=%s RETURNING *""",
                        (coins, context.user_id),
                    ).fetchone()
                    updated_pet = conn.execute("SELECT * FROM pets WHERE id=%s", (pet["id"],)).fetchone()
                    reward = {
                        "coins": coins, "growth": growth, "pet": pet_to_public(updated_pet),
                        "player": {
                            "coins": player["coins"], "tickets": player["tickets"], "energy": player["energy"],
                            "onboardingStep": player["onboarding_step"],
                        },
                    }
                    conn.execute("INSERT INTO battle_settlements (battle_id, user_id, reward) VALUES (%s, %s, %s::jsonb)", (body.battleId, context.user_id, json.dumps(reward, ensure_ascii=False)))
            state["reward"] = reward
            state["settled"] = True
        client.setex(key, 15 * 60, json.dumps(state, ensure_ascii=False))
        return public_battle(state)
    finally:
        client.delete(lock_key)


@router.patch("/game/cards/{card_id}/lock")
def set_card_lock(card_id: uuid.UUID, locked: bool, context: AuthContext = Depends(auth_context)):
    with connect() as conn:
        card = conn.execute("UPDATE cards SET is_locked=%s WHERE id=%s AND user_id=%s RETURNING *", (locked, card_id, context.user_id)).fetchone()
    if not card:
        raise HTTPException(404, "卡牌不存在")
    return {"id": str(card["id"]), "locked": card["is_locked"]}
