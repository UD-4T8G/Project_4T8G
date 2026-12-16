#include <algorithm>
#include <array>
#include <cstdint>
#include <cstdio>
#include <vector>

namespace udoc {

// ============================================================================
// [1] 기본 한계치 및 64비트 안전 정수 연산 (모든 수식은 컴파일 타임/런타임 공용)
// ============================================================================
inline constexpr int32_t HARD_MIN = -2147483648;
inline constexpr int32_t HARD_MAX =  2147483647;

constexpr int32_t clamp64(int64_t val, int32_t min_v = HARD_MIN, int32_t max_v = HARD_MAX) {
    if (val < min_v) return min_v;
    if (val > max_v) return max_v;
    return static_cast<int32_t>(val);
}

// 중간 곱셈을 64비트로 수행 후 [min_v, max_v]로 클램핑
constexpr int32_t mul_div_clamp(int32_t a, int32_t b, int32_t denom,
                                int32_t min_v = HARD_MIN, int32_t max_v = HARD_MAX) {
    const int64_t num = static_cast<int64_t>(a) * static_cast<int64_t>(b);
    return clamp64(num / denom, min_v, max_v);
}

// 속도(attack_speed_change, tick_speed_change) 연동 나눗셈 규칙:
// - change는 -99 미만으로 감소하지 않음 (분모 최소 1 보장)
// - 원래 값이 0보다 크면 정수 나눗셈 결과가 0이 되어도 최소 1로 보정
constexpr int32_t scale_by_speed(int32_t base_val, int32_t speed_change, int32_t delta_min = -99) {
    if (base_val <= 0) return 0;
    const int32_t effective_change = std::max(speed_change, delta_min);
    const int32_t denom = 100 + effective_change; // 최소 1
    const int32_t result = mul_div_clamp(base_val, 100, denom, 0, HARD_MAX);
    return std::max(1, result);
}

// 동적 할당(std::vector) 없이 constexpr 배열 내부에 가변 리스트를 담기 위한 고정 용량 컨테이너
template <typename T, std::size_t Capacity>
struct FixedList {
    std::array<T, Capacity> items{};
    std::size_t count = 0;

    constexpr FixedList() = default;
    constexpr FixedList(std::initializer_list<T> init) : count(init.size()) {
        std::size_t i = 0;
        for (const auto& v : init) {
            if (i < Capacity) items[i++] = v;
        }
    }
    constexpr const T* begin() const { return items.data(); }
    constexpr const T* end() const { return items.data() + count; }
};

// ============================================================================
// [2] 템플릿 기반 능력치 정의 (Template_Schema.md의 templates & schema 대체)
// ============================================================================
template <int32_t DeltaMin = -100>
struct StateStat {
    static constexpr int32_t delta_min = DeltaMin;

    int32_t default_val = 0; // stored (point, >= 0)
    int32_t change = 0;      // delta  (percent, >= DeltaMin)

    constexpr void add_delta(int32_t amount) {
        change = clamp64(static_cast<int64_t>(change) + amount, DeltaMin, HARD_MAX);
    }

    constexpr int32_t current() const {
        return mul_div_clamp(default_val, 100 + change, 100, 0, HARD_MAX);
    }
};

// ============================================================================
// [3] 데이터 지향 평탄화(DOD)용 정수 ID 및 비트마스크 정의
// ============================================================================
enum class EntityId : uint8_t { Main = 0, Totem = 1, COUNT };
enum class ApplyId  : uint8_t { BasicStrike = 0, ExecuteBonus, SelfHeal, SlowCurse, HasteBuff, TotemShot, COUNT };
enum class PlaceId  : uint8_t { InstantBurst = 0, RampingZone, TotemBarrage, COUNT };
enum class ActionId : uint8_t { SlashHit = 0, ExecuteAoe, OrbCast, FlameWave, TotemCast, TotemPulse, COUNT };
enum class SequenceId : uint8_t { NormalAttack = 0, BurstVolley, UltimateZone, COUNT };

// Holder / Target 예약어 구분
enum class HolderRef : uint8_t { Main = 0, Totem = 1, Target = 255 };

// Source로 읽을 수 있는 모든 State 능력치 (Hidden은 원천 차단)
enum class SourceStat : uint8_t {
    MaxHpCurrent,
    HpCurrent,
    LostHpCurrent,
    DamageCurrent,
    MovementSpeedCurrent,
    AttackSpeedCurrent
};

// Target 필터 플래그
enum class TargetFilter : uint8_t { Ally, Enemy };

// 모든 Delta(change) 항목을 비트마스크로 평탄화 -> groups 매크로를 정수 OR 연산으로 처리
enum DeltaBit : uint32_t {
    DELTA_NONE                = 0,
    DELTA_MAX_HP              = 1u << 0,
    DELTA_DAMAGE              = 1u << 1,
    DELTA_MOVEMENT_SPEED      = 1u << 2,
    DELTA_ATTACK_SPEED        = 1u << 3,
    DELTA_TICK_SPEED          = 1u << 4,
    DELTA_TICK_DURATION       = 1u << 5,
    DELTA_PROJECTILE_AOE      = 1u << 6,
    DELTA_PROJECTILE_DURATION = 1u << 7,
    DELTA_PROJECTILE_SPEED    = 1u << 8,
};

// Dest는 단일 State(hp_current)이거나 Delta 비트마스크(단일 delta 또는 groups)
struct DestTarget {
    bool is_hp_current = false;
    uint32_t delta_mask = DELTA_NONE;

    static constexpr DestTarget hp() { return {true, DELTA_NONE}; }
    static constexpr DestTarget deltas(uint32_t mask) { return {false, mask}; }
};

// ============================================================================
// [4] 평탄화된 스키마 구조체 (모두 Literal Type이므로 constexpr 선언 가능)
// ============================================================================
struct EntityDef {
    const char* name;
    int32_t max_hp_default;
    int32_t damage_default;
    int32_t movement_speed_default;
    int32_t attack_speed_default;
};

struct ApplyDef {
    const char* name;
    EntityId caster;
    TargetFilter target;
    DestTarget dest;
    HolderRef holder;
    SourceStat source;
    int32_t ratio = 100;
    bool fixed = false;
};

struct PlaceDef {
    const char* name;
    int32_t tick_interval_default = 0;
    int32_t tick_duration_default = 0;
    int32_t tick_factor = 0;
    ActionId action;
};

struct ActionDef {
    const char* name;
    int32_t projectile_aoe_default = 0;
    int32_t projectile_duration_default = 0;
    int32_t projectile_speed_default = 0;
    FixedList<ApplyId, 4> applies{};
    PlaceId on_hit = PlaceId::COUNT;    // COUNT == null (미적용)
    PlaceId on_impact = PlaceId::COUNT; // COUNT == null (미적용)
};

struct SequenceStep {
    ActionId action;
    int32_t windup = 0;
    int32_t recovery = 0;
    int32_t repeat = 100; // 100%p당 1회
};

struct SequenceDef {
    const char* name;
    FixedList<SequenceStep, 8> steps{};
};

// ============================================================================
// [5] Characters_Template_Source.md 데이터의 100% 컴파일 타임 정의
// ============================================================================
namespace source_data {

// 1. defines 상수
inline constexpr int32_t BASE_HP       = 10000;
inline constexpr int32_t BASE_ATK      = 100;
inline constexpr int32_t BASE_SPD      = 100;
inline constexpr int32_t ONE_SEC       = 1000;
inline constexpr int32_t TRIPLE_REPEAT = 300;

// 2. groups 매크로 (컴파일 타임 비트 조합)
inline constexpr uint32_t GROUP_CRIPPLE_SPEED      = DELTA_MOVEMENT_SPEED | DELTA_ATTACK_SPEED;
inline constexpr uint32_t GROUP_CAST_HASTE         = DELTA_ATTACK_SPEED | DELTA_TICK_SPEED;
inline constexpr uint32_t GROUP_PROJECTILE_AMPLIFY = DELTA_PROJECTILE_AOE | DELTA_PROJECTILE_SPEED | DELTA_PROJECTILE_DURATION;

// 3. entities 테이블
inline constexpr std::array<EntityDef, static_cast<size_t>(EntityId::COUNT)> ENTITIES{{
    { "main",  BASE_HP, BASE_ATK, BASE_SPD, BASE_SPD },
    { "totem", 2000,    40,       0,        BASE_SPD }
}};

// 4. applies 테이블
inline constexpr std::array<ApplyDef, static_cast<size_t>(ApplyId::COUNT)> APPLIES{{
    { "basic_strike",  EntityId::Main,  TargetFilter::Enemy, DestTarget::hp(),                           HolderRef::Main,   SourceStat::DamageCurrent,      -100, false },
    { "execute_bonus", EntityId::Main,  TargetFilter::Enemy, DestTarget::hp(),                           HolderRef::Target, SourceStat::LostHpCurrent,       -25, false },
    { "self_heal",     EntityId::Main,  TargetFilter::Ally,  DestTarget::hp(),                           HolderRef::Main,   SourceStat::MaxHpCurrent,         10, true  },
    { "slow_curse",    EntityId::Main,  TargetFilter::Enemy, DestTarget::deltas(GROUP_CRIPPLE_SPEED),    HolderRef::Main,   SourceStat::DamageCurrent,       -30, false },
    { "haste_buff",    EntityId::Main,  TargetFilter::Ally,  DestTarget::deltas(GROUP_CAST_HASTE),       HolderRef::Main,   SourceStat::AttackSpeedCurrent,   50, false },
    { "totem_shot",    EntityId::Totem, TargetFilter::Enemy, DestTarget::hp(),                           HolderRef::Totem,  SourceStat::DamageCurrent,      -100, false }
}};

// 5. places 테이블
inline constexpr std::array<PlaceDef, static_cast<size_t>(PlaceId::COUNT)> PLACES{{
    { "instant_burst", 0,       0,    0,   ActionId::ExecuteAoe },
    { "ramping_zone",  500,     2000, 25,  ActionId::FlameWave  },
    { "totem_barrage", ONE_SEC, 3000, -10, ActionId::TotemPulse }
}};

// 6. actions 테이블
inline constexpr std::array<ActionDef, static_cast<size_t>(ActionId::COUNT)> ACTIONS{{
    { "slash_hit",   150, 0,   0,   { ApplyId::BasicStrike },                     PlaceId::InstantBurst, PlaceId::COUNT       },
    { "execute_aoe", 200, 0,   0,   { ApplyId::ExecuteBonus, ApplyId::SelfHeal }, PlaceId::COUNT,        PlaceId::COUNT       },
    { "orb_cast",    50,  800, 100, {},                                           PlaceId::COUNT,        PlaceId::RampingZone },
    { "flame_wave",  300, 0,   0,   { ApplyId::BasicStrike, ApplyId::SlowCurse }, PlaceId::COUNT,        PlaceId::COUNT       },
    { "totem_cast",  100, 0,   0,   { ApplyId::HasteBuff },                       PlaceId::COUNT,        PlaceId::TotemBarrage},
    { "totem_pulse", 120, 500, 200, { ApplyId::TotemShot },                       PlaceId::COUNT,        PlaceId::COUNT       }
}};

// 7. sequences 테이블
inline constexpr std::array<SequenceDef, static_cast<size_t>(SequenceId::COUNT)> SEQUENCES{{
    { "normal_attack", {{
        { ActionId::SlashHit, 300, 200, 100 },
        { ActionId::SlashHit, 400, 300, 100 }
    }}},
    { "burst_volley", {{
        { ActionId::SlashHit, 150, 100, TRIPLE_REPEAT }
    }}},
    { "ultimate_zone", {{
        { ActionId::TotemCast, 200, 100, 100 },
        { ActionId::OrbCast,   500, 400, 100 }
    }}}
}};

// ============================================================================
// [6] 컴파일 타임 스키마 무결성 검증 (consteval + static_assert)
// ============================================================================
consteval bool validate_schema() {
    for (const auto& e : ENTITIES) {
        if (e.max_hp_default < 0 || e.damage_default < 0 ||
            e.movement_speed_default < 0 || e.attack_speed_default < 0) {
            return false;
        }
    }
    for (const auto& p : PLACES) {
        if (p.tick_interval_default < 0 || p.tick_duration_default < 0) return false;
        // 명세 경고: duration != 0 && interval == 0 이면 무한 루프(SIGKILL) 위험 -> 컴파일 단계에서 차단
        if (p.tick_duration_default > 0 && p.tick_interval_default == 0) return false;
        if (static_cast<size_t>(p.action) >= ACTIONS.size()) return false;
    }
    for (const auto& a : ACTIONS) {
        if (a.projectile_aoe_default < 0 || a.projectile_duration_default < 0 || a.projectile_speed_default < 0) {
            return false;
        }
    }
    for (const auto& seq : SEQUENCES) {
        if (seq.steps.count == 0) return false;
        for (const auto& st : seq.steps) {
            if (st.windup < 0 || st.recovery < 0 || st.repeat < 100) return false;
        }
    }
    return true;
}

// 컴파일 타임에 검증 실패 시 빌드 에러 발생!
static_assert(validate_schema(), "UDOC/1 Schema validation failed at compile-time!");

// 컴파일 타임 연산 검증 예시 (speed_change = +50일 때 1000ms -> 666ms)
static_assert(scale_by_speed(1000, 50) == 666, "Speed scaling formula mismatch!");

} // namespace source_data

// ============================================================================
// [7] 런타임 인스턴스 및 스냅샷 구조체
// ============================================================================
struct EntityInstance {
    const char* label;
    EntityId def_id;

    // 상시 할당 기본 능력치 (required: true)
    StateStat<-100> max_hp;
    int32_t hp_current = 0;
    StateStat<-100> damage;
    StateStat<-100> movement_speed;
    StateStat<-99>  attack_speed;

    // 투사체/장판 스냅샷에 전달되는 Hidden Delta 보유치
    int32_t tick_speed_change = 0;           // delta_min = -99
    int32_t tick_duration_change = 0;        // delta_min = -100
    int32_t projectile_aoe_change = 0;       // delta_min = -100
    int32_t projectile_duration_change = 0;  // delta_min = -100
    int32_t projectile_speed_change = 0;     // delta_min = -100

    static EntityInstance spawn(EntityId id, const char* custom_label = nullptr) {
        const auto& def = source_data::ENTITIES[static_cast<size_t>(id)];
        EntityInstance inst;
        inst.label = custom_label ? custom_label : def.name;
        inst.def_id = id;
        inst.max_hp.default_val = def.max_hp_default;
        inst.hp_current = inst.max_hp.current();
        inst.damage.default_val = def.damage_default;
        inst.movement_speed.default_val = def.movement_speed_default;
        inst.attack_speed.default_val = def.attack_speed_default;
        return inst;
    }

    int32_t lost_hp_current() const {
        return std::max(0, max_hp.current() - hp_current);
    }

    int32_t read_source(SourceStat src) const {
        switch (src) {
            case SourceStat::MaxHpCurrent:         return max_hp.current();
            case SourceStat::HpCurrent:            return hp_current;
            case SourceStat::LostHpCurrent:        return lost_hp_current();
            case SourceStat::DamageCurrent:        return damage.current();
            case SourceStat::MovementSpeedCurrent: return movement_speed.current();
            case SourceStat::AttackSpeedCurrent:   return attack_speed.current();
        }
        return 0;
    }

    void apply_delta_mask(uint32_t mask, int32_t amount) {
        if (mask & DELTA_MAX_HP) {
            max_hp.add_delta(amount);
            hp_current = std::min(hp_current, max_hp.current());
        }
        if (mask & DELTA_DAMAGE)              damage.add_delta(amount);
        if (mask & DELTA_MOVEMENT_SPEED)      movement_speed.add_delta(amount);
        if (mask & DELTA_ATTACK_SPEED)        attack_speed.add_delta(amount);
        if (mask & DELTA_TICK_SPEED)          tick_speed_change = clamp64(int64_t(tick_speed_change) + amount, -99, HARD_MAX);
        if (mask & DELTA_TICK_DURATION)       tick_duration_change = clamp64(int64_t(tick_duration_change) + amount, -100, HARD_MAX);
        if (mask & DELTA_PROJECTILE_AOE)      projectile_aoe_change = clamp64(int64_t(projectile_aoe_change) + amount, -100, HARD_MAX);
        if (mask & DELTA_PROJECTILE_DURATION) projectile_duration_change = clamp64(int64_t(projectile_duration_change) + amount, -100, HARD_MAX);
        if (mask & DELTA_PROJECTILE_SPEED)    projectile_speed_change = clamp64(int64_t(projectile_speed_change) + amount, -100, HARD_MAX);
    }
};

// 발사/배치 시점의 능력치 스냅샷
struct CasterSnapshot {
    int32_t tick_speed_change = 0;
    int32_t tick_duration_change = 0;
    int32_t projectile_aoe_change = 0;
    int32_t projectile_duration_change = 0;
    int32_t projectile_speed_change = 0;

    static CasterSnapshot capture(const EntityInstance& caster) {
        return {
            caster.tick_speed_change,
            caster.tick_duration_change,
            caster.projectile_aoe_change,
            caster.projectile_duration_change,
            caster.projectile_speed_change
        };
    }
};

// ============================================================================
// [8] 런타임 전투 시뮬레이터 (시간순 이벤트 스케줄러)
// ============================================================================
class BattleSimulator {
public:
    EntityInstance main_unit = EntityInstance::spawn(EntityId::Main, "main");
    EntityInstance totem_unit = EntityInstance::spawn(EntityId::Totem, "totem");
    EntityInstance enemy_unit = EntityInstance::spawn(EntityId::Main, "enemy_dummy");

    void run_sequence(SequenceId seq_id, int32_t start_time_ms = 0) {
        const auto& seq = source_data::SEQUENCES[static_cast<size_t>(seq_id)];
        std::printf("\n=== Sequence 시작: %s (t=%dms) ===\n", seq.name, start_time_ms);

        int32_t cursor_ms = start_time_ms;
        for (const auto& step : seq.steps) {
            const int32_t repeat_count = step.repeat / 100; // 100%p 단위 미만 내림
            for (int32_t r = 0; r < repeat_count; ++r) {
                // step 시작 시점의 시전자 공격속도 반영
                const int32_t atk_spd_chg = main_unit.attack_speed.change;
                const int32_t windup_ms = scale_by_speed(step.windup, atk_spd_chg, -99);
                const int32_t recovery_ms = scale_by_speed(step.recovery, atk_spd_chg, -99);

                cursor_ms += windup_ms;
                schedule_action(cursor_ms, step.action, 100);
                cursor_ms += recovery_ms;
            }
        }
        drain_events();
    }

private:
    struct Event {
        int32_t time_ms;
        enum class Type { ActionImpact, PlaceTick } type;
        ActionId action_id{};
        PlaceId place_id{};
        int32_t tick_index = 1; // 1-based 배치 순번 n
        int32_t ratio_scale_pct = 100;
        CasterSnapshot snapshot{};
    };

    std::vector<Event> queue_;

    EntityInstance& resolve_entity(EntityId id) {
        return (id == EntityId::Totem) ? totem_unit : main_unit;
    }

    void schedule_action(int32_t time_ms, ActionId action_id, int32_t ratio_scale_pct) {
        const auto& act = source_data::ACTIONS[static_cast<size_t>(action_id)];
        // 액션의 주체 엔티티 스냅샷 (applies가 비어있으면 main 기준)
        EntityId owner_id = EntityId::Main;
        if (act.applies.count > 0) {
            owner_id = source_data::APPLIES[static_cast<size_t>(act.applies.items[0])].caster;
        }
        const CasterSnapshot snap = CasterSnapshot::capture(resolve_entity(owner_id));

        const int32_t dur_ms = std::max(0, mul_div_clamp(act.projectile_duration_default, 100 + snap.projectile_duration_change, 100, 0, HARD_MAX));
        const int32_t spd = std::max(0, mul_div_clamp(act.projectile_speed_default, 100 + snap.projectile_speed_change, 100, 0, HARD_MAX));
        const int64_t distance = static_cast<int64_t>(dur_ms) * spd;

        std::printf("[%4dms] Action 발동: %-12s (투사체 지속=%dms, 이동거리=%lld)\n",
                    time_ms, act.name, dur_ms, static_cast<long long>(distance));

        // 투사체 파괴/착탄 시점(dur_ms == 0 이면 즉시) 이벤트 예약
        queue_.push_back({ time_ms + dur_ms, Event::Type::ActionImpact, action_id, PlaceId::COUNT, 1, ratio_scale_pct, snap });
    }

    void execute_action_impact(const Event& ev) {
        const auto& act = source_data::ACTIONS[static_cast<size_t>(ev.action_id)];

        // 1. applies 순차 적용
        for (const ApplyId app_id : act.applies) {
            execute_apply(ev.time_ms, app_id, ev.ratio_scale_pct);
        }

        // 2. on_hit 및 on_impact 후속 places 배치
        if (act.on_hit != PlaceId::COUNT) {
            schedule_place(ev.time_ms, act.on_hit, ev.snapshot);
        }
        if (act.on_impact != PlaceId::COUNT) {
            schedule_place(ev.time_ms, act.on_impact, ev.snapshot);
        }
    }

    void schedule_place(int32_t time_ms, PlaceId place_id, const CasterSnapshot& snap) {
        const auto& pl = source_data::PLACES[static_cast<size_t>(place_id)];
        const int32_t interval_ms = scale_by_speed(pl.tick_interval_default, snap.tick_speed_change, -99);
        const int32_t duration_ms = std::max(0, mul_div_clamp(pl.tick_duration_default, 100 + snap.tick_duration_change, 100, 0, HARD_MAX));

        if (duration_ms == 0) {
            // tick_duration_current == 0 이면 즉시 1회 발동
            queue_.push_back({ time_ms, Event::Type::PlaceTick, ActionId::COUNT, place_id, 1, 100, snap });
            return;
        }

        // ceil(duration / interval) 회 발동, k번째 시점은 min(k * interval, duration)
        const int32_t count = (duration_ms + interval_ms - 1) / interval_ms;
        std::printf("[%4dms] Place 배치 : %-12s (간격=%dms, 지속=%dms, 총 %d회 틱)\n",
                    time_ms, pl.name, interval_ms, duration_ms, count);

        for (int32_t k = 1; k <= count; ++k) {
            const int32_t offset = std::min(k * interval_ms, duration_ms);
            queue_.push_back({ time_ms + offset, Event::Type::PlaceTick, ActionId::COUNT, place_id, k, 100, snap });
        }
    }

    void execute_place_tick(const Event& ev) {
        const auto& pl = source_data::PLACES[static_cast<size_t>(ev.place_id)];
        // n번째 배치의 ratio 변동 배율: clamp64(100 + tick_factor * n, 0, HARD_MAX)
        const int32_t factor_pct = clamp64(100LL + static_cast<int64_t>(pl.tick_factor) * ev.tick_index, 0, HARD_MAX);
        std::printf("[%4dms]   -> Place 틱 #%d (%s, 배율=%d%%)\n", ev.time_ms, ev.tick_index, pl.name, factor_pct);
        schedule_action(ev.time_ms, pl.action, factor_pct);
    }

    void execute_apply(int32_t time_ms, ApplyId app_id, int32_t ratio_scale_pct) {
        const auto& app = source_data::APPLIES[static_cast<size_t>(app_id)];
        EntityInstance& target = (app.target == TargetFilter::Enemy) ? enemy_unit : main_unit;

        // holder 결정 (target 예약어 또는 특정 엔티티)
        const EntityInstance& holder = (app.holder == HolderRef::Target)
            ? target
            : resolve_entity(static_cast<EntityId>(app.holder));

        // tick_factor가 반영된 최종 ratio 산출
        const int32_t effective_ratio = mul_div_clamp(app.ratio, ratio_scale_pct, 100, HARD_MIN, HARD_MAX);
        const int32_t src_val = holder.read_source(app.source);
        const int32_t delta_amount = mul_div_clamp(src_val, effective_ratio, 100, HARD_MIN, HARD_MAX);

        if (app.dest.is_hp_current) {
            target.hp_current = clamp64(static_cast<int64_t>(target.hp_current) + delta_amount, 0, target.max_hp.current());
            std::printf("[%4dms]   * Apply [%-13s] -> %s HP %+d (현재 HP: %d/%d)\n",
                        time_ms, app.name, target.label, delta_amount, target.hp_current, target.max_hp.current());
        } else {
            target.apply_delta_mask(app.dest.delta_mask, delta_amount);
            std::printf("[%4dms]   * Apply [%-13s] -> %s DeltaMask(0x%X) %+d%% (공속:%d%%, 이속:%d%%)\n",
                        time_ms, app.name, target.label, app.dest.delta_mask, delta_amount,
                        target.attack_speed.current(), target.movement_speed.current());
        }
    }

    void drain_events() {
        while (!queue_.empty()) {
            // 가장 빠른 시간의 이벤트 추출
            auto it = std::min_element(queue_.begin(), queue_.end(),
                                       [](const Event& a, const Event& b) { return a.time_ms < b.time_ms; });
            Event ev = *it;
            queue_.erase(it);

            if (ev.type == Event::Type::ActionImpact) {
                execute_action_impact(ev);
            } else {
                execute_place_tick(ev);
            }
        }
    }
};

} // namespace udoc

int main() {
    udoc::BattleSimulator sim;

    // 1. 기본 2연타 콤보 + on_hit 처형 추가 피해
    sim.run_sequence(udoc::SequenceId::NormalAttack, 0);

    // 2. 토템 소환(가속 버프 + 감쇠 연타 장판) -> 구체 발사(점진 증폭 장판 + 둔화 디버프)
    sim.run_sequence(udoc::SequenceId::UltimateZone, 2000);

    return 0;
}