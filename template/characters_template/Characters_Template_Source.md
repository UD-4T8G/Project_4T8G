---

magic: "UDOC/1"

caster_key: characters_template

# 1. 상수 매크로 (integer 필드 치환 전용)
defines:
  BASE_HP: 10000
  BASE_ATK: 100
  BASE_SPD: 100
  ONE_SEC: 1000
  TRIPLE_REPEAT: 300

# 2. 델타(change) 묶음 매크로 (applies.dest 일괄 적용 전용)
groups:
  # 이동속도와 공격속도를 동시에 깎는 복합 둔화
  cripple_speed:
    - movement_speed_change
    - attack_speed_change
  # 공격속도와 장판 틱 속도를 동시에 높이는 가속 버프
  cast_haste:
    - attack_speed_change
    - tick_speed_change
  # 투사체 크기·속도·지속시간을 한 번에 증폭
  projectile_amplify:
    - projectile_aoe_change
    - projectile_speed_change
    - projectile_duration_change

# 3. 개체 목록 (주인과 소환수는 동일 깊이에 배치)
entities:
  main:
    values:
      max_hp_default: BASE_HP
      damage_default: BASE_ATK
      movement_speed_default: BASE_SPD
      attack_speed_default: BASE_SPD
  totem:
    values:
      max_hp_default: 2000
      damage_default: 40
      movement_speed_default: 0
      attack_speed_default: BASE_SPD

# 4. 단일 효과 정의 (applies)
applies:
  # [기본 물리 피해] 시전자 공격력 100%만큼 적 현재 체력 감소
  basic_strike:
    caster: main
    targets: [ enemy ]
    dest: hp_current
    holder: main
    source: damage_current
    ratio: -100
    fixed: false

  # [처형 추가 피해] 적의 잃은 체력(lost_hp_current)의 25%만큼 추가 피해
  execute_bonus:
    caster: main
    targets: [ enemy ]
    dest: hp_current
    holder: target
    source: lost_hp_current
    ratio: -25
    fixed: false

  # [고정 비율 회복] 시전자 최대 체력의 10%만큼 아군 회복 (change 무시)
  self_heal:
    caster: main
    targets: [ ally ]
    dest: hp_current
    holder: main
    source: max_hp_current
    ratio: 10
    fixed: true

  # [복합 둔화 디버프] 시전자 공격력 30% 수치만큼 적의 이속·공속 동시 감소
  slow_curse:
    caster: main
    targets: [ enemy ]
    dest: cripple_speed
    holder: main
    source: damage_current
    ratio: -30

  # [자가 가속 버프] 시전자 공속의 50%만큼 아군의 공속·장판 틱 속도 증가
  haste_buff:
    caster: main
    targets: [ ally ]
    dest: cast_haste
    holder: main
    source: attack_speed_current
    ratio: 50

  # [소환수 사격] 토템 자신의 공격력을 기준으로 적 타격
  totem_shot:
    caster: totem
    targets: [ enemy ]
    dest: hp_current
    holder: totem
    source: damage_current
    ratio: -100
    fixed: false

# 5. 지속 및 후속 배치 정의 (places)
places:
  # [즉시 단발 배치] tick_duration_default == 0 이므로 즉시 1회만 발동
  instant_burst:
    tick_interval_default: 0
    tick_duration_default: 0
    tick_factor: 0
    action: execute_aoe

  # [점진 증폭 장판] 0.5초마다 2초간 총 4회 발동, 틱마다 위력 25%p씩 상승
  ramping_zone:
    tick_interval_default: 500
    tick_duration_default: 2000
    tick_factor: 25
    action: flame_wave

  # [감쇠 연타 장판] 1초마다 3초간 총 3회 발동, 틱마다 위력 10%p씩 감소
  totem_barrage:
    tick_interval_default: ONE_SEC
    tick_duration_default: 3000
    tick_factor: -10
    action: totem_pulse

# 6. 스킬 및 투사체 단위 정의 (actions)
actions:
  # [근접/즉발 타격] duration 0이어도 생성 즉시 적중 판정 수행 후 on_hit 발동
  slash_hit:
    projectile_aoe_default: 150
    projectile_duration_default: 0
    projectile_speed_default: 0
    tags: [ basic, melee ]
    applies:
      - basic_strike
    on_hit: instant_burst
    on_impact: null

  # [on_hit 후속 광역기] 잃은 체력 비례 피해 + 체력 회복
  execute_aoe:
    projectile_aoe_default: 200
    projectile_duration_default: 0
    projectile_speed_default: 0
    tags: [ skill, execute ]
    applies:
      - execute_bonus
      - self_heal

  # [순수 스포너 액션] applies 없이 착탄 지점(on_impact)에 장판만 설치
  orb_cast:
    projectile_aoe_default: 50
    projectile_duration_default: 800
    projectile_speed_default: 100
    tags: [ skill, projectile ]
    applies: null
    on_hit: null
    on_impact: ramping_zone

  # [장판 내부 틱 액션] ramping_zone이 주기적으로 생성하는 화염 파동
  flame_wave:
    projectile_aoe_default: 300
    projectile_duration_default: 0
    projectile_speed_default: 0
    tags: [ skill, zone, dot ]
    applies:
      - basic_strike
      - slow_curse

  # [자가 버프 + 토템 설치] 아군에게 가속을 걸고 설치 지점에 토템 포격 배치
  totem_cast:
    projectile_aoe_default: 100
    projectile_duration_default: 0
    projectile_speed_default: 0
    tags: [ summon, buff ]
    applies:
      - haste_buff
    on_impact: totem_barrage

  # [토템 개별 공격] totem 엔티티의 공격력을 참조하는 투사체
  totem_pulse:
    projectile_aoe_default: 120
    projectile_duration_default: 500
    projectile_speed_default: 200
    tags: [ summon, projectile ]
    applies:
      - totem_shot

# 7. 점사 및 스킬 시퀀스 정의 (sequences)
sequences:
  # [기본 2연타 콤보]
  normal_attack:
    steps:
      - action: slash_hit
        windup: 300
        recovery: 200
        repeat: 100
      - action: slash_hit
        windup: 400
        recovery: 300
        repeat: 100

  # [3연속 속사] repeat: 300으로 동일 스텝 3회 반복
  burst_volley:
    steps:
      - action: slash_hit
        windup: 150
        recovery: 100
        repeat: TRIPLE_REPEAT

  # [소환 후 장판 연계 시퀀스]
  ultimate_zone:
    steps:
      - action: totem_cast
        windup: 200
        recovery: 100
        repeat: 100
      - action: orb_cast
        windup: 500
        recovery: 400
        repeat: 100

---
