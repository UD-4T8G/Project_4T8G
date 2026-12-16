#!/usr/bin/env python3
"""
UDOC/1 YAML -> C++20 constexpr Header Transpiler & Validator
- Markdown 프론트매터(--- ... ---) 및 순수 YAML 입력 지원
- defines 상수 치환 (순환 참조 및 32비트 범위 검증)
- groups 델타 매크로 검증 (키 충돌, delta 전용 원소 검사, 비트마스크 합성)
- 외래 키 참조 무결성 및 places <-> actions 순환 참조 / SIGKILL 위험 검사
- C++20 constexpr 헤더(udoc_generated.hpp) 자동 생성
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError as exc:
    raise SystemExit("PyYAML이 설치되어 있지 않습니다. 'pip install pyyaml' 후 다시 실행하세요.") from exc


class UdocValidationError(Exception):
    """UDOC/1 스키마 또는 의미론적 제약 조건 위반 시 발생하는 예외."""


HARD_MIN = -2147483648
HARD_MAX = 2147483647
KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")

# schema의 kind: delta 항목 -> C++ DeltaBit 비트 플래그 매핑
DELTA_FIELDS: dict[str, str] = {
    "max_hp_change": "DELTA_MAX_HP",
    "damage_change": "DELTA_DAMAGE",
    "movement_speed_change": "DELTA_MOVEMENT_SPEED",
    "attack_speed_change": "DELTA_ATTACK_SPEED",
    "tick_speed_change": "DELTA_TICK_SPEED",
    "tick_duration_change": "DELTA_TICK_DURATION",
    "projectile_aoe_change": "DELTA_PROJECTILE_AOE",
    "projectile_duration_change": "DELTA_PROJECTILE_DURATION",
    "projectile_speed_change": "DELTA_PROJECTILE_SPEED",
}

# schema의 kind: state 항목 -> C++ SourceStat 열거형 매핑 (applies.source 허용 목록)
STATE_FIELDS: dict[str, str] = {
    "max_hp_current": "MaxHpCurrent",
    "hp_current": "HpCurrent",
    "lost_hp_current": "LostHpCurrent",
    "damage_current": "DamageCurrent",
    "movement_speed_current": "MovementSpeedCurrent",
    "attack_speed_current": "AttackSpeedCurrent",
}

# schema의 kind: hidden 항목 (applies.source / dest 참조 금지)
HIDDEN_FIELDS: set[str] = {
    "tick_interval_current",
    "tick_duration_current",
    "projectile_aoe_current",
    "projectile_duration_current",
    "projectile_speed_current",
}

# schema의 kind: stored 항목
STORED_FIELDS: set[str] = {
    "max_hp_default",
    "damage_default",
    "movement_speed_default",
    "attack_speed_default",
    "tick_interval_default",
    "tick_duration_default",
    "projectile_aoe_default",
    "projectile_duration_default",
    "projectile_speed_default",
}

ALL_SCHEMA_FIELDS: set[str] = (
    set(DELTA_FIELDS) | set(STATE_FIELDS) | HIDDEN_FIELDS | STORED_FIELDS
)

RESERVED_WORDS: set[str] = {
    "target",
    "ally",
    "enemy",
    "hard_min",
    "hard_max",
    "null",
    "true",
    "false",
}


def to_pascal_case(snake: str) -> str:
    """'slash_hit' 또는 'basic-strike' -> 'SlashHit' / 'BasicStrike' 변환."""
    parts = re.split(r"[_-]+", snake)
    ident = "".join(p[:1].upper() + p[1:] for p in parts if p)
    if not ident or ident[0].isdigit():
        ident = "Id_" + ident
    return ident


def to_upper_snake(name: str) -> str:
    """C++ 상수명용 UPPER_SNAKE_CASE 변환."""
    ident = re.sub(r"[^A-Za-z0-9]+", "_", name).upper()
    if not ident or ident[0].isdigit():
        ident = "CONST_" + ident
    return ident


def load_udoc_yaml(path: Path) -> dict[str, Any]:
    """순수 YAML 또는 Markdown 프론트매터(--- ... ---)를 추출해 파싱."""
    raw = path.read_text(encoding="utf-8")
    stripped = raw.lstrip()
    if stripped.startswith("---"):
        lines = stripped.splitlines()
        end_idx = None
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                end_idx = i
                break
        if end_idx is not None:
            raw = "\n".join(lines[1:end_idx])

    data = yaml.safe_load(raw)
    if not isinstance(data, dict):
        raise UdocValidationError("최상위 YAML 문서는 반드시 매핑(dict) 구조여야 합니다.")
    return data


def validate_key_map(section: Any, section_name: str, required: bool = True) -> dict[str, Any]:
    if section is None:
        if required:
            raise UdocValidationError(f"필수 섹션 '{section_name}'이 누락되었거나 null입니다.")
        return {}
    if not isinstance(section, dict):
        raise UdocValidationError(f"섹션 '{section_name}'은 반드시 map 구조여야 합니다.")
    for k in section:
        if not isinstance(k, str) or not KEY_PATTERN.match(k):
            raise UdocValidationError(
                f"[{section_name}] 잘못된 키 '{k}': 패턴 {KEY_PATTERN.pattern}과 일치해야 합니다."
            )
    return section


class UdocCompiler:
    def __init__(self, doc: dict[str, Any]) -> None:
        self.doc = doc
        self.warnings: list[str] = []
        self.defines: dict[str, int] = {}
        self.groups: dict[str, list[str]] = {}
        self.caster_key: str = ""

    def compile(self) -> str:
        # 1단계: 헤더 및 전처리 매크로 해석
        self._validate_header()
        self._resolve_defines()
        self._resolve_groups()

        # 2단계: 데이터 블록 파싱 및 외래 키/그래프 검증
        entities = self._parse_entities()
        applies = self._parse_applies(entities)
        places = self._parse_places()
        actions = self._parse_actions(applies, places)
        self._validate_place_actions(places, actions)
        sequences = self._parse_sequences(actions)

        # 3단계: C++20 constexpr 헤더 코드 방출
        return self._emit_cpp_header(entities, applies, places, actions, sequences)

    # -------------------------------------------------------------------------
    # [Pass 1] 헤더 & defines & groups 전처리
    # -------------------------------------------------------------------------
    def _validate_header(self) -> None:
        if self.doc.get("magic") != "UDOC/1":
            raise UdocValidationError(
                f"magic 식별자 불일치: 'UDOC/1'이 필요하지만 {self.doc.get('magic')!r}이 입력되었습니다."
            )
        caster_key = self.doc.get("caster_key")
        if not isinstance(caster_key, str) or not caster_key.strip():
            raise UdocValidationError("'caster_key'는 필수 항목(default: null)이며 비어 있지 않은 문자열이어야 합니다.")
        self.caster_key = caster_key

    def _resolve_defines(self) -> None:
        raw_defines = validate_key_map(self.doc.get("defines"), "defines", required=False)
        resolved: dict[str, int] = {}
        visiting: set[str] = set()

        def resolve_key(key: str) -> int:
            if key in resolved:
                return resolved[key]
            if key in visiting:
                raise UdocValidationError(f"[defines] 순환 참조가 감지되었습니다: '{key}'")
            if key not in raw_defines:
                raise UdocValidationError(f"[defines] 정의되지 않은 상수 참조: '{key}'")

            visiting.add(key)
            val = raw_defines[key]
            if isinstance(val, bool):
                raise UdocValidationError(f"[defines.{key}] 불리언(bool)은 정수 상수로 사용할 수 없습니다.")
            if isinstance(val, int):
                num = val
            elif isinstance(val, str):
                if val == "hard_min":
                    num = HARD_MIN
                elif val == "hard_max":
                    num = HARD_MAX
                else:
                    num = resolve_key(val)
            else:
                raise UdocValidationError(
                    f"[defines.{key}] 잘못된 값 {val!r}: 정수 또는 hard_min/hard_max만 허용됩니다."
                )

            if not (HARD_MIN <= num <= HARD_MAX):
                raise UdocValidationError(
                    f"[defines.{key}] 값 {num}이 limits [{HARD_MIN}, {HARD_MAX}] 범위를 벗어났습니다."
                )
            visiting.remove(key)
            resolved[key] = num
            return num

        for k in raw_defines:
            resolve_key(k)
        self.defines = resolved

    def _resolve_groups(self) -> None:
        raw_groups = validate_key_map(self.doc.get("groups"), "groups", required=False)
        forbidden_names = set(self.defines) | ALL_SCHEMA_FIELDS | RESERVED_WORDS

        for g_name, items in raw_groups.items():
            if g_name in forbidden_names:
                raise UdocValidationError(
                    f"[groups.{g_name}] 키가 defines, schema 필드명 또는 예약어와 중복됩니다."
                )
            if not isinstance(items, list) or len(items) < 1:
                raise UdocValidationError(
                    f"[groups.{g_name}] 최소 1개 이상의 원소를 가진 배열(min_items: 1)이어야 합니다."
                )
            for elem in items:
                if elem not in DELTA_FIELDS:
                    raise UdocValidationError(
                        f"[groups.{g_name}] 허용되지 않은 원소 '{elem}': schema의 kind: delta 항목만 허용됩니다."
                    )
            self.groups[g_name] = list(items)

    def _eval_int(
        self,
        raw_val: Any,
        ctx: str,
        *,
        default: int | None = None,
        minimum: int = HARD_MIN,
        maximum: int = HARD_MAX,
    ) -> int:
        if raw_val is None:
            if default is None:
                raise UdocValidationError(f"[{ctx}] 필수 정수 필드가 누락되었거나 null입니다.")
            num = default
        elif isinstance(raw_val, bool):
            raise UdocValidationError(f"[{ctx}] 정수 필드에 불리언(bool)을 기입할 수 없습니다.")
        elif isinstance(raw_val, int):
            num = raw_val
        elif isinstance(raw_val, str):
            if raw_val == "hard_min":
                num = HARD_MIN
            elif raw_val == "hard_max":
                num = HARD_MAX
            elif raw_val in self.defines:
                num = self.defines[raw_val]
            else:
                raise UdocValidationError(f"[{ctx}] defines에 정의되지 않은 상수명 '{raw_val}'입니다.")
        else:
            raise UdocValidationError(f"[{ctx}] 정수 또는 defines 상수명이 필요하지만 {raw_val!r}이 입력되었습니다.")

        if not (minimum <= num <= maximum):
            raise UdocValidationError(
                f"[{ctx}] 값 {num}이 허용 범위 [{minimum}, {maximum}]을 벗어났습니다."
            )
        return num

    def _eval_required_str(self, raw_val: Any, ctx: str) -> str:
        if not isinstance(raw_val, str) or not raw_val:
            raise UdocValidationError(f"[{ctx}] 필수 문자열 항목(default: null)이 누락되었거나 비어 있습니다.")
        return raw_val

    def _eval_optional_str(self, raw_val: Any, ctx: str) -> str | None:
        if raw_val is None:
            return None
        if not isinstance(raw_val, str) or not raw_val:
            raise UdocValidationError(f"[{ctx}] 선택 문자열 항목은 문자열 또는 null이어야 합니다.")
        return raw_val

    # -------------------------------------------------------------------------
    # [Pass 2] 각 섹션 파싱 및 참조 무결성 검증
    # -------------------------------------------------------------------------
    def _parse_entities(self) -> dict[str, dict[str, int]]:
        raw = validate_key_map(self.doc.get("entities"), "entities", required=True)
        if not raw:
            raise UdocValidationError("[entities] 최소 1개 이상의 개체가 정의되어야 합니다.")
        out: dict[str, dict[str, int]] = {}
        for name, body in raw.items():
            if not isinstance(body, dict) or not isinstance(body.get("values"), dict):
                raise UdocValidationError(f"[entities.{name}] 필수 'values' 객체가 누락되었습니다.")
            vals = body["values"]
            out[name] = {
                "max_hp_default": self._eval_int(vals.get("max_hp_default"), f"entities.{name}.max_hp_default", default=0, minimum=0),
                "damage_default": self._eval_int(vals.get("damage_default"), f"entities.{name}.damage_default", default=0, minimum=0),
                "movement_speed_default": self._eval_int(vals.get("movement_speed_default"), f"entities.{name}.movement_speed_default", default=0, minimum=0),
                "attack_speed_default": self._eval_int(vals.get("attack_speed_default"), f"entities.{name}.attack_speed_default", default=0, minimum=0),
            }
        return out

    def _parse_applies(self, entities: dict[str, Any]) -> dict[str, dict[str, Any]]:
        raw = validate_key_map(self.doc.get("applies"), "applies", required=True)
        valid_holders = set(entities) | {"target"}
        out: dict[str, dict[str, Any]] = {}

        for name, body in raw.items():
            if not isinstance(body, dict):
                raise UdocValidationError(f"[applies.{name}] 객체 형태여야 합니다.")

            caster = self._eval_required_str(body.get("caster"), f"applies.{name}.caster")
            if caster not in valid_holders:
                raise UdocValidationError(f"[applies.{name}.caster] 존재하지 않는 개체 '{caster}'입니다.")

            raw_targets = body.get("targets")
            if not isinstance(raw_targets, list) or len(raw_targets) == 0:
                raise UdocValidationError(f"[applies.{name}.targets] 비어 있지 않은 필수 배열입니다.")
            target_mask = 0
            for t in raw_targets:
                if t == "ally":
                    target_mask |= 1
                elif t == "enemy":
                    target_mask |= 2
                else:
                    raise UdocValidationError(f"[applies.{name}.targets] 잘못된 대상 '{t}': ally 또는 enemy만 허용됩니다.")

            dest = self._eval_required_str(body.get("dest"), f"applies.{name}.dest")
            if dest == "hp_current":
                dest_expr = "DestTarget::hp()"
                is_state_dest = True
            elif dest in DELTA_FIELDS:
                dest_expr = f"DestTarget::deltas({DELTA_FIELDS[dest]})"
                is_state_dest = False
            elif dest in self.groups:
                dest_expr = f"DestTarget::deltas(GROUP_{to_upper_snake(dest)})"
                is_state_dest = False
            else:
                raise UdocValidationError(
                    f"[applies.{name}.dest] 잘못된 dest '{dest}': hp_current, delta 필드 또는 groups 키만 허용됩니다."
                )

            holder = self._eval_required_str(body.get("holder"), f"applies.{name}.holder")
            if holder not in valid_holders:
                raise UdocValidationError(f"[applies.{name}.holder] 존재하지 않는 개체/예약어 '{holder}'입니다.")

            source = self._eval_required_str(body.get("source"), f"applies.{name}.source")
            if source not in STATE_FIELDS:
                raise UdocValidationError(
                    f"[applies.{name}.source] 읽을 수 없는 source '{source}': state 능력치만 허용됩니다(hidden 불가)."
                )

            ratio = self._eval_int(body.get("ratio"), f"applies.{name}.ratio", default=100)
            raw_fixed = body.get("fixed", False)
            if raw_fixed is None:
                fixed = False
            elif isinstance(raw_fixed, bool):
                fixed = raw_fixed
            else:
                raise UdocValidationError(f"[applies.{name}.fixed] 불리언(bool) 타입이어야 합니다.")

            if fixed and not is_state_dest:
                self.warnings.append(
                    f"[applies.{name}] delta 대상('{dest}')에 'fixed: true'가 지정되었습니다 (fixed는 state dest 전용)."
                )

            out[name] = {
                "caster": caster,
                "target_mask": target_mask,
                "dest_expr": dest_expr,
                "holder": holder,
                "source_enum": STATE_FIELDS[source],
                "ratio": ratio,
                "fixed": fixed,
            }
        return out

    def _parse_places(self) -> dict[str, dict[str, Any]]:
        raw = validate_key_map(self.doc.get("places"), "places", required=False)
        out: dict[str, dict[str, Any]] = {}
        for name, body in raw.items():
            if not isinstance(body, dict):
                raise UdocValidationError(f"[places.{name}] 객체 형태여야 합니다.")
            interval = self._eval_int(body.get("tick_interval_default"), f"places.{name}.tick_interval_default", default=0, minimum=0)
            duration = self._eval_int(body.get("tick_duration_default"), f"places.{name}.tick_duration_default", default=0, minimum=0)
            factor = self._eval_int(body.get("tick_factor"), f"places.{name}.tick_factor", default=0)
            action = self._eval_required_str(body.get("action"), f"places.{name}.action")

            if duration != 0 and interval == 0:
                self.warnings.append(
                    f"[places.{name}] tick_duration_default({duration}) != 0 이면서 tick_interval_default == 0 입니다: SIGKILL 위험!"
                )

            out[name] = {
                "tick_interval_default": interval,
                "tick_duration_default": duration,
                "tick_factor": factor,
                "action": action,
            }
        return out

    def _parse_actions(
        self, applies: dict[str, Any], places: dict[str, Any]
    ) -> dict[str, dict[str, Any]]:
        raw = validate_key_map(self.doc.get("actions"), "actions", required=True)
        out: dict[str, dict[str, Any]] = {}
        for name, body in raw.items():
            if not isinstance(body, dict):
                raise UdocValidationError(f"[actions.{name}] 객체 형태여야 합니다.")
            aoe = self._eval_int(body.get("projectile_aoe_default"), f"actions.{name}.projectile_aoe_default", default=0, minimum=0)
            dur = self._eval_int(body.get("projectile_duration_default"), f"actions.{name}.projectile_duration_default", default=0, minimum=0)
            spd = self._eval_int(body.get("projectile_speed_default"), f"actions.{name}.projectile_speed_default", default=0, minimum=0)

            raw_tags = body.get("tags")
            tags: list[str] = []
            if raw_tags is not None:
                if not isinstance(raw_tags, list) or not all(isinstance(t, str) for t in raw_tags):
                    raise UdocValidationError(f"[actions.{name}.tags] 문자열 배열 또는 null이어야 합니다.")
                tags = list(raw_tags)

            raw_applies = body.get("applies")
            app_list: list[str] = []
            if raw_applies is not None:
                if not isinstance(raw_applies, list):
                    raise UdocValidationError(f"[actions.{name}.applies] applies 이름 배열 또는 null이어야 합니다.")
                for app_name in raw_applies:
                    if app_name not in applies:
                        raise UdocValidationError(f"[actions.{name}.applies] 존재하지 않는 apply '{app_name}'입니다.")
                    app_list.append(app_name)

            on_hit = self._eval_optional_str(body.get("on_hit"), f"actions.{name}.on_hit")
            if on_hit is not None and on_hit not in places:
                raise UdocValidationError(f"[actions.{name}.on_hit] 존재하지 않는 place '{on_hit}'입니다.")

            on_impact = self._eval_optional_str(body.get("on_impact"), f"actions.{name}.on_impact")
            if on_impact is not None and on_impact not in places:
                raise UdocValidationError(f"[actions.{name}.on_impact] 존재하지 않는 place '{on_impact}'입니다.")

            out[name] = {
                "projectile_aoe_default": aoe,
                "projectile_duration_default": dur,
                "projectile_speed_default": spd,
                "tags": tags,
                "applies": app_list,
                "on_hit": on_hit,
                "on_impact": on_impact,
            }
        return out

    def _validate_place_actions(
        self, places: dict[str, dict[str, Any]], actions: dict[str, dict[str, Any]]
    ) -> None:
        for p_name, p_data in places.items():
            act_name = p_data["action"]
            if act_name not in actions:
                raise UdocValidationError(f"[places.{p_name}.action] 존재하지 않는 action '{act_name}'입니다.")

        # places <-> actions 순환 참조 탐지 (명세: 순환 참조 경고)
        visited: set[str] = set()
        stack: set[str] = set()

        def dfs_place(p_name: str) -> None:
            if p_name in stack:
                self.warnings.append(
                    f"[places.{p_name}] places <-> actions 체인에서 순환 참조가 감지되었습니다: SIGKILL 위험!"
                )
                return
            if p_name in visited:
                return
            visited.add(p_name)
            stack.add(p_name)
            act = actions[places[p_name]["action"]]
            for nxt in (act["on_hit"], act["on_impact"]):
                if nxt is not None:
                    dfs_place(nxt)
            stack.remove(p_name)

        for p_name in places:
            dfs_place(p_name)

    def _parse_sequences(self, actions: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        raw = validate_key_map(self.doc.get("sequences"), "sequences", required=True)
        out: dict[str, list[dict[str, Any]]] = {}
        for name, body in raw.items():
            if not isinstance(body, dict):
                raise UdocValidationError(f"[sequences.{name}] 객체 형태여야 합니다.")
            raw_steps = body.get("steps")
            if not isinstance(raw_steps, list) or len(raw_steps) < 1:
                raise UdocValidationError(f"[sequences.{name}.steps] 최소 1개 이상의 step 배열(min_items: 1)이어야 합니다.")
            steps: list[dict[str, Any]] = []
            for idx, st in enumerate(raw_steps):
                if not isinstance(st, dict):
                    raise UdocValidationError(f"[sequences.{name}.steps[{idx}]] 객체 형태여야 합니다.")
                act_name = self._eval_required_str(st.get("action"), f"sequences.{name}.steps[{idx}].action")
                if act_name not in actions:
                    raise UdocValidationError(f"[sequences.{name}.steps[{idx}].action] 존재하지 않는 action '{act_name}'입니다.")
                windup = self._eval_int(st.get("windup"), f"sequences.{name}.steps[{idx}].windup", default=0, minimum=0)
                recovery = self._eval_int(st.get("recovery"), f"sequences.{name}.steps[{idx}].recovery", default=0, minimum=0)
                repeat = self._eval_int(st.get("repeat"), f"sequences.{name}.steps[{idx}].repeat", default=100, minimum=100)
                steps.append({
                    "action": act_name,
                    "windup": windup,
                    "recovery": recovery,
                    "repeat": repeat,
                })
            out[name] = steps
        return out

    # -------------------------------------------------------------------------
    # [Pass 3] C++20 constexpr 헤더 코드 생성
    # -------------------------------------------------------------------------
    def _emit_cpp_header(
        self,
        entities: dict[str, dict[str, int]],
        applies: dict[str, dict[str, Any]],
        places: dict[str, dict[str, Any]],
        actions: dict[str, dict[str, Any]],
        sequences: dict[str, list[dict[str, Any]]],
    ) -> str:
        max_applies = max(1, max((len(a["applies"]) for a in actions.values()), default=1))
        max_steps = max(1, max((len(s) for s in sequences.values()), default=1))

        lines: list[str] = [
            "// AUTO-GENERATED BY udoc_compiler.py - DO NOT EDIT MANUALLY",
            "#pragma once",
            "",
            "#include <array>",
            "#include <cstdint>",
            "#include <string_view>",
            "",
            "namespace udoc::generated {",
            "",
            'inline constexpr std::string_view MAGIC = "UDOC/1";',
            f'inline constexpr std::string_view CASTER_KEY = "{self.caster_key}";',
            f"inline constexpr int32_t HARD_MIN = {HARD_MIN};",
            f"inline constexpr int32_t HARD_MAX = {HARD_MAX};",
            "",
            "// --- 1. Enum IDs ---",
        ]

        def emit_enum(enum_name: str, keys: list[str], extra: str = "") -> None:
            entries = ", ".join(f"{to_pascal_case(k)} = {i}" for i, k in enumerate(keys))
            entries = f"{entries}, COUNT = {len(keys)}" if entries else "COUNT = 0"
            if extra:
                entries += f", {extra}"
            lines.append(f"enum class {enum_name} : uint16_t {{ {entries} }};")

        emit_enum("EntityId", list(entities))
        emit_enum("ApplyId", list(applies))
        emit_enum("PlaceId", list(places))
        emit_enum("ActionId", list(actions))
        emit_enum("SequenceId", list(sequences))
        emit_enum("HolderRef", list(entities), "Target = 0xFFFF")

        lines += [
            "",
            "enum class SourceStat : uint8_t {",
            "    MaxHpCurrent, HpCurrent, LostHpCurrent,",
            "    DamageCurrent, MovementSpeedCurrent, AttackSpeedCurrent",
            "};",
            "",
            "enum TargetMask : uint8_t { TARGET_ALLY = 1u << 0, TARGET_ENEMY = 1u << 1 };",
            "",
            "enum DeltaBit : uint32_t {",
            "    DELTA_NONE                = 0,",
            "    DELTA_MAX_HP              = 1u << 0,",
            "    DELTA_DAMAGE              = 1u << 1,",
            "    DELTA_MOVEMENT_SPEED      = 1u << 2,",
            "    DELTA_ATTACK_SPEED        = 1u << 3,",
            "    DELTA_TICK_SPEED          = 1u << 4,",
            "    DELTA_TICK_DURATION       = 1u << 5,",
            "    DELTA_PROJECTILE_AOE      = 1u << 6,",
            "    DELTA_PROJECTILE_DURATION = 1u << 7,",
            "    DELTA_PROJECTILE_SPEED    = 1u << 8,",
            "};",
            "",
            "struct DestTarget {",
            "    bool is_hp_current = false;",
            "    uint32_t delta_mask = DELTA_NONE;",
            "    static constexpr DestTarget hp() { return {true, DELTA_NONE}; }",
            "    static constexpr DestTarget deltas(uint32_t mask) { return {false, mask}; }",
            "};",
            "",
            "template <typename T, std::size_t Capacity>",
            "struct FixedList {",
            "    std::array<T, Capacity> items{};",
            "    std::size_t count = 0;",
            "    constexpr FixedList() = default;",
            "    constexpr FixedList(std::initializer_list<T> init) : count(init.size()) {",
            "        std::size_t i = 0;",
            "        for (const auto& v : init) { if (i < Capacity) items[i++] = v; }",
            "    }",
            "    constexpr const T* begin() const { return items.data(); }",
            "    constexpr const T* end() const { return items.data() + count; }",
            "};",
            "",
            "// --- 2. Preprocessed Defines & Groups ---",
        ]

        for d_key, d_val in self.defines.items():
            lines.append(f"inline constexpr int32_t DEF_{to_upper_snake(d_key)} = {d_val};")
        lines.append("")
        for g_key, g_items in self.groups.items():
            mask_expr = " | ".join(DELTA_FIELDS[x] for x in g_items)
            lines.append(f"inline constexpr uint32_t GROUP_{to_upper_snake(g_key)} = {mask_expr};")

        lines += [
            "",
            "// --- 3. Schema Record Types ---",
            "struct EntityDef {",
            "    std::string_view name;",
            "    int32_t max_hp_default;",
            "    int32_t damage_default;",
            "    int32_t movement_speed_default;",
            "    int32_t attack_speed_default;",
            "};",
            "",
            "struct ApplyDef {",
            "    std::string_view name;",
            "    HolderRef caster;",
            "    uint8_t target_mask;",
            "    DestTarget dest;",
            "    HolderRef holder;",
            "    SourceStat source;",
            "    int32_t ratio;",
            "    bool fixed;",
            "};",
            "",
            "struct PlaceDef {",
            "    std::string_view name;",
            "    int32_t tick_interval_default;",
            "    int32_t tick_duration_default;",
            "    int32_t tick_factor;",
            "    ActionId action;",
            "};",
            "",
            "struct ActionDef {",
            "    std::string_view name;",
            "    int32_t projectile_aoe_default;",
            "    int32_t projectile_duration_default;",
            "    int32_t projectile_speed_default;",
            f"    FixedList<ApplyId, {max_applies}> applies;",
            "    PlaceId on_hit;",
            "    PlaceId on_impact;",
            "};",
            "",
            "struct SequenceStep {",
            "    ActionId action;",
            "    int32_t windup;",
            "    int32_t recovery;",
            "    int32_t repeat;",
            "};",
            "",
            "struct SequenceDef {",
            "    std::string_view name;",
            f"    FixedList<SequenceStep, {max_steps}> steps;",
            "};",
            "",
            "// --- 4. Flattened constexpr Data Tables ---",
            f"inline constexpr std::array<EntityDef, {len(entities)}> ENTITIES{{{{",
        ]
        for k, v in entities.items():
            lines.append(
                f'    {{ "{k}", {v["max_hp_default"]}, {v["damage_default"]}, '
                f'{v["movement_speed_default"]}, {v["attack_speed_default"]} }},'
            )
        lines += ["}};", "", f"inline constexpr std::array<ApplyDef, {len(applies)}> APPLIES{{{{"]
        for k, v in applies.items():
            caster_ref = "HolderRef::Target" if v["caster"] == "target" else f"HolderRef::{to_pascal_case(v['caster'])}"
            holder_ref = "HolderRef::Target" if v["holder"] == "target" else f"HolderRef::{to_pascal_case(v['holder'])}"
            fixed_str = "true" if v["fixed"] else "false"
            lines.append(
                f'    {{ "{k}", {caster_ref}, {v["target_mask"]}, {v["dest_expr"]}, '
                f'{holder_ref}, SourceStat::{v["source_enum"]}, {v["ratio"]}, {fixed_str} }},'
            )
        lines += ["}};", "", f"inline constexpr std::array<PlaceDef, {len(places)}> PLACES{{{{"]
        for k, v in places.items():
            lines.append(
                f'    {{ "{k}", {v["tick_interval_default"]}, {v["tick_duration_default"]}, '
                f'{v["tick_factor"]}, ActionId::{to_pascal_case(v["action"])} }},'
            )
        lines += ["}};", "", f"inline constexpr std::array<ActionDef, {len(actions)}> ACTIONS{{{{"]
        for k, v in actions.items():
            app_init = ", ".join(f"ApplyId::{to_pascal_case(a)}" for a in v["applies"])
            on_hit = f"PlaceId::{to_pascal_case(v['on_hit'])}" if v["on_hit"] else "PlaceId::COUNT"
            on_imp = f"PlaceId::{to_pascal_case(v['on_impact'])}" if v["on_impact"] else "PlaceId::COUNT"
            lines.append(
                f'    {{ "{k}", {v["projectile_aoe_default"]}, {v["projectile_duration_default"]}, '
                f'{v["projectile_speed_default"]}, {{ {app_init} }}, {on_hit}, {on_imp} }},'
            )
        lines += ["}};", "", f"inline constexpr std::array<SequenceDef, {len(sequences)}> SEQUENCES{{{{"]
        for k, steps in sequences.items():
            lines.append(f'    {{ "{k}", {{{{')
            for st in steps:
                lines.append(
                    f'        {{ ActionId::{to_pascal_case(st["action"])}, '
                    f'{st["windup"]}, {st["recovery"]}, {st["repeat"]} }},'
                )
            lines.append("    }} },")
        lines += [
            "}};",
            "",
            "// --- 5. Compile-Time Sanity Checks ---",
            "consteval bool verify_generated_tables() {",
            "    for (const auto& p : PLACES) {",
            "        if (p.tick_duration_default > 0 && p.tick_interval_default == 0) return false;",
            "    }",
            "    return true;",
            "}",
            'static_assert(verify_generated_tables(), "Generated UDOC/1 table failed compile-time check!");',
            "",
            "} // namespace udoc::generated",
            "",
        ]
        return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="UDOC/1 YAML -> C++20 constexpr 헤더 생성기")
    parser.add_argument("input", type=Path, help="입력 .yaml 또는 .md 파일 경로")
    parser.add_argument("-o", "--output", type=Path, default=Path("udoc_generated.hpp"), help="출력 .hpp 경로")
    args = parser.parse_args()

    try:
        doc = load_udoc_yaml(args.input)
        compiler = UdocCompiler(doc)
        header_code = compiler.compile()
    except (yaml.YAMLError, UdocValidationError, OSError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    for w in compiler.warnings:
        print(f"[WARNING] {w}", file=sys.stderr)

    args.output.write_text(header_code, encoding="utf-8")
    print(f"[OK] {args.output} 생성 완료 ({len(header_code.splitlines())} lines)")


if __name__ == "__main__":
    main()