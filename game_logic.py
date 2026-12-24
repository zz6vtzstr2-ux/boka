# game_logic.py
import random
import math
from cards_data import CARDS, CARD_BY_NAME
from combos_data import COMBOS, SPECIAL_CARDS
from bonds_data import (
    RELATION_BONDS, REGION_BONDS, REGION_BONUS_BY_COUNT,
    POSITION_BONDS, POSITION_BONUS, ENEMY_BONDS,
)

# ========== 抽卡 ==========
def draw_card():
    return [random.choice(CARDS)], "normal"

# ========== 星级 / 等级 ==========
def get_level(star, quality):
    quality_index = {"白": 0, "绿": 1, "蓝": 2, "紫": 3, "橙": 4}
    return quality_index[quality] * 5 + star

def get_quality_star(level):
    qualities = ["白", "绿", "蓝", "紫", "橙"]
    quality_index = (level - 1) // 5
    star = (level - 1) % 5 + 1
    return qualities[quality_index], star

def upgrade_cost(level):
    return level

def can_upgrade(level, duplicate_count):
    return duplicate_count >= upgrade_cost(level)

def star_bonus(level):
    """
    星级加成：升一级 +1 攻 +1 防。
    level 1 = 原始攻防（+0/+0）
    level 25 = +24/+24
    """
    bonus = max(0, level - 1)
    return bonus, bonus

def card_with_level(card, level=1):
    """返回卡的攻防（含星级加成）"""
    atk_b, def_b = star_bonus(level)
    return card["atk"] + atk_b, card["def"] + def_b

# ========== 建筑产出 ==========
def building_output(card, attr_key, level):
    base = card[attr_key]
    multiplier = 1.0 + level * 0.01
    return base * multiplier

def total_output(buildings, building_cards, deputies=None):
    attr_map = {1: "lead", 2: "might", 3: "intel", 4: "politics", 5: "charm"}
    total = 0
    for bid, attr in attr_map.items():
        level = buildings.get(str(bid), 0)
        card_id = building_cards.get(str(bid))
        if card_id:
            card = next((c for c in CARDS if c["id"] == card_id), None)
            if card:
                total += building_output(card, attr, level)
        if deputies and str(bid) in deputies:
            dep_id = deputies[str(bid)]
            dep_card = next((c for c in CARDS if c["id"] == dep_id), None)
            if dep_card:
                total += building_output(dep_card, attr, level)
    return total

# ========== 组合技计算 ==========
def _resolve_formula(formula, cards, combo_members):
    """
    解析 atk / def 公式。
    formula 可能是：
      - 数字：直接返回
      - "avg + X"：平均值 + X
      - "卡名.atk + X"：指定卡的攻击（含星级）+ X
      - "卡名.def + X"：指定卡的防御（含星级）+ X
      - "wu_yong_atk + 10"：吴用 atk + 10（旧兼容）
      - "other_def"：另一张卡的 def（旧兼容）
    cards 是 list of dict（已含 level 字段）
    """
    # 数字
    if isinstance(formula, (int, float)):
        return float(formula)

    if not isinstance(formula, str):
        return 0.0

    s = formula.strip()

    # 旧兼容：wu_yong_atk + 10
    if s == "wu_yong_atk + 10":
        wu = next((c for c in cards if c["name"] == "吴用"), None)
        if wu:
            a, _ = card_with_level(wu, wu.get("level", 1))
            return a + 10
        return 0.0

    if s == "other_def":
        other = next((c for c in cards if c["name"] != "吴用"), None)
        if other:
            _, d = card_with_level(other, other.get("level", 1))
            return d
        return 0.0

    # avg + X
    if s.startswith("avg"):
        try:
            bonus = float(s.split("+")[1].strip())
        except Exception:
            bonus = 0.0
        atks = [card_with_level(c, c.get("level", 1))[0] for c in cards]
        return sum(atks) / len(atks) + bonus

    # 卡名.atk + X / 卡名.def + X
    if ".atk" in s or ".def" in s:
        # 解析 "李逵.atk + 5"
        parts = s.split(".")
        card_name = parts[0].strip()
        rest = parts[1]  # "atk + 5" 或 "def + 50"
        # 找目标卡
        target = None
        for c in cards:
            if c["name"] == card_name:
                target = c
                break
        if not target:
            return 0.0
        # 解析加成
        try:
            bonus = float(rest.split("+")[1].strip())
        except Exception:
            bonus = 0.0
        # 取对应属性
        if "atk" in rest:
            base_val, _ = card_with_level(target, target.get("level", 1))
        else:
            _, base_val = card_with_level(target, target.get("level", 1))
        return base_val + bonus

    return 0.0


def calc_combo_stats(cards):
    """
    cards: list of dict（每张卡已含 level 字段）
    返回 (atk, def, combo_name) 或 (None, None, None)
    """
    if not cards:
        return None, None, None

    if len(cards) == 1:
        a, d = card_with_level(cards[0], cards[0].get("level", 1))
        return a, d, None

    names = [c["name"] for c in cards]

    # 优先检查特殊组合（按名称集合严格匹配）
    for combo in COMBOS:
        members = combo["members"]
        if "*" in members:
            continue
        if set(members) == set(names):
            # 特判"双炸"：返回 (None, None, "双炸")
            if combo.get("special") == "double_bomb":
                return None, None, "双炸"
            atk = _resolve_formula(combo["atk"], cards, members)
            dfn = _resolve_formula(combo["def"], cards, members)
            return atk, dfn, combo["name"]

    # 智多星（吴用 + 任意 1 张，但"任意"不能是美女、炸弹）
    for combo in COMBOS:
        members = combo["members"]
        if "*" in members:
            if members[0] in names and len(cards) == 2:
                wu = next((c for c in cards if c["name"] == "吴用"), None)
                other = next((c for c in cards if c["name"] != "吴用"), None)
                if wu and other:
                    # 排除美女、炸弹
                    if other["name"] in ("扈三娘", "白胜", "孙二娘"):
                        continue
                    a, _ = card_with_level(wu, wu.get("level", 1))
                    _, d = card_with_level(other, other.get("level", 1))
                    return a + 10, d, combo["name"]

    return None, None, None

# ========== 天梯积分（搏卡） ==========
def calc_score_change(my_score, rank, total_players, base_scores, opp_avg_score):
    base = base_scores.get(rank, 0)
    if base == 0:
        return 0
    k = 0.5
    ratio = (opp_avg_score + 1000) / (my_score + 1000)
    coef = 1 + k * math.log(ratio)
    coef = max(0.5, min(3.0, coef))
    if base > 0:
        return round(base * coef)
    else:
        return round(base / coef)

# ========== 挑战建材 ==========
def challenge_materials(level, win_index):
    if win_index >= 10:
        decay = 0.15
    else:
        decay = [1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2, 0.15][win_index]
    coef = 1.0 + (level - 1) / 500 * 1.8
    raw = 18 * coef * decay
    integer = int(raw)
    fraction = raw - integer
    if random.random() < fraction:
        return integer + 1
    return integer

# ========== 世界 Boss 疲劳 ==========
FATIGUE_COEF_TABLE = {
    0: 1.00,   # 第 1 次
    1: 0.88,   # 第 2 次
    2: 0.78,   # 第 3 次
    3: 0.69,   # 第 4 次
    4: 0.61,   # 第 5 次
    5: 0.54,   # 第 6 次
    6: 0.47,   # 第 7 次
    7: 0.42,   # 第 8 次
    8: 0.37,   # 第 9 次
    9: 0.33,   # 第 10 次
    10: 0.29,  # 第 11 次
    11: 0.25,  # 第 12 次
    12: 0.22,  # 第 13 次
    13: 0.20,  # 第 14 次
}

def fatigue_coef(times):
    if times < 0:
        return 1.0
    if times >= 14:
        return 0.0
    return FATIGUE_COEF_TABLE[times]

# ========== 世界 Boss 伤害 ==========
def boss_deck_damage_with_bond(deck, weak_attr, fatigue_data):
    bond_map = calc_bond_bonus_for_deck(deck)
    attrs = ["lead", "might", "intel", "politics", "charm"]
    total = 0
    for card in deck:
        times = fatigue_data.get(str(card["id"]), 0)
        bonus, penalty = bond_map.get(card["name"], (0.0, 0.0))
        fc = fatigue_coef(times)
        main_panel = card[weak_attr]
        other_panel = sum(card[a] for a in attrs if a != weak_attr)
        panel_base = main_panel * 3 + other_panel
        multiplier = max(0.0, 1.0 + bonus - penalty)
        total += int(panel_base * multiplier * fc)
    return total

# ========== 世界 Boss 血量 ==========
def boss_hp(week_num):
    return int((15 + (week_num - 1) * 0.4) * 10000)

# ========== 羁绊计算 ==========
def calc_relation_bonus(deck_names):
    """每张卡取它参与的所有关系组中最高加成。"""
    result = {}
    for name in deck_names:
        candidates = []
        for bond in RELATION_BONDS:
            for group in bond["groups"]:
                if name in group and all(n in deck_names for n in group):
                    bonus_rule = bond["bonus"]
                    if isinstance(bonus_rule, dict):
                        cnt = len(group)
                        bonus = bonus_rule.get(cnt, bonus_rule.get(max(bonus_rule.keys()), 0))
                    else:
                        bonus = bonus_rule
                    candidates.append(bonus)
        if candidates:
            result[name] = max(candidates)
    return result


def calc_region_bonus(deck_names):
    result = {}
    for name in deck_names:
        candidates = []
        for region in REGION_BONDS:
            if name not in region["members"]:
                continue
            members_in = [n for n in region["members"] if n in deck_names]
            if len(members_in) < 2:
                continue
            bonus = REGION_BONUS_BY_COUNT.get(min(len(members_in), 5), 0)
            candidates.append(bonus)
        if candidates:
            result[name] = max(candidates)
    return result


def calc_position_bonus(deck_names):
    result = {}
    for name in deck_names:
        candidates = []
        for position in POSITION_BONDS:
            if name not in position["members"]:
                continue
            members_in = [n for n in position["members"] if n in deck_names]
            if len(members_in) < 2:
                continue
            tier = position.get("tier", "normal")
            bonus_table = POSITION_BONUS.get(tier, POSITION_BONUS["normal"])
            bonus = bonus_table.get(min(len(members_in), 5), 0)
            candidates.append(bonus)
        if candidates:
            result[name] = max(candidates)
    return result


def calc_enemy_bonus(deck_names):
    result = {}
    for name in deck_names:
        candidates = []
        for bond in ENEMY_BONDS:
            for group in bond["groups"]:
                if name in group and all(n in deck_names for n in group):
                    candidates.append(bond["penalty"])
        if candidates:
            result[name] = max(candidates)
    return result


def calc_bonds_per_card(deck_names):
    """每张卡每类的最优加成 + 生效组（同值可能有多个）。内部用。"""
    deck_set = set(deck_names)
    result = {n: {} for n in deck_names}

    for name in deck_names:
        # 关系类
        candidates = []
        for bond in RELATION_BONDS:
            for group in bond["groups"]:
                if name in group and all(n in deck_set for n in group):
                    bonus_rule = bond["bonus"]
                    if isinstance(bonus_rule, dict):
                        cnt = len(group)
                        bonus = bonus_rule.get(cnt, bonus_rule.get(max(bonus_rule.keys()), 0))
                    else:
                        bonus = bonus_rule
                    candidates.append({"name": bond["name"], "members": list(group), "value": bonus})
        if candidates:
            best = max(c["value"] for c in candidates)
            top = [c for c in candidates if abs(c["value"] - best) < 1e-9]
            result[name]["relation"] = {"bonus": best, "groups": top}

        # 地域类
        candidates = []
        for region in REGION_BONDS:
            if name not in region["members"]:
                continue
            members_in = [n for n in region["members"] if n in deck_set]
            if len(members_in) < 2:
                continue
            bonus = REGION_BONUS_BY_COUNT.get(min(len(members_in), 5), 0)
            candidates.append({"name": region["name"], "members": members_in, "value": bonus})
        if candidates:
            best = max(c["value"] for c in candidates)
            top = [c for c in candidates if abs(c["value"] - best) < 1e-9]
            result[name]["region"] = {"bonus": best, "groups": top}

        # 职位类
        candidates = []
        for position in POSITION_BONDS:
            if name not in position["members"]:
                continue
            members_in = [n for n in position["members"] if n in deck_set]
            if len(members_in) < 2:
                continue
            tier = position.get("tier", "normal")
            bonus_table = POSITION_BONUS.get(tier, POSITION_BONUS["normal"])
            bonus = bonus_table.get(min(len(members_in), 5), 0)
            candidates.append({"name": position["name"], "members": members_in, "value": bonus})
        if candidates:
            best = max(c["value"] for c in candidates)
            top = [c for c in candidates if abs(c["value"] - best) < 1e-9]
            result[name]["position"] = {"bonus": best, "groups": top}

        # 仇敌类
        candidates = []
        for bond in ENEMY_BONDS:
            for group in bond["groups"]:
                if name in group and all(n in deck_set for n in group):
                    candidates.append({"name": bond["name"], "members": list(group), "value": bond["penalty"]})
        if candidates:
            worst = max(c["value"] for c in candidates)
            worst_list = [c for c in candidates if abs(c["value"] - worst) < 1e-9]
            result[name]["enemy"] = {"bonus": worst, "groups": worst_list}

    return result

def _all_hit_groups_for_name(bond_name, bond_type, deck_set):
    """返回指定 name 的所有命中组（所有成员都在卡组里）。"""
    groups = []
    if bond_type == "relation":
        for bond in RELATION_BONDS:
            if bond["name"] != bond_name:
                continue
            for group in bond["groups"]:
                if all(n in deck_set for n in group):
                    groups.append({"name": bond["name"], "members": list(group)})
    elif bond_type == "region":
        for region in REGION_BONDS:
            if region["name"] != bond_name:
                continue
            members_in = [n for n in region["members"] if n in deck_set]
            if len(members_in) >= 2:
                groups.append({"name": region["name"], "members": members_in})
    elif bond_type == "position":
        for position in POSITION_BONDS:
            if position["name"] != bond_name:
                continue
            members_in = [n for n in position["members"] if n in deck_set]
            if len(members_in) >= 2:
                groups.append({"name": position["name"], "members": members_in})
    elif bond_type == "enemy":
        for bond in ENEMY_BONDS:
            if bond["name"] != bond_name:
                continue
            for group in bond["groups"]:
                if all(n in deck_set for n in group):
                    groups.append({"name": bond["name"], "members": list(group)})
    return groups
    
def _bonds_support_count(group, bond_type, per_card):
    """该组里有多少人把该组当自己该类生效。"""
    gset = set(group["members"])
    cnt = 0
    for member in group["members"]:
        m_best = per_card.get(member, {}).get(bond_type)
        if not m_best:
            continue
        for mg in m_best["groups"]:
            if mg["name"] == group["name"] and set(mg["members"]) == gset:
                cnt += 1
                break
    return cnt

def calc_bonds_display(deck_names):
    """
    每张卡的展示词条列表。
    规则：
      - 每卡每类选 1 个 normal（同值多个 name 时：总覆盖人数多优先，相同按数据顺序）
      - 其他同值 name → disabled
      - 低值 name → 若该组里只有 1 人把它当 normal，则 disabled
      - 同 name 的多个组，合并成员
    """
    deck_set = set(deck_names)
    per_card = calc_bonds_per_card(deck_names)
    result = {n: [] for n in deck_names}

    def find_sub(name, bond_type, best):
        subs = []
        if bond_type == "relation":
            for bond in RELATION_BONDS:
                for group in bond["groups"]:
                    if name in group and all(n in deck_set for n in group):
                        bonus_rule = bond["bonus"]
                        if isinstance(bonus_rule, dict):
                            cnt = len(group)
                            bonus = bonus_rule.get(cnt, bonus_rule.get(max(bonus_rule.keys()), 0))
                        else:
                            bonus = bonus_rule
                        if bonus < best - 1e-9:
                            subs.append({"name": bond["name"], "members": list(group), "value": bonus})
        elif bond_type == "region":
            for region in REGION_BONDS:
                if name not in region["members"]:
                    continue
                members_in = [n for n in region["members"] if n in deck_set]
                if len(members_in) < 2:
                    continue
                bonus = REGION_BONUS_BY_COUNT.get(min(len(members_in), 5), 0)
                if bonus < best - 1e-9:
                    subs.append({"name": region["name"], "members": members_in, "value": bonus})
        elif bond_type == "position":
            for position in POSITION_BONDS:
                if name not in position["members"]:
                    continue
                members_in = [n for n in position["members"] if n in deck_set]
                if len(members_in) < 2:
                    continue
                tier = position.get("tier", "normal")
                bonus_table = POSITION_BONUS.get(tier, POSITION_BONUS["normal"])
                bonus = bonus_table.get(min(len(members_in), 5), 0)
                if bonus < best - 1e-9:
                    subs.append({"name": position["name"], "members": members_in, "value": bonus})
        elif bond_type == "enemy":
            for bond in ENEMY_BONDS:
                for group in bond["groups"]:
                    if name in group and all(n in deck_set for n in group):
                        if bond["penalty"] < best - 1e-9:
                            subs.append({"name": bond["name"], "members": list(group), "value": bond["penalty"]})
        return subs

    for name in deck_names:
        for bond_type in ["relation", "region", "position", "enemy"]:
            best_info = per_card.get(name, {}).get(bond_type)
            if not best_info:
                continue
            best = best_info["bonus"]
            top_groups = best_info["groups"]

            # 按 name 分组
            by_name = {}
            for g in top_groups:
                by_name.setdefault(g["name"], []).append(g)

            name_coverage = {}
            name_all_members = {}
            name_groups = {}
            for n in by_name.keys():
                all_groups = _all_hit_groups_for_name(n, bond_type, deck_set)
                # name_coverage 仍用「所有命中组」的并集（用于同值多 name 排序）
                all_members_all = set()
                for g in all_groups:
                    all_members_all.update(g["members"])
                name_coverage[n] = len(all_members_all)

                # members / groups 按「当前卡参与」过滤
                groups_for_card = [list(g["members"]) for g in all_groups if name in g["members"]]
                members_for_card = set()
                for g in groups_for_card:
                    members_for_card.update(g)
                name_all_members[n] = sorted(members_for_card)
                name_groups[n] = groups_for_card

            # 数据顺序（top_groups 里首次出现的索引）
            first_idx = {}
            for i, g in enumerate(top_groups):
                if g["name"] not in first_idx:
                    first_idx[g["name"]] = i

            sorted_names = sorted(
                by_name.keys(),
                key=lambda n: (-name_coverage[n], first_idx[n])
            )

            primary_name = sorted_names[0]
            result[name].append({
                "type": bond_type, "name": primary_name,
                "members": name_all_members[primary_name],
                "groups": name_groups[primary_name],
                "value": best,
                "status": "normal",
            })
            for n in sorted_names[1:]:
                result[name].append({
                    "type": bond_type, "name": n,
                    "members": name_all_members[n],
                    "groups": name_groups[n],
                    "value": best,
                    "status": "disabled",
                })

            # 低值组
            for g in find_sub(name, bond_type, best):
                if _bonds_support_count(g, bond_type, per_card) == 1:
                    result[name].append({
                        "type": bond_type, "name": g["name"],
                        "members": g["members"],
                        "groups": [list(g["members"])],
                        "value": g["value"],
                        "status": "disabled",
                    })

    return result

def calc_damage_detail(deck, weak_attr, fatigue_data):
    """每卡伤害明细，用于弹窗展示。"""
    bond_map = calc_bond_bonus_for_deck(deck)
    per_card = calc_bonds_per_card([c["name"] for c in deck])
    attrs = ["lead", "might", "intel", "politics", "charm"]
    other_attrs = [a for a in attrs if a != weak_attr]

    details = []
    total = 0
    for card in deck:
        times = fatigue_data.get(str(card["id"]), 0)
        fc = fatigue_coef(times)
        main_panel = card[weak_attr]
        other_panel = sum(card[a] for a in other_attrs)
        panel_base = main_panel * 3 + other_panel

        bonus, penalty = bond_map.get(card["name"], (0.0, 0.0))
        multiplier = max(0.0, 1.0 + bonus - penalty)
        final_damage = int(panel_base * multiplier * fc)
        total += final_damage

        pc = per_card.get(card["name"], {})
        rel_b = pc.get("relation", {}).get("bonus", 0)
        reg_b = pc.get("region", {}).get("bonus", 0)
        pos_b = pc.get("position", {}).get("bonus", 0)
        ene_p = pc.get("enemy", {}).get("bonus", 0)

        details.append({
            "id": card["id"], "name": card["name"],
            "nick": card.get("nick", ""),
            "fatigue_times": times,
            "fatigue_coef_pct": round(fc * 100),
            "main_panel": main_panel,
            "other_panel": other_panel,
            "panel_base": panel_base,
            "rel_bonus": round(rel_b * 100),
            "reg_bonus": round(reg_b * 100),
            "pos_bonus": round(pos_b * 100),
            "ene_penalty": round(ene_p * 100),
            "multiplier_pct": round(multiplier * 100),
            "final_damage": final_damage,
        })

    return {"total": total, "cards": details}

def calc_bond_bonus_for_deck(deck):
    deck_names = [c["name"] for c in deck]
    rel = calc_relation_bonus(deck_names)
    reg = calc_region_bonus(deck_names)
    pos = calc_position_bonus(deck_names)
    ene = calc_enemy_bonus(deck_names)
    result = {}
    all_names = set(rel.keys()) | set(reg.keys()) | set(pos.keys()) | set(ene.keys())
    for n in all_names:
        bonus = rel.get(n, 0) + reg.get(n, 0) + pos.get(n, 0)
        penalty = ene.get(n, 0)
        result[n] = (bonus, penalty)
    return result
