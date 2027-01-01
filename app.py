# app.py
import os
import random
import math
import threading

_boss_lock = threading.Lock()
_boka_month_lock = threading.Lock()
from datetime import datetime, timedelta, date
from flask import Flask, render_template, request, jsonify, redirect, url_for, send_from_directory, make_response
import time as _time
os.environ['TZ'] = 'Asia/Shanghai'
try:
    _time.tzset()
except AttributeError:
    pass
from flask_login import LoginManager, login_user, login_required, logout_user, current_user
from models import (
    db, User, ClassCollection,
    WorldBoss, BossDeck, BossDamage, BossBattle,
    BokaRoom, BokaPlayer,
    BokaGame, BokaGamePlayer, BokaGameRecord,
    ChallengeRecord, Mail, BossFightRecord,
    BokaMonthState,
)
from cards_data import CARDS, CARD_BY_NAME, CARD_BY_ID
from combos_data import COMBOS, SPECIAL_CARDS
from game_logic import (
    draw_card, get_quality_star,
    building_output, total_output, calc_combo_stats,
    calc_score_change, challenge_materials,
    fatigue_coef,
    boss_deck_damage_with_bond,
    calc_bond_bonus_for_deck,
    calc_bonds_display, calc_damage_detail,
    card_with_level, star_bonus,
)

app = Flask(__name__)
from flask_compress import Compress
Compress(app)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'dev-secret-change-me')

database_url = os.environ.get('DATABASE_URL', 'sqlite:///game.db')
if database_url.startswith('postgres://'):
    database_url = database_url.replace('postgres://', 'postgresql://', 1)
if database_url.startswith('postgresql://'):
    database_url = database_url.replace('postgresql://', 'postgresql+psycopg://', 1)
app.config['SQLALCHEMY_DATABASE_URI'] = database_url
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
    'pool_pre_ping': False,
    'pool_recycle': 300,
    'pool_size': 10,
    'max_overflow': 20,
}
db.init_app(app)

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'

@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))

ATTR_MAP = {1: "lead", 2: "might", 3: "intel", 4: "politics", 5: "charm"}
ATTR_NAMES = {1: "聚义厅", 2: "演武场", 3: "天机阁", 4: "政务堂", 5: "聚贤庄"}
ATTR_CN = {"lead": "统率", "might": "武力", "intel": "智力", "politics": "政治", "charm": "魅力"}

QUALITY_COLORS = {
    "白": "#d0d0d0", "绿": "#5cb85c", "蓝": "#4a90d9",
    "紫": "#a06cd5", "橙": "#f5a623",
}

ATTR_COLORS = {
    "lead": "#c8e0c8", "might": "#e8c8b8", "intel": "#d8c8e8",
    "politics": "#f0dcb0", "charm": "#e8b8c8",
}

BOSS_LIST = [
    {"name": "方腊", "troop": "先锋营"},
    {"name": "高俅", "troop": "中军帐"},
    {"name": "童贯", "troop": "军机处"},
    {"name": "蔡京", "troop": "粮草营"},
    {"name": "辽国元帅", "troop": "招贤馆"},
]

WEAK_ATTR_KEYS = ["lead", "might", "intel", "politics", "charm"]

BOSS_REWARD_RATIO = {
    1: 1.00, 2: 0.80, 3: 0.72, 4: 0.66, 5: 0.60,
    6: 0.55, 7: 0.50, 8: 0.46, 9: 0.42, 10: 0.38,
    11: 0.35, 12: 0.32, 13: 0.29, 14: 0.27, 15: 0.25,
    16: 0.23, 17: 0.21, 18: 0.19, 19: 0.17, 20: 0.15,
}

BOSS_FIRST_REWARD_BASE = 5.0
BOSS_FIRST_REWARD_STEP = 0.1

# ========== Boka 月结算 ==========
BOKA_AIR_WALL_CAP = 6000

BOKA_MONTH_REWARD_BASE = 5.0
BOKA_MONTH_REWARD_STEP = 0.1
BOKA_MONTH_REWARD_RATIO = {
    1: 1.00, 2: 0.80, 3: 0.72, 4: 0.66, 5: 0.60,
    6: 0.55, 7: 0.50, 8: 0.46, 9: 0.42, 10: 0.38,
    11: 0.35, 12: 0.32, 13: 0.29, 14: 0.27, 15: 0.25,
    16: 0.23, 17: 0.21, 18: 0.19, 19: 0.17, 20: 0.15,
}

BOSS_BATTLE_DURATION_HOURS = 2
BOSS_DAILY_LIMIT = 2

ROOMS = {}

# ========== Boka 战斗时间轴（极速版） ==========
BOKA_TIME_REVEAL = 3.0  # 0~2秒：问号
BOKA_TIME_RESOLVE = 6.0 # 2~4秒：亮牌
BOKA_TIME_UPDATE = 8.0  # 4~7秒：亮暗，7秒后清空进下一轮

# ========== 挑战模式专属时间轴（经典版） ==========
CHALLENGE_TIME_REVEAL = 3.0  # 0~3秒：问号
CHALLENGE_TIME_RESOLVE = 6.0 # 3~6秒：亮牌
CHALLENGE_TIME_UPDATE = 8.0  # 6~8秒：亮暗，8秒后判定

BOKA_ROOM_CACHE = {}
CHALLENGE_GAME_CACHE = {}

# ========== 收藏数据迁移辅助 ==========
def normalize_collection(coll):
    new_coll = {}
    for cid, val in coll.items():
        if isinstance(val, int):
            new_coll[cid] = {"count": val, "level": 1}
        elif isinstance(val, dict):
            new_coll[cid] = {
                "count": int(val.get("count", 0)),
                "level": max(1, min(25, int(val.get("level", 1)))),
            }
    return new_coll

def ensure_collection_migrated(user):
    if not getattr(user, "collection_migrated", False):
        coll = user.get_collection()
        new_coll = normalize_collection(coll)
        user.set_collection(new_coll)
        user.collection_migrated = True
        db.session.commit()
        return new_coll
    return user.get_collection()

def level_to_quality_star(level):
    level = max(1, min(25, level))
    quality_index = (level - 1) // 5
    star = (level - 1) % 5 + 1
    qualities = ["白", "绿", "蓝", "紫", "橙"]
    return qualities[quality_index], star

def get_owned_max_attr(user):
    coll = ensure_collection_migrated(user)
    max_val = 1
    for c in CARDS:
        cid = str(c["id"])
        entry = coll.get(cid)
        if entry and entry.get("count", 0) > 0:
            lv = entry.get("level", 1)
            bonus = lv - 1
            for attr in ("lead", "might", "intel", "politics", "charm"):
                val = c[attr] + bonus
                if val > max_val:
                    max_val = val
    return max_val

# ========== 世界 Boss 周期管理 ==========
BOSS_EPOCH_MONDAY = datetime(2026, 10, 5, 6, 0, 0)

OFFICIAL_LAUNCH = datetime(2027, 1, 4, 6, 0, 0)

def get_boss_display_level():
    now = datetime.now()
    if now < OFFICIAL_LAUNCH:
        return 0
    weeks = int((now - OFFICIAL_LAUNCH).total_seconds() // (7 * 24 * 3600))
    return weeks + 1

def get_current_week_num():
    now = datetime.now()
    weekday = now.weekday()
    monday_6 = now.replace(hour=6, minute=0, second=0, microsecond=0)
    if weekday > 0 or now < monday_6:
        monday_6 = monday_6 - timedelta(days=weekday if weekday > 0 else 7)
    delta_days = (monday_6 - BOSS_EPOCH_MONDAY).days
    return max(1, delta_days // 7 + 1)

def get_current_week_start():
    now = datetime.now()
    weekday = now.weekday()
    monday_6 = now.replace(hour=6, minute=0, second=0, microsecond=0)
    if weekday > 0 or now < monday_6:
        monday_6 = monday_6 - timedelta(days=weekday if weekday > 0 else 7)
    return monday_6

def get_next_week_start():
    return get_current_week_start() + timedelta(days=7)

def get_current_season_start():
    now = datetime.now()
    first_6 = now.replace(day=1, hour=6, minute=0, second=0, microsecond=0)
    if now < first_6:
        prev_month_last = first_6 - timedelta(days=1)
        first_6 = prev_month_last.replace(day=1, hour=6, minute=0, second=0, microsecond=0)
    return first_6

def get_boka_month_key(dt=None):
    if dt is None:
        dt = datetime.now()
    first_6 = dt.replace(day=1, hour=6, minute=0, second=0, microsecond=0)
    if dt < first_6:
        prev_month_last = first_6 - timedelta(days=1)
        first_6 = prev_month_last.replace(day=1, hour=6, minute=0, second=0, microsecond=0)
    return f"{first_6.year}-{first_6.month:02d}"


def payout_boka_month(month_key, month_count):
    """月结算：按 User.score 排名发邮件、清空积分、记录冠军月份。"""
    all_users = User.query.filter(~User.username.startswith('ai_')).order_by(User.score.desc()).all()
    if not all_users:
        return

    # 计算当月的起止时间（每月 1 号 6 点为界）
    year, month = map(int, month_key.split('-'))
    month_start = datetime(year, month, 1, 6, 0, 0)
    if month == 12:
        month_end = datetime(year + 1, 1, 1, 6, 0, 0)
    else:
        month_end = datetime(year, month + 1, 1, 6, 0, 0)

    # 本月真正参与过的玩家（有 BokaGameRecord）
    participant_usernames = set(
        r.username for r in BokaGameRecord.query.filter(
            BokaGameRecord.played_at >= month_start,
            BokaGameRecord.played_at < month_end,
        ).all()
    )

    first_reward = BOKA_MONTH_REWARD_BASE + max(0, month_count - 1) * BOKA_MONTH_REWARD_STEP
    top_user = all_users[0] if all_users else None
    top_name = (top_user.nickname or top_user.username) if top_user else "无"
    top_score = top_user.score if top_user else 0
    now = datetime.now()

    participant_ids = set()

    # 前 20 名：参与 + score > 0
    ranked_users = [u for u in all_users if u.username in participant_usernames and (u.score or 0) > 0]
    for idx, u in enumerate(ranked_users[:20], start=1):
        participant_ids.add(u.id)
        ratio = BOKA_MONTH_REWARD_RATIO.get(idx, 0)
        if ratio <= 0:
            continue
        gold = int(first_reward * ratio)
        db.session.add(Mail(
            user_id=u.id,
            title=f"{month_key} Boka 月战报",
            content=f"{month_key} 赛季结果：\n"
                    f"全服第1名：{top_name}（{top_score} 积分）。\n"
                    f"你排名第 {idx} 名，获得 {gold} 金币。",
            gold=gold, materials=0,
            is_read=False, is_claimed=False, created_at=now,
        ))

    # 其他参与者：没进前 20，或 score ≤ 0
    for u in all_users:
        if u.username not in participant_usernames:
            continue
        if u.id in participant_ids:
            continue
        participant_ids.add(u.id)
        db.session.add(Mail(
            user_id=u.id,
            title=f"{month_key} Boka 月战报",
            content=f"{month_key} 赛季结果：\n"
                    f"全服第1名：{top_name}（{top_score} 积分）。\n"
                    f"你的积分：{u.score or 0}，未进入前 20 名。",
            gold=0, materials=0,
            is_read=False, is_claimed=False, created_at=now,
        ))

    # 未参与
    for u in all_users:
        if u.id in participant_ids:
            continue
        db.session.add(Mail(
            user_id=u.id,
            title=f"{month_key} Boka 月战报",
            content=f"{month_key} 赛季结果：\n"
                    f"全服第1名：{top_name}（{top_score} 积分）。\n"
                    f"你本月未参与 Boka。",
            gold=0, materials=0,
            is_read=False, is_claimed=False, created_at=now,
        ))

    # 冠军月份
    if top_user and top_score > 0:
        try:
            champion_months = top_user.get_champion_months()
            if not isinstance(champion_months, list):
                champion_months = []
            if month_key not in champion_months:
                champion_months.append(month_key)
                top_user.set_champion_months(champion_months)
        except Exception as e:
            print(f"⚠️ champion_months update failed: {e}", flush=True)

    User.query.filter(~User.username.startswith('ai_')).update({"score": 0})
    db.session.commit()


def ensure_boka_month_settled():
    with _boka_month_lock:
        return _ensure_boka_month_settled_body()


def _ensure_boka_month_settled_body():
    cur_month_key = get_boka_month_key()
    state = BokaMonthState.query.first()
    if state is None:
        state = BokaMonthState(month_key=cur_month_key, month_count=0)
        db.session.add(state)
        db.session.commit()
        return
    if state.month_key == cur_month_key:
        return

    settled_key = state.month_key or cur_month_key
    new_count = (state.month_count or 0) + 1
    if settled_key and settled_key < cur_month_key:
        try:
            payout_boka_month(settled_key, new_count)
        except Exception as e:
            db.session.rollback()
            print(f"⚠️ payout_boka_month failed: {e}", flush=True)
            return
    state.month_key = cur_month_key
    state.month_count = new_count
    db.session.commit()


def ensure_world_boss_safe():
    """safe 版本：抛异常时 rollback，避免 session 污染。"""
    try:
        ensure_world_boss()
    except Exception as e:
        db.session.rollback()
        print(f"⚠️ ensure_world_boss failed: {e}", flush=True)


def ensure_boka_month_settled_safe():
    try:
        ensure_boka_month_settled()
    except Exception as e:
        db.session.rollback()
        print(f"⚠️ ensure_boka_month_settled failed: {e}", flush=True)

def generate_weak_schedule():
    base = WEAK_ATTR_KEYS[:]
    random.shuffle(base)
    extra = random.sample(WEAK_ATTR_KEYS, 2)
    week = base + extra
    random.shuffle(week)
    return week

def json_dumps_safe(obj):
    import json
    return json.dumps(obj, ensure_ascii=False)

def json_loads_safe(s):
    import json
    try:
        return json.loads(s or "[]")
    except Exception:
        return []

def ensure_world_boss():
    with _boss_lock:
        return _ensure_world_boss_body()


def _ensure_world_boss_body():
    current_week = get_current_week_num()
    wb = WorldBoss.query.first()
    if wb is None:
        random.seed(current_week * 31)
        boss = random.choice(BOSS_LIST)
        max_hp = int((15 + (current_week - 1) * 0.4) * 10000)
        wb = WorldBoss(
            id=1, week_num=current_week,
            boss_name=boss["name"], boss_troop=boss["troop"],
            max_hp=max_hp, current_hp=max_hp,
            weak_schedule=json_dumps_safe(generate_weak_schedule()),
            started_at=datetime.now(), payout_done=False,
        )
        db.session.add(wb)
        db.session.commit()
        return wb
    if wb.week_num != current_week:
        try:
            payout_for_week(wb.week_num, wb.current_hp > 0)
        except Exception as e:
            db.session.rollback()
            print(f"⚠️ payout_for_week outer failed: {e}", flush=True)
        # 清理上周未完成的 Battle
        BossBattle.query.filter(
            BossBattle.week_num < current_week,
            BossBattle.finished == False,
        ).delete(synchronize_session=False)
        random.seed(current_week * 31)
        boss = random.choice(BOSS_LIST)
        max_hp = int((15 + (current_week - 1) * 0.4) * 10000)
        wb.week_num = current_week
        wb.boss_name = boss["name"]
        wb.boss_troop = boss["troop"]
        wb.max_hp = max_hp
        wb.current_hp = max_hp
        wb.weak_schedule = json_dumps_safe(generate_weak_schedule())
        wb.started_at = datetime.now()
        wb.killed_at = None
        wb.payout_done = False
        db.session.commit()
    return wb

def get_today_weak_attr(wb):
    schedule = json_loads_safe(wb.weak_schedule)
    if not schedule or len(schedule) < 7:
        return "might"
    idx = datetime.now().weekday()
    return schedule[idx]

def _split_gold_to_gs_copper(raw_gold):
    """金币浮点数 → (gold, silver, copper) 三元组（精确到铜）。"""
    copper_total = round(raw_gold * 10000)
    gold = copper_total // 10000
    silver = (copper_total % 10000) // 100
    copper = copper_total % 100
    return gold, silver, copper


def _format_reward_str(gold, silver, copper):
    parts = []
    if gold > 0: parts.append(f"{gold} 金币")
    if silver > 0: parts.append(f"{silver} 银币")
    if copper > 0: parts.append(f"{copper} 铜币")
    return " ".join(parts) if parts else "无奖励"

def payout_for_week(week_num, killed):
    try:
        records = BossDamage.query.filter_by(week_num=week_num).all()
        if not records:
            return
        records.sort(key=lambda r: r.total_damage, reverse=True)
        first_reward = BOSS_FIRST_REWARD_BASE + (week_num - 1) * BOSS_FIRST_REWARD_STEP
        multiplier = 1.0 if killed else 0.5

        top_user = None
        top_damage = 0
        for r in records:
            u = db.session.get(User, r.user_id)
            if u and not u.username.startswith('ai_'):
                top_user = u
                top_damage = r.total_damage
                break
        top_name = (top_user.nickname or top_user.username) if top_user else "无"

        battle_word = "击杀成功（全额奖励）" if killed else "未击杀（奖励减半）"
        now = datetime.now()

        top20_ids = set()
        for idx, r in enumerate(records[:20], start=1):
            top20_ids.add(r.user_id)
            ratio = BOSS_REWARD_RATIO.get(idx, 0)
            if ratio <= 0:
                continue
        g, s, c = _split_gold_to_gs_copper(first_reward * ratio * multiplier)
        reward_str = _format_reward_str(g, s, c)
        db.session.add(Mail(
            user_id=r.user_id,
            title=f"第 {week_num} 周 Boss 战报",
            content=f"本周 Boss 战况：{battle_word}。\n"
                    f"全服第1名：{top_name}（{top_damage} 伤害）。\n"
                    f"你排名第 {idx} 名，获得 {reward_str}。",
            gold=g,
            silver=s,
            copper=c,
            materials=0,
            is_read=False,
            is_claimed=False,
            created_at=now,
        ))

        for r in records[20:]:
            db.session.add(Mail(
                user_id=r.user_id,
                title=f"第 {week_num} 周 Boss 战报",
                content=f"本周 Boss 战况：{battle_word}。\n"
                        f"全服第1名：{top_name}（{top_damage} 伤害）。\n"
                        f"你的伤害：{r.total_damage}，未进入前 20 名，无额外奖励。",
                gold=0,
                materials=0,
                is_read=False,
                is_claimed=False,
                created_at=now,
            ))

        participant_ids = {r.user_id for r in records}
        all_users = User.query.all()
        for u in all_users:
            if u.username.startswith('ai_'):
                continue
            if u.id in participant_ids:
                continue
            db.session.add(Mail(
                user_id=u.id,
                title=f"第 {week_num} 周 Boss 战报",
                content=f"本周 Boss 战况：{battle_word}。\n"
                        f"全服第1名：{top_name}（{top_damage} 伤害）。\n"
                        f"你本周未参与 Boss 战。",
                gold=0,
                materials=0,
                is_read=False,
                is_claimed=False,
                created_at=now,
            ))

        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"⚠️ payout_for_week failed: {e}", flush=True)

def get_today_battle_count(user_id):
    now = datetime.now()
    today_6 = now.replace(hour=6, minute=0, second=0, microsecond=0)
    if now < today_6:
        today_6 = today_6 - timedelta(days=1)
    return BossBattle.query.filter(
        BossBattle.user_id == user_id,
        BossBattle.started_at >= today_6,
    ).count()

def get_active_battle(user_id):
    return BossBattle.query.filter_by(user_id=user_id, finished=False).first()

# ========== 静态文件路由 ==========
@app.route('/static/cards/<name>')
def serve_card(name):
    base = os.path.join(app.static_folder, 'cards')
    for ext in ['.PNG', '.png', '.JPG', '.jpg']:
        if name.lower().endswith(('.png', '.jpg')):
            stem = name.rsplit('.', 1)[0]
            path = os.path.join(base, stem + ext)
        else:
            path = os.path.join(base, name + ext)
        if os.path.exists(path):
            resp = make_response(send_from_directory(base, os.path.basename(path)))
            resp.headers['Cache-Control'] = 'public, max-age=31536000'
            return resp
    return "Not Found", 404

@app.route('/static/avatars/<name>')
def serve_avatar(name):
    base = os.path.join(app.static_folder, 'avatars')
    candidates = []
    if '.' in name and name.lower().endswith(('.png', '.jpg', '.jpeg')):
        # 先精确匹配请求的扩展名，再 fallback 到其它常见扩展名
        candidates.append(name)
        stem = name.rsplit('.', 1)[0]
        for ext in ['.jpg', '.JPG', '.png', '.PNG', '.jpeg', '.JPEG', '.webp', '.WEBP']:
            p = stem + ext
            if p != name:
                candidates.append(p)
    else:
        # 不带扩展名 → 按顺序找
        for ext in ['.jpg', '.JPG', '.png', '.PNG', '.jpeg', '.JPEG', '.webp', '.WEBP']:
            candidates.append(name + ext)
    for candidate in candidates:
        path = os.path.join(base, candidate)
        if os.path.exists(path):
            resp = make_response(send_from_directory(base, candidate))
            resp.headers['Cache-Control'] = 'no-cache'
            return resp
    return "Not Found", 404

@app.route('/static/images/<name>')
def serve_image(name):
    base = os.path.join(app.static_folder, 'images')
    for ext in ['.JPG', '.jpg', '.PNG', '.png']:
        if name.lower().endswith(('.png', '.jpg')):
            stem = name.rsplit('.', 1)[0]
            path = os.path.join(base, stem + ext)
        else:
            path = os.path.join(base, name + ext)
        if os.path.exists(path):
            resp = make_response(send_from_directory(base, os.path.basename(path)))
            resp.headers['Cache-Control'] = 'public, max-age=31536000'
            return resp
    return "Not Found", 404

# ========== 登录 ==========
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        user = User.query.filter_by(username=username).first()
        if user and user.check_password(password):
            login_user(user)
            # ★ 登录后立即触发结算，邮件立即可见
            ensure_world_boss_safe()
            ensure_boka_month_settled_safe()
            return redirect(url_for('game'))
        return render_template('login.html', error='账号或密码错误')
    return render_template('login.html')

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))

# ========== 主页 ==========
@app.route('/')
@login_required
def game():
    # ★ 保险起见，主页也触发（防止 session 复用没走 login）
    ensure_world_boss_safe()
    ensure_boka_month_settled_safe()
    return render_template('game.html',
                           username=current_user.username,
                           nickname=current_user.nickname or current_user.username,
                           gold=current_user.gold,
                           silver=current_user.silver,
                           copper=current_user.copper,
                           score=current_user.score)

# ========== 抽卡 ==========
@app.route('/draw')
@login_required
def draw_page():
    return render_template('draw.html')

@app.route('/draw_card', methods=['POST'])
@login_required
def draw_card_route():
    data = request.get_json(silent=True) or {}
    count = int(data.get('count', 1))
    if count not in (1, 12, 24):
        return jsonify({"error": "无效的购买数量"}), 400
    
    cost = count * 2
    if current_user.gold < cost:
        return jsonify({"error": "金币不足"}), 400
    
    current_user.gold -= cost
    coll = ensure_collection_migrated(current_user)
    
    drawn_cards = []
    for _ in range(count):
        card = random.choice(CARDS)
        cid = str(card["id"])
        is_first = False
        if cid not in coll or coll[cid].get("count", 0) <= 0:
            is_first = True
            if cid not in coll:
                coll[cid] = {"count": 0, "level": 1}
        coll[cid]["count"] += 1
        c2 = dict(card)
        c2["is_first"] = is_first
        drawn_cards.append(c2)
    
    current_user.set_collection(coll)
    db.session.commit()
    
    return jsonify({
        "cards": drawn_cards,
        "gold": current_user.gold
    })

# ========== 收藏 ==========
def _get_collection_sets(user):
    """返回 (class_ids, active_card_ids, deployed_card_ids)"""
    class_ids = {r.card_id for r in ClassCollection.query.all()}
    active_card_ids = set()
    for ab in BossBattle.query.filter_by(user_id=user.id, finished=False).all():
        for item in json_loads_safe(ab.card_ids):
            try:
                if isinstance(item, dict):
                    active_card_ids.add(int(item["id"]))
                else:
                    active_card_ids.add(int(item))
            except (ValueError, TypeError):
                pass
    deployed_card_ids = set()
    for d in (user.get_building_cards(), user.get_deputies(), user.get_secondary_deputies()):
        for v in d.values():
            if v:
                try:
                    deployed_card_ids.add(int(v))
                except (ValueError, TypeError):
                    pass
    return class_ids, active_card_ids, deployed_card_ids


def _build_owned_card(card, entry, class_ids, active_card_ids, deployed_card_ids):
    count = entry["count"]
    level = entry["level"]
    quality, star = level_to_quality_star(level)
    c2 = dict(card)
    bonus = level - 1
    for attr in ("lead", "might", "intel", "politics", "charm"):
        c2[attr] = c2[attr] + bonus
    return {
        **c2, "count": count, "level": level,
        "quality": quality, "star": star,
        "quality_color": QUALITY_COLORS[quality],
        "upgrade_cost": level,
        "can_upgrade": count > level and level < 25,
        "class_owned": card["id"] in class_ids,
        "is_active": card["id"] in active_card_ids,
        "is_deployed": card["id"] in deployed_card_ids,
    }

@app.route('/collection')
@login_required
def collection():
    coll = ensure_collection_migrated(current_user)
    class_ids = {r.card_id for r in ClassCollection.query.all()}

    # 出战中卡 ID 集合（兼容新旧快照格式）
    active_card_ids = set()
    for ab in BossBattle.query.filter_by(user_id=current_user.id, finished=False).all():
        for item in json_loads_safe(ab.card_ids):
            if isinstance(item, dict):
                try:
                    active_card_ids.add(int(item["id"]))
                except (ValueError, TypeError):
                    pass
            else:
                try:
                    active_card_ids.add(int(item))
                except (ValueError, TypeError):
                    pass

    # 家园派驻卡 ID 集合（主将 + 副将 + 第二副将）
    deployed_card_ids = set()
    for d in (
        current_user.get_building_cards(),
        current_user.get_deputies(),
        current_user.get_secondary_deputies(),
    ):
        for v in d.values():
            if v:
                try:
                    deployed_card_ids.add(int(v))
                except (ValueError, TypeError):
                    pass

    cards_with_count = []
    for card in CARDS:
        cid = str(card["id"])
        entry = coll.get(cid)
        if not entry:
            continue
        count = entry["count"]
        if count <= 0:
            continue
        level = entry["level"]
        quality, star = level_to_quality_star(level)
        c2 = dict(card)
        bonus = level - 1
        for attr in ("lead", "might", "intel", "politics", "charm"):
            c2[attr] = c2[attr] + bonus
        cards_with_count.append({
            **c2, "count": count, "level": level,
            "quality": quality, "star": star,
            "quality_color": QUALITY_COLORS[quality],
            "upgrade_cost": level,
            "can_upgrade": count > level and level < 25,
            "class_owned": card["id"] in class_ids,
            "is_active": card["id"] in active_card_ids,
            "is_deployed": card["id"] in deployed_card_ids,
        })
    owned_count = len(cards_with_count)
    class_count = len(class_ids)
    max_attr_val = get_owned_max_attr(current_user)
    return render_template('collection.html',
                           cards=cards_with_count,
                           all_cards=CARDS,
                           owned_count=owned_count,
                           class_count=class_count,
                           max_attr_val=max_attr_val)

@app.route('/class_collection')
@login_required
def class_collection():
    records = ClassCollection.query.all()
    class_cards = {r.card_id: r for r in records}
    cards = []
    owned_count = 0
    for card in CARDS:
        cid = card["id"]
        if cid in class_cards:
            owned_count += 1
            r = class_cards[cid]
            cards.append({**card, "owned": True,
                          "donor": r.donor_username,
                          "donated_at": r.donated_at.strftime("%Y-%m-%d") if r.donated_at else ""})
        else:
            cards.append({**card, "owned": False})
    coll = ensure_collection_migrated(current_user)
    personal_count = sum(1 for c in CARDS if coll.get(str(c["id"]), {}).get("count", 0) > 0)
    return render_template('class_collection.html',
                           cards=cards,
                           owned_count=owned_count,
                           personal_count=personal_count)

@app.route('/upgrade', methods=['POST'])
@login_required
def upgrade():
    card_id = str(request.json.get('card_id'))
    coll = ensure_collection_migrated(current_user)
    if card_id not in coll:
        return jsonify({"error": "没有这张卡"}), 400
    entry = coll[card_id]
    count = entry["count"]
    level = entry["level"]
    if level >= 25:
        return jsonify({"error": "已满级"}), 400
    cost = level
    if count <= cost:
        return jsonify({"error": "至少保留 1 张，同名卡不足"}), 400
    entry["count"] -= cost
    entry["level"] += 1
    current_user.set_collection(coll)
    db.session.commit()

    card = CARD_BY_ID.get(int(card_id))
    new_owned = None
    if card:
        class_ids, active_ids, deployed_ids = _get_collection_sets(current_user)
        new_owned = _build_owned_card(card, entry, class_ids, active_ids, deployed_ids)

    return jsonify({
        "success": True,
        "new_count": entry["count"],
        "new_level": entry["level"],
        "card": new_owned,
    })

@app.route('/donate', methods=['POST'])
@login_required
def donate():
    card_id = str(request.json.get('card_id'))
    coll = ensure_collection_migrated(current_user)
    if card_id not in coll or coll[card_id]["count"] < 1:
        return jsonify({"error": "没有这张卡"}), 400

    try:
        card_id_int = int(card_id)
    except (ValueError, TypeError):
        return jsonify({"error": "无效卡 ID"}), 400

    for ab in BossBattle.query.filter_by(user_id=current_user.id, finished=False).all():
        for item in json_loads_safe(ab.card_ids):
            if isinstance(item, dict):
                try:
                    item_id = int(item["id"])
                except (ValueError, TypeError):
                    continue
            else:
                try:
                    item_id = int(item)
                except (ValueError, TypeError):
                    continue
            if item_id == card_id_int:
                return jsonify({"error": "该卡正在出战中，无法捐献"}), 400

    entry = coll[card_id]
    if entry.get("level", 1) > 1 and entry["count"] <= 1:
        return jsonify({"error": "已升星且仅剩 1 张的卡无法捐献"}), 400
    existing = ClassCollection.query.filter_by(card_id=card_id_int).first()
    if existing:
        return jsonify({"error": "班级已收藏此卡"}), 400

    is_last_copy = (entry["count"] == 1)

    coll[card_id]["count"] -= 1
    if coll[card_id]["count"] <= 0:
        del coll[card_id]
    current_user.set_collection(coll)

    if is_last_copy:
        for getter, setter in (
            (current_user.get_building_cards, current_user.set_building_cards),
            (current_user.get_deputies, current_user.set_deputies),
            (current_user.get_secondary_deputies, current_user.set_secondary_deputies),
        ):
            d = getter()
            changed = False
            for bid, cid in list(d.items()):
                if str(cid) == card_id:
                    del d[bid]
                    changed = True
            if changed:
                setter(d)

    record = ClassCollection(
        card_id=card_id_int,
        donor_username=current_user.nickname or current_user.username,
        donated_at=datetime.now()
    )
    db.session.add(record)
    current_user.gold += 1
    db.session.commit()
    invalidate_class_count_cache()

    # 返回新卡片数据（卡消失则 null）
    card = CARD_BY_ID.get(card_id_int)
    new_owned = None
    if card and card_id in coll and coll[card_id].get("count", 0) > 0:
        class_ids, active_ids, deployed_ids = _get_collection_sets(current_user)
        new_owned = _build_owned_card(card, coll[card_id], class_ids, active_ids, deployed_ids)

    return jsonify({
        "success": True,
        "gold": current_user.gold,
        "card": new_owned,
    })

# ========== 家园 ==========
@app.route('/buildings')
@login_required
def buildings():
    buildings_data = current_user.get_buildings()
    building_cards = current_user.get_building_cards()
    secondary_deputies = current_user.get_secondary_deputies()
    coll = ensure_collection_migrated(current_user)
    owned = [c for c in CARDS if str(c["id"]) in coll]
    
    blc = current_user.get_building_last_collect()
    now = datetime.now()
    blc_changed = False
    
    def enrich_card(c):
        if not c: return None
        c2 = dict(c)
        cid = str(c2["id"])
        lv = coll.get(cid, {}).get("level", 1)
        quality, star = level_to_quality_star(lv)
        c2["quality_color"] = QUALITY_COLORS[quality]
        c2["star"] = star
        bonus = lv - 1
        for attr in ("lead", "might", "intel", "politics", "charm"):
            c2[attr] = c2[attr] + bonus
        return c2

    result = []
    total = 0
    for bid, attr in ATTR_MAP.items():
        level = buildings_data.get(str(bid), 0)
        
        card_id = building_cards.get(str(bid))
        card = enrich_card(CARD_BY_ID.get(card_id)) if card_id else None
        
        sec_dep_id = secondary_deputies.get(str(bid))
        sec_dep_card = enrich_card(CARD_BY_ID.get(sec_dep_id)) if sec_dep_id else None
        
        main_out_val = 0
        sec_out_val = 0
        output = 0

        if card:
            main_out_val = building_output(card, attr, level)
            output += main_out_val
        if sec_dep_card:
            sec_out_val = building_output(sec_dep_card, attr, level) * 0.5
            output += sec_out_val
            
        total += output
        
        total_display = int(round(output))
        main_display = int(round(main_out_val)) if card else 0
        if sec_dep_card:
            sec_display = total_display - main_display
        else:
            sec_display = 0
            if card:
                main_display = total_display

        max_hours = 8 + (level // 10)
        max_sec = max_hours * 3600
        last_str = blc.get(str(bid))
        
        if not card and not sec_dep_card:
            delta_sec = 0
            blc[str(bid)] = now.isoformat()
            blc_changed = True
        else:
            if not last_str:
                blc[str(bid)] = now.isoformat()
                blc_changed = True
                last_str = now.isoformat()
            last = datetime.fromisoformat(last_str)
            delta_sec = min((now - last).total_seconds(), max_sec)
        
        result.append({
            "bid": bid, "name": ATTR_NAMES[bid], "attr": ATTR_CN[attr],
            "level": level, 
            "card": card, 
            "deputy": None,
            "sec_deputy": sec_dep_card,
            "main_output": main_display,
            "sec_output": sec_display,
            "output": output, 
            "max_hours": max_hours,
            "accumulated": round(delta_sec / 3600, 2),
            "progress": (delta_sec / max_sec) * 100 if card else 0
        })
        
    if blc_changed:
        current_user.set_building_last_collect(blc)
        db.session.commit()

    return render_template('buildings.html',
                           buildings=result, cards=owned,
                           materials=current_user.materials,
                           total_output=total)

@app.route('/buildings/picker/<bid>')
@login_required
def buildings_picker(bid):
    coll = ensure_collection_migrated(current_user)
    owned = []
    for c in CARDS:
        entry = coll.get(str(c["id"]))
        if entry and entry.get("count", 0) > 0:
            c2 = dict(c)
            lv = entry.get("level", 1)
            quality, star = level_to_quality_star(lv)
            c2["quality_color"] = QUALITY_COLORS[quality]
            c2["star"] = star
            bonus = lv - 1
            for attr in ("lead", "might", "intel", "politics", "charm"):
                c2[attr] = c2[attr] + bonus
            owned.append(c2)

    building_cards = current_user.get_building_cards()
    deputies = current_user.get_deputies()
    secondary_deputies = current_user.get_secondary_deputies()

    ATTR_BG_COLORS = {1: "#c8e0c8", 2: "#e8c8b8", 3: "#d8c8e8", 4: "#f0dcb0", 5: "#e8b8c8"}
    deployed = {}
    for b, cid in building_cards.items():
        if cid and ATTR_NAMES.get(int(b)):
            deployed[str(cid)] = {"name": ATTR_NAMES[int(b)], "role": "主将", "color": ATTR_BG_COLORS.get(int(b), "#8a6d1f")}
    for b, cid in deputies.items():
        if cid and ATTR_NAMES.get(int(b)):
            deployed[str(cid)] = {"name": ATTR_NAMES[int(b)], "role": "副将", "color": ATTR_BG_COLORS.get(int(b), "#8a6d1f")}
    for b, cid in secondary_deputies.items():
        if cid and ATTR_NAMES.get(int(b)):
            deployed[str(cid)] = {"name": ATTR_NAMES[int(b)], "role": "副将", "color": ATTR_BG_COLORS.get(int(b), "#8a6d1f")}

    max_attr_val = get_owned_max_attr(current_user)
    return render_template('buildings_picker.html',
                           cards=owned,
                           deployed=deployed,
                           bid=int(bid),
                           max_attr_val=max_attr_val)

@app.route('/buildings/set_role', methods=['POST'])
@login_required
def buildings_set_role():
    bid = str(request.json.get('bid'))
    card_id = request.json.get('card_id')
    role_type = request.json.get('role_type', 'main')

    # ★ 点确定 → 先执行一键领取（按旧派驻阵容结算）
    gold, silver, copper = _do_collect_all(current_user)

    building_cards = current_user.get_building_cards()
    deputies = current_user.get_deputies()
    sec_deputies = current_user.get_secondary_deputies()

    for b, cid in list(building_cards.items()):
        if cid == card_id: del building_cards[b]
    for b, cid in list(deputies.items()):
        if cid == card_id: del deputies[b]
    for b, cid in list(sec_deputies.items()):
        if cid == card_id: del sec_deputies[b]

    if role_type == 'main':
        building_cards[bid] = card_id
    elif role_type == 'deputy':
        deputies[bid] = card_id
    elif role_type == 'secondary':
        sec_deputies[bid] = card_id

    current_user.set_building_cards(building_cards)
    current_user.set_deputies(deputies)
    current_user.set_secondary_deputies(sec_deputies)
    db.session.commit()

    return jsonify({
        "success": True,
        "collect": {"gold": gold, "silver": silver, "copper": copper}
    })

def _do_collect_all(user):
    """核心领取逻辑：结算全部 5 个建筑。返回 (gold, silver, copper)。"""
    buildings_data = user.get_buildings()
    building_cards = user.get_building_cards()
    secondary_deputies = user.get_secondary_deputies()
    coll = ensure_collection_migrated(user)
    blc = user.get_building_last_collect()
    now = datetime.now()

    def add_level_attrs(card, cid):
        if not card: return None
        c2 = dict(card)
        lv = coll.get(str(cid), {}).get("level", 1)
        bonus = lv - 1
        for attr in ("lead", "might", "intel", "politics", "charm"):
            c2[attr] = c2[attr] + bonus
        return c2

    total_copper_int = 0

    for bid, attr in ATTR_MAP.items():
        level = buildings_data.get(str(bid), 0)
        card_id = building_cards.get(str(bid))
        card = add_level_attrs(CARD_BY_ID.get(card_id), card_id) if card_id else None
        if not card and not sec_dep_card:
            blc[str(bid)] = now.isoformat()
            continue

        sec_dep_id = secondary_deputies.get(str(bid))
        sec_dep_card = add_level_attrs(CARD_BY_ID.get(sec_dep_id), sec_dep_id) if sec_dep_id else None

        output = building_output(card, attr, level)
        if sec_dep_card:
            output += building_output(sec_dep_card, attr, level) * 0.5

        max_sec = (8 + (level // 10)) * 3600
        last_str = blc.get(str(bid))
        last = datetime.fromisoformat(last_str) if last_str else now
        delta_sec = min((now - last).total_seconds(), max_sec)

        if delta_sec < 36:
            blc[str(bid)] = now.isoformat()
            continue

        copper_float = (delta_sec / 36.0) * (output / 100.0)
        copper_int = int(copper_float)

        if copper_int > 0:
            total_copper_int += copper_int
            used_sec = copper_int * 36.0 / (output / 100.0)
            remain_sec = delta_sec - used_sec
            new_last = now - timedelta(seconds=max(0, remain_sec))
            blc[str(bid)] = new_last.isoformat()
        else:
            blc[str(bid)] = now.isoformat()

    user.set_building_last_collect(blc)

    if total_copper_int == 0:
        db.session.commit()
        return (0, 0, 0)

    gold = total_copper_int // 10000
    silver = (total_copper_int % 10000) // 100
    copper = total_copper_int % 100

    user.gold += gold
    user.silver += silver
    user.copper += copper
    user.silver += user.copper // 100
    user.copper = user.copper % 100
    user.gold += user.silver // 100
    user.silver = user.silver % 100

    db.session.commit()
    return (gold, silver, copper)

@app.route('/collect_all', methods=['POST'])
@login_required
def collect_all():
    gold, silver, copper = _do_collect_all(current_user)

    buildings_data = current_user.get_buildings()
    building_cards = current_user.get_building_cards()
    blc = current_user.get_building_last_collect()
    now = datetime.now()
    buildings_result = []
    for bid, attr in ATTR_MAP.items():
        level = buildings_data.get(str(bid), 0)
        card_id = building_cards.get(str(bid))
        max_sec = (8 + (level // 10)) * 3600
        last_str = blc.get(str(bid))
        if last_str:
            last = datetime.fromisoformat(last_str)
            delta_sec = min((now - last).total_seconds(), max_sec)
        else:
            delta_sec = 0
        buildings_result.append({
            "bid": bid,
            "accumulated": round(delta_sec / 3600, 2),
            "progress": (delta_sec / max_sec) * 100 if card_id else 0,
        })

    return jsonify({
        "gold": gold, "silver": silver, "copper": copper,
        "total_gold": current_user.gold,
        "total_silver": current_user.silver,
        "total_copper": current_user.copper,
        "buildings": buildings_result,
    })

@app.route('/upgrade_building', methods=['POST'])
@login_required
def upgrade_building():
    bid = str(request.json.get('bid'))
    levels = int(request.json.get('levels', 1))
    if levels not in (1, 10):
        return jsonify({"error": "无效的升级级数"}), 400
    buildings_data = current_user.get_buildings()
    level = buildings_data.get(bid, 0)
    if level >= 100:
        return jsonify({"error": "已满级"}), 400
    target_level = level + levels
    if target_level > 100:
        return jsonify({"error": "超出上限"}), 400

    total_cost = sum((level + i) * 10 for i in range(1, levels + 1))
    if current_user.materials < total_cost:
        return jsonify({"error": "建材不足"}), 400

    current_user.materials -= total_cost
    buildings_data[bid] = target_level
    current_user.set_buildings(buildings_data)
    db.session.commit()

    new_level = target_level
    building_cards = current_user.get_building_cards()
    sec_deputies = current_user.get_secondary_deputies()
    coll = ensure_collection_migrated(current_user)

    def calc_outputs_by_bid(b_id):
        """返回 (main_display, sec_display, total_float)"""
        attr = ATTR_MAP.get(int(b_id))
        if not attr:
            return (0, 0, 0.0)
        lvl = buildings_data.get(str(b_id), 0)
        main_val = 0.0
        sec_val = 0.0
        has_main = False
        has_sec = False
        cid = building_cards.get(str(b_id))
        if cid:
            base = CARD_BY_ID.get(cid)
            if base:
                c2 = dict(base)
                entry = coll.get(str(cid))
                lv = entry.get("level", 1) if entry else 1
                bonus = lv - 1
                for a in ("lead", "might", "intel", "politics", "charm"):
                    c2[a] = c2[a] + bonus
                main_val = building_output(c2, attr, lvl)
                has_main = True
        sec_id = sec_deputies.get(str(b_id))
        if sec_id:
            base = CARD_BY_ID.get(sec_id)
            if base:
                c2 = dict(base)
                entry = coll.get(str(sec_id))
                lv = entry.get("level", 1) if entry else 1
                bonus = lv - 1
                for a in ("lead", "might", "intel", "politics", "charm"):
                    c2[a] = c2[a] + bonus
                sec_val = building_output(c2, attr, lvl) * 0.5
                has_sec = True
        output = main_val + sec_val
        total_display = int(round(output))
        main_display = int(round(main_val)) if has_main else 0
        if has_sec:
            sec_display = total_display - main_display
        else:
            sec_display = 0
            if has_main:
                main_display = total_display
        return (main_display, sec_display, output)

    new_main_output, new_sec_output, new_output_float = calc_outputs_by_bid(bid)
    new_output = int(round(new_output_float))
    new_total_float = sum(calc_outputs_by_bid(k)[2] for k in ATTR_MAP.keys())
    new_total_output = int(round(new_total_float))

    return jsonify({
        "success": True,
        "new_level": new_level,
        "new_materials": current_user.materials,
        "new_output": new_output,
        "new_main_output": new_main_output,
        "new_sec_output": new_sec_output,
        "new_total_output": new_total_output,
    })

# ========== 挑战 ==========
CHALLENGE_MAX_LEVEL = 800
AI_EXCLUDE_NAMES = {"白胜", "孙二娘", "扈三娘", "宋江"}

def level_to_ai_power_range(level):
    level = max(1, min(CHALLENGE_MAX_LEVEL, level))
    return (184 + level, 233 + level)

def pick_ai_hero(level):
    """按梁山座次规则选 AI 头像。
    第 k 位出现在 [1 + (108-k)*7, 51 + (108-k)*7]，等概率随机。"""
    candidates = []
    for card in CARDS:
        k = card["id"]
        start = 1 + (108 - k) * 7
        end = start + 50
        if start <= level <= end:
            candidates.append(card["name"])
    if not candidates:
        return "段景住"
    return random.choice(candidates)
    
def gen_ai_deck(target_min, target_max, level, max_tries=2000):
    pool = [c for c in CARDS if c["name"] not in AI_EXCLUDE_NAMES]
    best = None
    best_diff = None

    # ★ 计算当前关卡的加成值
    step = max(0, (800 - max(1, min(800, level))) // 100)
    bs_bonus = 90 - step * 10  # 白胜
    sn_bonus = 78 - step * 10  # 孙二娘

    for _ in range(max_tries):
        picked = random.sample(pool, 6)
        cards = []
        for c in picked:
            lv = random.randint(1, 25)
            bonus = lv - 1
            cards.append({
                "id": c["id"], "name": c["name"], "nick": c.get("nick", ""),
                "level": lv,
                "atk": c["atk"] + bonus,
                "def": c["def"] + bonus,
            })
        
        # ★ 计算总战力（包含特殊卡的额外加成）
        total = 0
        for c in cards:
            base_power = c["atk"] + c["def"]
            if c["name"] == "扈三娘":
                total += base_power + 40
            elif c["name"] == "白胜":
                total += base_power + bs_bonus
            elif c["name"] == "孙二娘":
                total += base_power + sn_bonus
            else:
                total += base_power

        if target_min <= total <= target_max:
            cards.sort(key=lambda x: x["atk"], reverse=True)
            for c in cards[:3]:
                c["role"] = "atk"
            for c in cards[3:]:
                c["role"] = "def"
            return cards
        
        diff = (target_min - total) if total < target_min else (total - target_max)
        if best_diff is None or diff < best_diff:
            best_diff = diff
            best = cards

    if best:
        best.sort(key=lambda x: x["atk"], reverse=True)
        for c in best[:3]:
            c["role"] = "atk"
        for c in best[3:]:
            c["role"] = "def"
    return best
    
def ensure_challenge_today_reset(user):
    now = datetime.now()
    today_6 = now.replace(hour=6, minute=0, second=0, microsecond=0)
    if now < today_6:
        today_6 = today_6 - timedelta(days=1)
    today_date = today_6.date()
    if user.challenge_today_reset != today_date:
        user.challenge_today_wins = 0
        user.challenge_today_reset = today_date
        db.session.commit()


@app.route('/challenge')
@login_required
def challenge():
    ensure_challenge_today_reset(current_user)

    now = datetime.now()
    today_6 = now.replace(hour=6, minute=0, second=0, microsecond=0)
    if now < today_6:
        today_6 = today_6 - timedelta(days=1)
    today_date = today_6.date()
    if current_user.challenge_today_reset != today_date:
        current_user.challenge_today_wins = 0
        current_user.challenge_today_reset = today_date
        db.session.commit()
    
    level = int(request.args.get('level', current_user.challenge_level))
    level = max(1, min(CHALLENGE_MAX_LEVEL, level))
    if level > current_user.challenge_level:
        level = current_user.challenge_level

    deck_ids = json_loads_safe(current_user.challenge_deck)
    coll = ensure_collection_migrated(current_user)
    deck = []
    for cid in deck_ids:
        entry = coll.get(str(cid))
        if entry and entry.get("count", 0) > 0:
            card = CARD_BY_ID.get(cid)
            if card:
                c2 = dict(card)
                lv = entry.get("level", 1)
                bonus = lv - 1
                c2["level"] = lv
                c2["atk"] = card["atk"] + bonus
                c2["def"] = card["def"] + bonus
                deck.append(c2)

    owned_ids = set(int(cid) for cid, e in coll.items() if e.get("count", 0) > 0)
    owned = []
    for c in CARDS:
        if c["id"] in owned_ids:
            c2 = dict(c)
            c2["level"] = coll[str(c["id"])].get("level", 1)
            owned.append(c2)

    level_wins = ChallengeRecord.query.filter_by(
        user_id=current_user.id, level=level, won=True
    ).count()
    level_losses = ChallengeRecord.query.filter_by(
        user_id=current_user.id, level=level, won=False
    ).count()

    return render_template('challenge.html',
                           level=level,
                           deck=deck,
                           cards=owned,
                           level_wins=level_wins,
                           level_losses=level_losses,
                           today_wins=current_user.challenge_today_wins or 0,
                           max_level=current_user.challenge_level)

@app.route('/challenge/picker')
@login_required
def challenge_picker():
    level = int(request.args.get('level', current_user.challenge_level))
    if level > current_user.challenge_level:
        level = current_user.challenge_level
    coll = ensure_collection_migrated(current_user)
    owned_ids = set(int(cid) for cid, e in coll.items() if e.get("count", 0) > 0)
    owned = []
    for c in CARDS:
        if c["id"] in owned_ids:
            c2 = dict(c)
            c2["level"] = coll[str(c["id"])].get("level", 1)
            owned.append(c2)
    selected_ids = json_loads_safe(current_user.challenge_deck)
    return render_template('challenge_picker.html',
                           level=level,
                           cards=owned,
                           selected_ids=selected_ids)


@app.route('/challenge/deck/save', methods=['POST'])
@login_required
def challenge_deck_save():
    card_ids = request.json.get('card_ids', [])
    if not isinstance(card_ids, list) or len(card_ids) > 6:
        return jsonify({"error": "卡组最多 6 张"}), 400
    coll = ensure_collection_migrated(current_user)
    for cid in card_ids:
        entry = coll.get(str(cid))
        if not entry or entry.get("count", 0) <= 0:
            return jsonify({"error": f"你未拥有卡 {cid}"}), 400
    current_user.challenge_deck = json_dumps_safe(card_ids)
    db.session.commit()
    return jsonify({"success": True})


@app.route('/challenge/start', methods=['POST'])
@login_required
def challenge_start():
    level = int(request.json.get('level', current_user.challenge_level))
    level = max(1, min(CHALLENGE_MAX_LEVEL, level))
    if level > current_user.challenge_level:
        return jsonify({"error": "关卡未解锁"}), 400
    existing_raw = current_user.challenge_active_game
    if existing_raw:
        existing = json_loads_safe(existing_raw)
        if isinstance(existing, dict) and existing and not existing.get("finished"):
            return jsonify({
                "error": "has_unfinished",
                "level": existing.get("level", 1),
            }), 409

    deck_ids = json_loads_safe(current_user.challenge_deck)
    if len(deck_ids) < 1 or len(deck_ids) > 6:
        return jsonify({"error": "请先编辑卡组（1~6 张）"}), 400

    coll = ensure_collection_migrated(current_user)
    my_deck = []
    for cid in deck_ids:
        entry = coll.get(str(cid))
        if not entry or entry.get("count", 0) <= 0:
            return jsonify({"error": "卡组里有你未拥有的卡"}), 400
        card = CARD_BY_ID.get(cid)
        if not card:
            return jsonify({"error": "卡不存在"}), 400
        c2 = dict(card)
        c2["level"] = entry.get("level", 1)
        my_deck.append(c2)

    mn, mx = level_to_ai_power_range(level)
    ai_deck = gen_ai_deck(mn, mx, level)
    if not ai_deck:
        return jsonify({"error": "AI 卡组生成失败，请重试"}), 500

    game = {
        "level": level,
        "phase": "selecting",
        "round_no": 1,
        "my_hand": [c["id"] for c in my_deck],
        "ai_hand": [c["id"] for c in ai_deck],
        "my_ready": [],
        "ai_ready": [],
        "my_level_map": {str(c["id"]): c["level"] for c in my_deck},
        "ai_level_map": {str(c["id"]): c["level"] for c in ai_deck},
        "my_played": [],
        "ai_played": [],
        "winner_card_id": None,
        "winner_side": None,
        "revealed_at": None,
        "history": [],
        "finished": False,
        "won": False,
        "materials": 0,
        "card_pool": [],
        "beauty_left": 3,
        "ai_hero": pick_ai_hero(level),
    }
    current_user.challenge_active_game = json_dumps_safe(game)
    db.session.commit()

    return jsonify({"success": True})


@app.route('/challenge/battle')
@login_required
def challenge_battle():
    level = int(request.args.get('level', current_user.challenge_level))
    game = json_loads_safe(current_user.challenge_active_game) if current_user.challenge_active_game else None
    if not isinstance(game, dict) or not game:
        return redirect(url_for('challenge', level=level))

    ai_hero = game.get("ai_hero")
    if not ai_hero:
        ai_hero = pick_ai_hero(level)
        game["ai_hero"] = ai_hero
        current_user.challenge_active_game = json_dumps_safe(game)
        db.session.commit()
    
    my_hand = []
    for cid in game.get("my_hand", []):
        base = CARD_BY_ID.get(cid)
        if not base:
            continue
        c2 = dict(base)
        lv = int(game.get("my_level_map", {}).get(str(cid), 1))
        c2["level"] = lv
        bonus = lv - 1
        c2["atk"] = base["atk"] + bonus
        c2["def"] = base["def"] + bonus
        my_hand.append(c2)

    return render_template('challenge_battle.html',
                           username=current_user.username,
                           nickname=current_user.nickname or current_user.username,
                           level=level,
                           ai_hero=ai_hero,
                           my_hand=my_hand)

@app.route('/challenge/validate_combo', methods=['POST'])
@login_required
def challenge_validate_combo():
    card_ids = request.json.get('card_ids', [])
    if not isinstance(card_ids, list):
        return jsonify({"valid": False, "reason": "参数错误"})
    if len(card_ids) == 0:
        return jsonify({"valid": False, "reason": "至少出 1 张"})

    if not current_user.challenge_active_game:
        return jsonify({"valid": False, "reason": "无对局"})
        
    game = json_loads_safe(current_user.challenge_active_game)
    CHALLENGE_GAME_CACHE[current_user.id] = game

    my_lv_map = game.get("my_level_map", {})
    beauty_left = game.get("beauty_left", 3)

    cards = []
    for cid in card_ids:
        base = CARD_BY_ID.get(cid)
        if not base:
            return jsonify({"valid": False, "reason": "卡不存在"})
        c2 = dict(base)
        c2["level"] = int(my_lv_map.get(str(cid), 1))
        cards.append(c2)

    names = [c["name"] for c in cards]

    if len(cards) == 1:
        c = cards[0]
        a, d = card_with_level(c, c["level"])
        if c["name"] == "扈三娘":
            return jsonify({"valid": True, "type": "single_beauty", "name": f"美女 {beauty_left}次", "atk": a, "def": d})
        if c["name"] in ("白胜", "孙二娘"):
            return jsonify({"valid": True, "type": "single_bomb", "name": "炸弹", "atk": a, "def": d})
        if c["name"] in ("林冲", "柴进", "燕青", "花荣", "徐宁"):
            return jsonify({"valid": True, "type": "single_handsome", "name": "帅哥", "atk": a, "def": d})
        return jsonify({"valid": True, "type": "single", "name": "", "atk": a, "def": d})

    if set(names) == {"白胜", "孙二娘"}:
        return jsonify({"valid": True, "type": "double_bomb", "name": "双炸", "atk": None, "def": None})

    atk, dfn, combo_name = calc_combo_stats(cards)
    if atk is None and combo_name != "双炸":
        return jsonify({"valid": False, "reason": "无效的组合"})

    if combo_name == "智多星":
        other = next((c for c in cards if c["name"] != "吴用"), None)
        if other:
            if other["name"] in ("林冲", "柴进", "燕青", "花荣", "徐宁"):
                return jsonify({"valid": True, "type": "wu_yong_handsome", "name": "智多星 帅哥",
                                "atk": atk, "def": dfn, "extra": "帅哥"})
            return jsonify({"valid": True, "type": "wu_yong", "name": "智多星",
                            "atk": atk, "def": dfn})
        return jsonify({"valid": False, "reason": "无效的组合"})

    return jsonify({"valid": True, "type": "combo", "name": combo_name, "atk": atk, "def": dfn})

@app.route('/challenge/play', methods=['POST'])
@login_required
def challenge_play():
    import time
    t0 = time.time()
    level = int(request.json.get('level', current_user.challenge_level))
    card_ids = request.json.get('card_ids', [])

    if not current_user.challenge_active_game:
        return jsonify({"error": "没有进行中的对局"}), 400
    game = json_loads_safe(current_user.challenge_active_game)
    if not isinstance(game, dict):
        return jsonify({"error": "对局数据异常"}), 500
    if game.get("phase") != "selecting":
        return jsonify({"error": "当前不可出牌"}), 400

    my_hand = game.get("my_hand", [])
    for cid in card_ids:
        if cid not in my_hand:
            return jsonify({"error": f"卡 {cid} 不在手牌"}), 400

    if len(card_ids) > 1:
        my_lv_map = game.get("my_level_map", {})
        cards_tmp = []
        for cid in card_ids:
            base = CARD_BY_ID.get(cid)
            if not base:
                return jsonify({"error": "卡不存在"}), 400
            c2 = dict(base)
            c2["level"] = int(my_lv_map.get(str(cid), 1))
            cards_tmp.append(c2)
        atk, dfn, combo_name = calc_combo_stats(cards_tmp)
        if atk is None:
            return jsonify({"error": "无效的组合"}), 400

    game["my_ready"] = list(card_ids)
    game["my_hand"] = [c for c in my_hand if c not in card_ids]

    ai_choice = _ai_pick_card(game, level)
    game["ai_ready"] = ai_choice
    if ai_choice:
        game["ai_hand"] = [c for c in game.get("ai_hand", []) if c not in ai_choice]

    _resolve_challenge_round(game)
    game["_resolved"] = True

    t_end = time.time()
    print(f"[challenge_play] total={t_end-t0:.3f}s", flush=True)
    current_user.challenge_active_game = json_dumps_safe(game)
    db.session.commit()
    return jsonify({"success": True})

@app.route('/challenge/songjiang_draw', methods=['POST'])
@login_required
def challenge_songjiang_draw():
    if not current_user.challenge_active_game:
        return jsonify({"error": "无对局"}), 400
    game = json_loads_safe(current_user.challenge_active_game)
    if not isinstance(game, dict) or not game:
        return jsonify({"error": "对局数据异常"}), 500
    if game.get("phase") != "selecting":
        return jsonify({"error": "当前不可操作"}), 400

    pool = game.get("card_pool", [])
    if len(pool) == 0:
        return jsonify({"error": "卡袋为空"}), 400

    my_hand = game.get("my_hand", [])
    my_lv_map = game.get("my_level_map", {})
    songjiang_id = None
    for cid in my_hand:
        base = CARD_BY_ID.get(cid)
        if base and base["name"] == "宋江":
            songjiang_id = cid
            break
    if songjiang_id is None:
        return jsonify({"error": "手牌中没有宋江"}), 400

    idx = random.randrange(len(pool))
    picked = pool.pop(idx)
    if isinstance(picked, dict):
        picked_id = picked["id"]
        picked_level = picked.get("level", 1)
    else:
        picked_id = picked
        picked_level = 1

    my_hand.append(picked_id)
    my_lv_map[str(picked_id)] = picked_level

    songjiang_level = my_lv_map.get(str(songjiang_id), 1)
    pool.append({"id": songjiang_id, "level": songjiang_level})
    my_hand = [c for c in my_hand if c != songjiang_id]

    game["my_hand"] = my_hand
    game["my_level_map"] = my_lv_map
    game["card_pool"] = pool

    # 记录抽卡历史
    hist = game.get("history", [])
    hist.append({
        "round": game.get("round_no", 1),
        "dim": "draw",
        "username": current_user.username,
    })
    game["history"] = hist

    current_user.challenge_active_game = json_dumps_safe(game)
    db.session.commit()
    return jsonify({"success": True, "picked_id": picked_id, "picked_level": picked_level})

@app.route('/challenge/toggle_auto', methods=['POST'])
@login_required
def challenge_toggle_auto():
    if not current_user.challenge_active_game:
        return jsonify({"error": "无对局"}), 400
    game = json_loads_safe(current_user.challenge_active_game)
    if not isinstance(game, dict):
        return jsonify({"error": "数据异常"}), 500
    game["is_auto"] = not game.get("is_auto", False)
    current_user.challenge_active_game = json_dumps_safe(game)
    db.session.commit()
    return jsonify({"success": True, "is_auto": game["is_auto"]})

@app.route('/challenge/state')
@login_required
def challenge_state():
    import time
    t0 = time.time()
    level = int(request.args.get('level', current_user.challenge_level))
    if not current_user.challenge_active_game:
        return jsonify({"error": "无对局"}), 404
    game = json_loads_safe(current_user.challenge_active_game)
    t1 = time.time()
    if not isinstance(game, dict):
        return jsonify({"error": "数据异常"}), 500

    if game.get("phase") == "selecting" and game.get("is_auto") and not game.get("finished"):
        lv = int(game.get("level", level))
        my_choice = _ai_pick_card(game, lv, "me")
        if my_choice:
            game["my_ready"] = list(my_choice)
            game["my_hand"] = [c for c in game.get("my_hand", []) if c not in my_choice]
            ai_choice = _ai_pick_card(game, lv, "ai")
            game["ai_ready"] = ai_choice
            if ai_choice:
                game["ai_hand"] = [c for c in game.get("ai_hand", []) if c not in ai_choice]
            _resolve_challenge_round(game)
            game["_resolved"] = True
            current_user.challenge_active_game = json_dumps_safe(game)
            db.session.commit()

    elapsed_since_reveal = None

    if game.get("phase") == "revealing" and game.get("revealed_at"):
        try:
            t = datetime.fromisoformat(game["revealed_at"])
            elapsed_since_reveal = (datetime.now() - t).total_seconds()
        except Exception:
            elapsed_since_reveal = 0

        if elapsed_since_reveal >= CHALLENGE_TIME_RESOLVE and not game.get("_resolved"):
            _resolve_challenge_round(game)
            game["_resolved"] = True
            current_user.challenge_active_game = json_dumps_safe(game)
            db.session.commit()

        if elapsed_since_reveal >= CHALLENGE_TIME_UPDATE and not game.get("finished"):
            if len(game.get("my_hand", [])) == 0 or len(game.get("ai_hand", [])) == 0:
                _finish_challenge(game, current_user, level)
            else:
                game["round_no"] = game.get("round_no", 1) + 1
                game["phase"] = "selecting"
                game["revealed_at"] = None
                game["my_played"] = []
                game["ai_played"] = []
                game["winner_card_id"] = None
                game["winner_side"] = None
                game["_resolved"] = False
                current_user.challenge_active_game = json_dumps_safe(game)
                db.session.commit()

    round_phase = "比攻" if game.get("round_no", 1) % 2 == 1 else "比防"
    my_lv_map = game.get("my_level_map", {})

    def _to_card(cid):
        base = CARD_BY_ID.get(cid)
        if not base:
            return None
        lv = int(my_lv_map.get(str(cid), 1))
        bonus = lv - 1
        return {
            **base,
            "level": lv,
            "atk": base["atk"] + bonus,
            "def": base["def"] + bonus,
        }

    my_hand_cards = [c for c in (_to_card(cid) for cid in game.get("my_hand", [])) if c]

    t_end = time.time()
    print(f"[challenge_state] load={t1-t0:.3f}s total={t_end-t0:.3f}s phase={game.get('phase')}", flush=True)
    return jsonify({
        "round_no": game.get("round_no", 1),
        "phase": game.get("phase", "selecting"),
        "round_phase": round_phase,
        "my_played": game.get("my_played", []),
        "ai_played": game.get("ai_played", []),
        "winner_card_id": (game.get("winner_card_ids") or [None])[0],
        "winner_card_ids": game.get("winner_card_ids", []),
        "winners": game.get("winners", []),
        "winner_side": game.get("winner_side"),
        "my_hand": my_hand_cards,
        "ai_hand_count": len(game.get("ai_hand", [])),
        "my_hand_count": len(game.get("my_hand", [])),
        "finished": game.get("finished", False),
        "won": game.get("won", False),
        "level": game.get("level", level),
        "materials": game.get("materials", 0),
        "card_pool_count": len(game.get("card_pool", [])),
        "history": game.get("history", []),
        "elapsed_since_reveal": elapsed_since_reveal if elapsed_since_reveal is not None else -1,
        "beauty_left": game.get("beauty_left", 3),
        "all_loser": game.get("all_loser", False),
        "is_auto": game.get("is_auto", False),
    })

def challenge_ai_thresholds(level):
    step = max(0, (800 - max(1, min(800, level))) // 100)
    return 43 - step, 47 - step
    
def _ai_pick_card(game, level, side="ai"):
    if side == "ai":
        hand_key, lv_key = "ai_hand", "ai_level_map"
    else:
        hand_key, lv_key = "my_hand", "my_level_map"
    ai_hand = game.get(hand_key, [])
    if not ai_hand:
        return []
    is_atk_round = (game.get("round_no", 1) % 2 == 1)
    ai_lv = game.get(lv_key, {})
    hand = []
    for cid in ai_hand:
        base = CARD_BY_ID.get(cid)
        if not base:
            continue
        lv = int(ai_lv.get(str(cid), 1))
        bonus = lv - 1
        hand.append({
            "id": cid, "name": base["name"], "level": lv,
            "atk": base["atk"] + bonus, "def": base["def"] + bonus,
        })
    if not hand:
        return []
    hand_by_name = {}
    for c in hand:
        hand_by_name.setdefault(c["name"], []).append(c)
    songjiang = hand_by_name.get("宋江", [])
    songjiang_card = songjiang[0] if songjiang else None
    pool = game.get("card_pool", [])
    if pool and songjiang_card:
        pool_powers = []
        for entry in pool:
            if isinstance(entry, dict):
                pid = entry.get("id"); plevel = entry.get("level", 1)
            else:
                pid = entry; plevel = 1
            pbase = CARD_BY_ID.get(pid)
            if not pbase: continue
            pbonus = plevel - 1
            pool_powers.append(pbase["atk"] + pbonus + pbase["def"] + pbonus)
        if pool_powers:
            avg_power = sum(pool_powers) / len(pool_powers)
            sj_power = songjiang_card["atk"] + songjiang_card["def"]
            if avg_power > sj_power:
                idx = random.randrange(len(pool))
                picked = pool.pop(idx)
                if isinstance(picked, dict):
                    picked_id = picked["id"]; picked_level = picked.get("level", 1)
                else:
                    picked_id = picked; picked_level = 1
                pool.append({"id": songjiang_card["id"], "level": songjiang_card["level"]})
                game[hand_key] = [cid for cid in ai_hand if cid != songjiang_card["id"]] + [picked_id]
                game[lv_key][str(picked_id)] = picked_level
                game["card_pool"] = pool
                return _ai_pick_card(game, level, side)
    used_ids = set()
    packages = []
    def try_combo(names):
        if not all(n in hand_by_name for n in names): return None
        picked = []
        for n in names:
            for c in hand_by_name[n]:
                if c["id"] not in used_ids:
                    picked.append(c); break
            else: return None
        return picked
    def consume(cards):
        for c in cards: used_ids.add(c["id"])
    for names in [["关胜","林冲","秦明","呼延灼","董平"],["阮小二","阮小五","阮小七"],["花荣","徐宁"],["张顺","李逵"],["解珍","解宝"]]:
        combo = try_combo(names)
        if combo:
            consume(combo); packages.append({"type":"combo","cards":combo})
    bahu_members = ["花荣","徐宁","杨志","索超","张清","朱仝","史进","穆弘"]
    bahu_available = [hand_by_name[n][0] for n in bahu_members if n in hand_by_name and hand_by_name[n][0]["id"] not in used_ids]
    if len(bahu_available) >= 8:
        consume(bahu_available); packages.append({"type":"combo","cards":bahu_available})
    for pair in [["阮小二","阮小五"],["阮小二","阮小七"],["阮小五","阮小七"],["张横","张顺"]]:
        combo = try_combo(pair)
        if combo:
            consume(combo); packages.append({"type":"combo","cards":combo}); break
    wu = hand_by_name.get("吴用", [])
    if wu and wu[0]["id"] not in used_ids:
        wu_card = wu[0]
        candidates = [c for c in hand if c["id"] not in used_ids and c["name"] != "吴用" and c["name"] not in ("扈三娘","白胜","孙二娘")]
        if candidates:
            lowest = min(candidates, key=lambda c: c["atk"] + c["def"])
            combo = [wu_card, lowest]; consume(combo); packages.append({"type":"combo","cards":combo})
    FUNCTIONAL_NAMES = {"白胜","孙二娘","扈三娘"}
    for c in hand:
        if c["id"] in used_ids: continue
        if c["name"] in FUNCTIONAL_NAMES: packages.append({"type":"func","cards":[c]})
        else: packages.append({"type":"single","cards":[c]})
    def package_stats(pkg):
        cards = pkg["cards"]
        if len(cards) == 1: return cards[0]["atk"], cards[0]["def"]
        combo_cards = []
        for c in cards:
            base = CARD_BY_ID.get(c["id"])
            if base: combo_cards.append({**base, "level": c["level"]})
        atk, dfn, _ = calc_combo_stats(combo_cards)
        if atk is None or dfn is None:
            atk = sum(c["atk"] for c in cards); dfn = sum(c["def"] for c in cards)
        return atk, dfn
    for pkg in packages: pkg["atk"], pkg["def"] = package_stats(pkg)
    atk_thr, def_thr = challenge_ai_thresholds(level)
    TOP_COMBOS = {"五虎将","八虎骑","水军三兄弟"}
    atk_pkgs, def_pkgs, func_pkgs = [], [], []
    for pkg in packages:
        if pkg["type"] == "func": func_pkgs.append(pkg); continue
        names = [c["name"] for c in pkg["cards"]]
        combo_name = None
        if len(pkg["cards"]) > 1:
            _, _, combo_name = calc_combo_stats(pkg["cards"])
        diff = pkg["atk"] - pkg["def"]
        is_single_linchong = (len(pkg["cards"]) == 1 and names[0] == "林冲")
        if combo_name in TOP_COMBOS or is_single_linchong or diff >= atk_thr: atk_pkgs.append(pkg)
        if combo_name in TOP_COMBOS or (not is_single_linchong and diff <= def_thr): def_pkgs.append(pkg)
    if is_atk_round: candidates = atk_pkgs + func_pkgs; fallback_key = "def"
    else: candidates = def_pkgs + func_pkgs; fallback_key = "atk"
    if candidates: chosen = random.choice(candidates)
    else:
        all_pkgs = atk_pkgs + def_pkgs
        if not all_pkgs: return [hand[0]["id"]]
        all_pkgs.sort(key=lambda p: p[fallback_key]); chosen = all_pkgs[0]
    return [c["id"] for c in chosen["cards"]]

def _classify_play(cards):
    names = [c["name"] for c in cards]
    if not names:
        return {"kind": "empty"}

    if len(cards) >= 2:
        _, _, combo_name = calc_combo_stats(cards)
        if combo_name in ("五虎将", "八虎骑"):
            return {"kind": "top_combo", "combo_name": combo_name, "cards": cards}
        if combo_name == "双炸":
            return {"kind": "double_bomb", "cards": cards}
        if combo_name in ("风流威猛", "水军三兄弟"):
            return {"kind": "eat_combo", "combo_name": combo_name, "cards": cards}

    if any(n in ("白胜", "孙二娘") for n in names):
        return {"kind": "single_bomb", "cards": cards}

    if "扈三娘" in names:
        return {"kind": "beauty", "cards": cards}

    if len(cards) >= 2:
        _, _, combo_name = calc_combo_stats(cards)
        if combo_name:
            return {"kind": "combo", "combo_name": combo_name, "cards": cards}

    return {"kind": "single", "cards": cards}


def _resolve_challenge_round(game):
    my_ready = game.get("my_ready", [])
    ai_ready = game.get("ai_ready", [])
    if not my_ready or not ai_ready:
        return

    game["all_loser"] = False
    is_atk_round = (game.get("round_no", 1) % 2 == 1)
    dim = "atk" if is_atk_round else "def"
    other_dim = "def" if is_atk_round else "atk"

    my_lv = game.get("my_level_map", {})
    ai_lv = game.get("ai_level_map", {})

    def make_card(cid, lv_map):
        base = CARD_BY_ID.get(cid)
        if not base:
            return None
        lv = int(lv_map.get(str(cid), 1))
        bonus = lv - 1
        return {
            "id": cid,
            "name": base["name"],
            "nick": base.get("nick", ""),
            "level": lv,
            "atk": base["atk"] + bonus,
            "def": base["def"] + bonus,
        }

    my_cards = [c for c in (make_card(cid, my_lv) for cid in my_ready) if c]
    ai_cards = [c for c in (make_card(cid, ai_lv) for cid in ai_ready) if c]
    if not my_cards or not ai_cards:
        return

    my_play = _classify_play(my_cards)
    ai_play = _classify_play(ai_cards)

    def eff_atk_def(play):
        cards = play["cards"]
        if play["kind"] in ("top_combo", "eat_combo"):
            atk, dfn, _ = calc_combo_stats(cards)
            return atk, dfn
        if play["kind"] == "combo":
            atk, dfn, _ = calc_combo_stats(cards)
            return atk, dfn
        if play["kind"] == "double_bomb":
            return None, None
        if play["kind"] in ("single_bomb", "beauty"):
            return None, None
        c = cards[0]
        return c["atk"], c["def"]

    my_eff_atk, my_eff_def = eff_atk_def(my_play)
    ai_eff_atk, ai_eff_def = eff_atk_def(ai_play)

    movements = []
    winners = []

    def move(cards, frm, to):
        for c in cards:
            movements.append({
                "card_id": c["id"],
                "level": c.get("level", 1),
                "from": frm,
                "to": to,
            })

    def give_combo_win(winner_side, winner_play, loser_play):
        other_side = "ai" if winner_side == "me" else "me"
        other_play = loser_play
        move(winner_play["cards"], winner_side, "pool")
        move(other_play["cards"], other_side, winner_side)
        if winner_play.get("combo_name") in ("五虎将", "八虎骑"):
            other_gp = "ai" if winner_side == "me" else "me"
            if other_gp == "ai":
                pool_hand = game.get("ai_hand", [])
                if pool_hand:
                    stolen = random.choice(pool_hand)
                    game["ai_hand"] = [c for c in pool_hand if c != stolen]
                    game["my_hand"].append(stolen)
                    ai_lv_map = game.get("ai_level_map", {})
                    my_lv_map = game.get("my_level_map", {})
                    my_lv_map[str(stolen)] = ai_lv_map.get(str(stolen), 1)
                    game["my_level_map"] = my_lv_map
            else:
                pool_hand = game.get("my_hand", [])
                if pool_hand:
                    stolen = random.choice(pool_hand)
                    game["my_hand"] = [c for c in pool_hand if c != stolen]
                    game["ai_hand"].append(stolen)
                    my_lv_map = game.get("my_level_map", {})
                    ai_lv_map = game.get("ai_level_map", {})
                    ai_lv_map[str(stolen)] = my_lv_map.get(str(stolen), 1)
                    game["ai_level_map"] = ai_lv_map
        winners.append(winner_side)

    def give_all_to_pool():
        move(my_play["cards"], "me", "pool")
        move(ai_play["cards"], "ai", "pool")
        game["all_loser"] = True

    def give_beauty(beauty_side, beauty_play, other_play):
        HANDSOME_NAMES = {"林冲", "柴进", "燕青", "花荣", "徐宁"}
        all_cards = [("me", c) for c in my_play["cards"]] + [("ai", c) for c in ai_play["cards"]]
        handsome_cards = [(side, c) for side, c in all_cards if c["name"] in HANDSOME_NAMES]
        for side, c in handsome_cards:
            movements.append({"card_id": c["id"], "from": side, "to": "pool"})

        non_handsome_cards = [(side, c) for side, c in all_cards
                              if c["name"] not in HANDSOME_NAMES and c["name"] != "扈三娘"]
        for side, c in non_handsome_cards:
            movements.append({"card_id": c["id"], "from": side, "to": beauty_side})

        beauty_left = game.get("beauty_left", 3)
        beauty_card = next(c for c in beauty_play["cards"] if c["name"] == "扈三娘")

        if beauty_left <= 1:
            movements.append({"card_id": beauty_card["id"], "from": beauty_side, "to": "pool"})
        else:
            all_cards_with_beauty = [("me", c) for c in my_play["cards"]] + [("ai", c) for c in ai_play["cards"]]
            handsome_in_play = [(side, c) for side, c in all_cards_with_beauty if c["name"] in HANDSOME_NAMES]
            if handsome_in_play:
                target_side, target = max(handsome_in_play, key=lambda sc: (sc[1][dim], sc[1][other_dim]))
                movements.append({"card_id": beauty_card["id"], "from": beauty_side, "to": target_side})
                if target_side not in winners:
                    winners.append(target_side)
            else:
                target_side, target = max(all_cards_with_beauty, key=lambda sc: (sc[1][dim], sc[1][other_dim]))
                if target["id"] == beauty_card["id"]:
                    movements.append({"card_id": beauty_card["id"], "from": beauty_side, "to": beauty_side})
                    if beauty_side not in winners:
                        winners.append(beauty_side)
                else:
                    movements.append({"card_id": beauty_card["id"], "from": beauty_side, "to": target_side})
                    if target_side not in winners:
                        winners.append(target_side)

        if beauty_left > 1:
            game["beauty_left"] = beauty_left - 1

        if non_handsome_cards:
            if beauty_side not in winners:
                winners.append(beauty_side)

    my_kind = my_play["kind"]
    ai_kind = ai_play["kind"]

    if my_kind == "top_combo" and ai_kind != "top_combo":
        give_combo_win("me", my_play, ai_play)
    elif ai_kind == "top_combo" and my_kind != "top_combo":
        give_combo_win("ai", ai_play, my_play)
    elif my_kind == "top_combo" and ai_kind == "top_combo":
        w = random.choice(["me", "ai"])
        give_combo_win(w, my_play if w == "me" else ai_play, ai_play if w == "me" else my_play)
    elif my_kind == "double_bomb" or ai_kind == "double_bomb":
        give_all_to_pool()
    elif my_kind == "eat_combo" and my_play.get("combo_name") == "风流威猛":
        give_combo_win("me", my_play, ai_play)
    elif ai_kind == "eat_combo" and ai_play.get("combo_name") == "风流威猛":
        give_combo_win("ai", ai_play, my_play)
    elif my_kind == "eat_combo" and my_play.get("combo_name") == "水军三兄弟":
        give_combo_win("me", my_play, ai_play)
    elif ai_kind == "eat_combo" and ai_play.get("combo_name") == "水军三兄弟":
        give_combo_win("ai", ai_play, my_play)
    elif my_kind == "single_bomb" or ai_kind == "single_bomb":
        give_all_to_pool()
    elif my_kind == "beauty" and ai_kind == "beauty":
        give_all_to_pool()
    elif my_kind == "beauty":
        give_beauty("me", my_play, ai_play)
    elif ai_kind == "beauty":
        give_beauty("ai", ai_play, my_play)
    else:
        if my_eff_atk is None or ai_eff_atk is None:
            give_all_to_pool()
        else:
            my_value = my_eff_atk if dim == "atk" else my_eff_def
            ai_value = ai_eff_atk if dim == "atk" else ai_eff_def
            my_other = my_eff_def if dim == "atk" else my_eff_atk
            ai_other = ai_eff_def if dim == "atk" else ai_eff_atk

            if my_value > ai_value or (my_value == ai_value and my_other > ai_other):
                move(my_play["cards"], "me", "pool")
                move(ai_play["cards"], "ai", "me")
                winners.append("me")
            elif my_value < ai_value or (my_value == ai_value and my_other < ai_other):
                move(ai_play["cards"], "ai", "pool")
                move(my_play["cards"], "me", "ai")
                winners.append("ai")
            else:
                move(my_play["cards"], "me", "pool")
                move(ai_play["cards"], "ai", "pool")

    pool = game.get("card_pool", [])
    for m in movements:
        cid = m["card_id"]
        frm = m["from"]
        to = m["to"]
        if frm == "me":
            game["my_hand"] = [c for c in game.get("my_hand", []) if c != cid]
        elif frm == "ai":
            game["ai_hand"] = [c for c in game.get("ai_hand", []) if c != cid]
        if to == "pool":
            pool.append({"id": cid, "level": m.get("level", 1)})
        elif to == "me":
            game["my_hand"].append(cid)
            if frm == "ai":
                ai_lv_map = game.get("ai_level_map", {})
                my_lv_map = game.get("my_level_map", {})
                my_lv_map[str(cid)] = ai_lv_map.get(str(cid), 1)
                game["my_level_map"] = my_lv_map
        elif to == "ai":
            game["ai_hand"].append(cid)
            if frm == "me":
                my_lv_map = game.get("my_level_map", {})
                ai_lv_map = game.get("ai_level_map", {})
                ai_lv_map[str(cid)] = my_lv_map.get(str(cid), 1)
                game["ai_level_map"] = ai_lv_map
    game["card_pool"] = pool

    winner_card_ids = []
    for m in movements:
        if m["from"] in winners:
            winner_card_ids.append(m["card_id"])
    winner_card_ids = list(set(winner_card_ids))

    game["winners"] = winners
    game["winner_card_ids"] = winner_card_ids
    game["winner_side"] = winners[0] if len(winners) == 1 else None

    game["my_played"] = my_cards
    game["ai_played"] = ai_cards
    game["my_ready"] = []
    game["ai_ready"] = []
    game["phase"] = "revealing"
    game["revealed_at"] = datetime.now().isoformat()

    SPECIAL_NAMES = {"五虎将", "八虎骑", "水军三兄弟", "风流威猛", "双炸", "炸弹", "美女"}
    if len(my_cards) == 1:
        c = my_cards[0]
        my_card_for_record = dict(c)
        if c["name"] in ("扈三娘", "白胜", "孙二娘"):
            my_card_for_record["no_stats"] = True
    else:
        _, _, combo_name = calc_combo_stats(my_cards)
        name = combo_name or "组合"
        my_card_for_record = {
            "name": name,
            "level": 1,
            "atk": my_eff_atk or 0,
            "def": my_eff_def or 0,
            "is_combo": True,
            "cards": my_cards,
        }
        if name in SPECIAL_NAMES:
            my_card_for_record["no_stats"] = True

    if len(ai_cards) == 1:
        c = ai_cards[0]
        ai_card_for_record = dict(c)
        if c["name"] in ("扈三娘", "白胜", "孙二娘"):
            ai_card_for_record["no_stats"] = True
    else:
        _, _, combo_name = calc_combo_stats(ai_cards)
        name = combo_name or "组合"
        ai_card_for_record = {
            "name": name,
            "level": 1,
            "atk": ai_eff_atk or 0,
            "def": ai_eff_def or 0,
            "is_combo": True,
            "cards": ai_cards,
        }
        if name in SPECIAL_NAMES:
            ai_card_for_record["no_stats"] = True

    hist = game.get("history", [])
    hist.append({
        "round": game.get("round_no", 1),
        "dim": dim,
        "my_card": my_card_for_record,
        "ai_card": ai_card_for_record,
        "winners": winners,
    })
    game["history"] = hist

def _finish_challenge(game, user, level, force_lose=False):
    if game.get("finished"):
        return
    ensure_challenge_today_reset(user)
    won = False
    if not force_lose:
        if len(game.get("my_hand", [])) > 0 and len(game.get("ai_hand", [])) == 0:
            won = True
        elif len(game.get("my_hand", [])) == 0 and len(game.get("ai_hand", [])) > 0:
            won = False
        else:
            won = len(game.get("my_hand", [])) > len(game.get("ai_hand", []))

    game["finished"] = True
    game["won"] = won
    game["phase"] = "finished"

    materials = 0
    if won:
        win_index = user.challenge_today_wins or 0
        materials = challenge_materials(level, win_index)
        user.materials = (user.materials or 0) + materials
        user.challenge_today_wins = win_index + 1
        user.challenge_wins_total = (user.challenge_wins_total or 0) + 1
        if level >= (user.challenge_level or 1):
            user.challenge_level = min(CHALLENGE_MAX_LEVEL, level + 1)
    else:
        user.challenge_losses_total = (user.challenge_losses_total or 0) + 1

    # ★ 核心预计算：存入 User 表（用于资料页极速查询）
    user.chal_total_games = (user.chal_total_games or 0) + 1
    if won:
        user.chal_total_wins = (user.chal_total_wins or 0) + 1
    if level > (user.chal_max_level or 0):
        user.chal_max_level = level

    record = ChallengeRecord(
        user_id=user.id,
        level=level,
        won=bool(won),
        played_at=datetime.now(),
    )
    db.session.add(record)

    game["materials"] = materials
    current_user.challenge_active_game = json_dumps_safe(game)
    db.session.commit()


@app.route('/challenge/result', methods=['POST'])
@login_required
def challenge_result():
    return jsonify({"success": True})


@app.route('/challenge/quit', methods=['POST'])
@login_required
def challenge_quit():
    user = current_user
    game_raw = user.challenge_active_game
    if game_raw:
        game = json_loads_safe(game_raw)
        if isinstance(game, dict) and not game.get("finished"):
            level = int(game.get("level", user.challenge_level))
            _finish_challenge(game, user, level, force_lose=True)
    user.challenge_active_game = ""
    db.session.commit()
    return jsonify({"success": True})


@app.route('/challenge/test_ai_deck')
@login_required
def challenge_test_ai_deck():
    lines = []
    for lvl in [1, 2, 10, 100, 400, 800]:
        mn, mx = level_to_ai_power_range(lvl)
        deck = gen_ai_deck(mn, mx, lvl)
        if not deck:
            lines.append(f"第 {lvl} 关：生成失败")
            continue
        total = sum(c["atk"] + c["def"] for c in deck)
        lines.append(f"=== 第 {lvl} 关（目标 {mn}~{mx}，实际 {total}）===")
        for c in deck:
            lines.append(f"  {c['name']} Lv{c['level']} atk={c['atk']} def={c['def']} role={c['role']}")
    return "<pre>" + "\n".join(lines) + "</pre>"

# ========== 搏卡（多房间版） ==========

def gen_room_code():
    chars = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    for _ in range(50):
        code = ''.join(random.choices(chars, k=6))
        if not BokaRoom.query.filter_by(room_code=code).first():
            return code
    return ''.join(random.choices(chars, k=6))

# ========== 搏卡状态缓存 ==========
_LAST_CLEANUP_AT = 0
_CLASS_COUNT_CACHE = None
_CLASS_COUNT_CACHE_AT = 0

def invalidate_class_count_cache():
    global _CLASS_COUNT_CACHE, _CLASS_COUNT_CACHE_AT
    _CLASS_COUNT_CACHE = None
    _CLASS_COUNT_CACHE_AT = 0

def get_class_count():
    global _CLASS_COUNT_CACHE, _CLASS_COUNT_CACHE_AT
    import time
    now = time.time()
    if _CLASS_COUNT_CACHE is None or now - _CLASS_COUNT_CACHE_AT > 60:
        _CLASS_COUNT_CACHE = ClassCollection.query.count()
        _CLASS_COUNT_CACHE_AT = now
    return _CLASS_COUNT_CACHE

def touch_room(room):
    """更新房间活跃时间（仅关键操作调用）"""
    room.last_activity_at = datetime.now()


def refresh_all_ready_since(room):
    """重新计算「全员已准备」的起始时刻（等待状态才需要）"""
    if room.status != "waiting":
        room.all_ready_since = None
        return
    players = BokaPlayer.query.filter_by(room_id=room.id).all()
    if len(players) >= 2 and all(p.ready for p in players):
        if room.all_ready_since is None:
            room.all_ready_since = datetime.now()
    else:
        room.all_ready_since = None


def _dissolve_room(room):
    """解散房间：删所有相关记录 + 清 boka_room_id + 清缓存（调用方负责 commit）"""
    players = BokaPlayer.query.filter_by(room_id=room.id).all()
    for p in players:
        u = User.query.filter_by(username=p.username).first()
        if u:
            u.boka_room_id = None
    games = BokaGame.query.filter_by(room_id=room.id).all()
    for g in games:
        BokaGamePlayer.query.filter_by(game_id=g.id).delete()
        db.session.delete(g)
    BokaPlayer.query.filter_by(room_id=room.id).delete()
    code = room.room_code
    db.session.delete(room)
    BOKA_ROOM_CACHE.pop(code, None)

def cleanup_expired_players(room):
    global _LAST_CLEANUP_AT
    import time
    now_ts = time.time()
    if now_ts - _LAST_CLEANUP_AT < 30:
        return
    _LAST_CLEANUP_AT = now_ts

    if room.status != "waiting":
        return
    now = datetime.now()
    players = BokaPlayer.query.filter_by(room_id=room.id).all()
    real_players = [p for p in players if not p.is_ai]

    # === 1. 踢出：普通玩家 5 分钟没准备 ===
    to_delete = []
    for p in real_players:
        if p.status_changed_at is None:
            continue
        if p.ready:
            continue
        if p.username == room.owner_username:
            continue  # 房主单独处理
        if (now - p.status_changed_at).total_seconds() > 5 * 60:
            to_delete.append(p)

    if to_delete:
        usernames = [p.username for p in to_delete]
        users = User.query.filter(User.username.in_(usernames)).all()
        for u in users:
            u.boka_room_id = None
        for p in to_delete:
            db.session.delete(p)
        db.session.flush()

    # 刷新剩余玩家
    remain_players = BokaPlayer.query.filter_by(room_id=room.id).all()
    remain_real = [p for p in remain_players if not p.is_ai]

    # === 2. 转移房主 ===
    owner_p = next((p for p in remain_real if p.username == room.owner_username), None)
    transfer_owner = False

    # 2a. 房主未准备 5 分钟（且还有其他真人）
    if len(remain_real) >= 2 and owner_p and not owner_p.ready and owner_p.status_changed_at:
        if (now - owner_p.status_changed_at).total_seconds() > 5 * 60:
            transfer_owner = True

    # 2b. 全员已准备 5 分钟没开始（真人 ≥2）
    if not transfer_owner and len(remain_real) >= 2 and len(remain_players) >= 2:
        if all(p.ready for p in remain_players) and room.all_ready_since:
            if (now - room.all_ready_since).total_seconds() > 5 * 60:
                transfer_owner = True

    if transfer_owner:
        candidates = [p for p in remain_real if p.username != room.owner_username]
        if candidates:
            candidates.sort(key=lambda p: p.seat)
            new_owner = candidates[0]
            room.owner_username = new_owner.username

            # 新房主重置计时（给 5 分钟宽限）
            new_owner.status_changed_at = now
            # 前房主降级，重置计时（给 5 分钟重新准备）
            if owner_p:
                owner_p.status_changed_at = now

            # 重置 all_ready_since（给新房主 5 分钟开始）
            room.all_ready_since = None
            all_now = BokaPlayer.query.filter_by(room_id=room.id).all()
            if len(all_now) >= 2 and all(p.ready for p in all_now):
                room.all_ready_since = now
        else:
            _dissolve_room(room)
            db.session.commit()
            return

    # === 3. 无真人 → 解散 ===
    remain_real_count = BokaPlayer.query.filter_by(room_id=room.id, is_ai=False).count()
    if remain_real_count == 0:
        _dissolve_room(room)
        db.session.commit()
        return

    db.session.commit()

def _build_room_state(room):
    players = BokaPlayer.query.filter_by(room_id=room.id).order_by(BokaPlayer.seat).all()
    ready_count = sum(1 for p in players if p.ready)
    return {
        "room_id": room.room_code,
        "status": room.status,
        "count": len(players),
        "max_players": room.max_players,
        "ready_count": ready_count,
        "owner": room.owner_username,
        "players": [
            {
                "username": p.username,
                "nickname": p.nickname or p.username,
                "avatar": f"/static/avatars/{p.username}.jpg",
                "is_owner": p.username == room.owner_username,
                "ready": p.ready,
                "is_ai": p.is_ai,
                "is_me": p.username == current_user.username,
            }
            for p in players
        ],
    }

# ========== 大厅 ==========
_LAST_ZOMBIE_ABORT_AT = 0

def abort_zombie_rooms():
    """清理 6 小时无活动的 waiting / playing 房间（强制解散，不计分）"""
    global _LAST_ZOMBIE_ABORT_AT
    import time
    now_ts = time.time()
    if now_ts - _LAST_ZOMBIE_ABORT_AT < 60:
        return
    _LAST_ZOMBIE_ABORT_AT = now_ts
    try:
        now = datetime.now()
        cutoff = now - timedelta(hours=6)
        zombies = BokaRoom.query.filter(
            BokaRoom.status.in_(["waiting", "playing"]),
            BokaRoom.last_activity_at != None,
            BokaRoom.last_activity_at < cutoff,
        ).all()
        for room in zombies:
            code = room.room_code
            status = room.status
            _dissolve_room(room)
            print(f"⚠️ 强制解散僵尸房间 {code}（{status}）", flush=True)
        if zombies:
            db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"⚠️ abort_zombie_rooms failed: {e}", flush=True)

@app.route('/boka')
@login_required
def boka():
    ensure_boka_month_settled()
    abort_zombie_rooms()
    season_start = get_current_season_start()
    season_games = BokaGameRecord.query.filter(
        BokaGameRecord.username == current_user.username,
        BokaGameRecord.played_at >= season_start,
    ).count()

    all_users = User.query.order_by(User.score.desc()).all()
    my_rank = 0
    for idx, u in enumerate(all_users, start=1):
        if u.id == current_user.id:
            my_rank = idx
            break

    class_count = get_class_count()
    pool_capacity = min(class_count, 42)
    can_create = pool_capacity >= 6

    return render_template('boka.html',
                           score=current_user.score or 0,
                           rank=my_rank,
                           season_games=season_games,
                           can_create=can_create)

@app.route('/boka/reset_all')
@login_required
def boka_reset_all():
    BokaGamePlayer.query.delete()
    BokaGame.query.delete()
    BokaPlayer.query.delete()
    BokaRoom.query.delete()
    User.query.update({"boka_room_id": None})
    db.session.commit()
    return "✅ 所有搏卡房间已清空"
    
@app.route('/boka/rooms')
@login_required
def boka_rooms():
    abort_zombie_rooms()
    rooms = BokaRoom.query.order_by(BokaRoom.created_at.desc()).all()
    result = []
    for r in rooms:
        cleanup_expired_players(r)
        # ★ 核心：大厅显示按座位号排序
        players = BokaPlayer.query.filter_by(room_id=r.id).order_by(BokaPlayer.seat).all()

        # 若房间在搏卡中，算出每个玩家是“搏卡中”还是“已淘汰”
        playing_usernames = set()
        eliminated_usernames = set()
        if r.status == "playing":
            game = BokaGame.query.filter_by(room_id=r.id).order_by(BokaGame.id.desc()).first()
            if game:
                for gp in BokaGamePlayer.query.filter_by(game_id=game.id).all():
                    if gp.surrendered or len(json_loads_safe(gp.hand)) == 0:
                        eliminated_usernames.add(gp.username)
                    else:
                        playing_usernames.add(gp.username)

        def _player_status(p):
            if p.username in playing_usernames:
                return "搏卡中"
            if p.username in eliminated_usernames:
                return "已淘汰"
            return "已准备" if p.ready else "未准备"

        result.append({
            "room_id": r.room_code,
            "status": "准备中" if r.status == "waiting" else "游戏中",
            "count": len(players),
            "max_players": r.max_players,
            "owner": r.owner_username,
            "players": [
                {"name": p.nickname or p.username, "username": p.username,
                 "avatar": f"/static/avatars/{p.username}.jpg",
                 "is_owner": p.username == r.owner_username,
                 "status": _player_status(p)}
                for p in players
            ],
            "joined": any(p.username == current_user.username for p in players),
        })
    return jsonify({"rooms": result})

@app.route('/boka/create', methods=['POST'])
@login_required
def boka_create():
    class_count = get_class_count()
    pool_capacity = min(class_count, 42)
    if pool_capacity < 6:
        return jsonify({"error": "班级收藏不足，无法创建房间"}), 400

    final_max_players = min(14, pool_capacity // 3)
    final_max_players = max(2, final_max_players)

    leave_any_room(current_user)
    code = gen_room_code()

    room = BokaRoom(
        room_code=code,
        owner_username=current_user.username,
        status="waiting",
        max_players=final_max_players,
        created_at=datetime.now(),
        pool_capacity=pool_capacity,
        last_activity_at=datetime.now(),
    )
    db.session.add(room)
    db.session.flush()
    p = BokaPlayer(
        room_id=room.id,
        username=current_user.username,
        nickname=current_user.nickname or current_user.username,
        ready=False,
        seat=0,
        joined_at=datetime.now(),
        status_changed_at=datetime.now(),
        is_ai=False,
    )
    db.session.add(p)
    current_user.boka_room_id = room.id
    db.session.commit()
    return jsonify({"room_id": code})

def leave_any_room(user):
    if not user.boka_room_id:
        return
    room = BokaRoom.query.get(user.boka_room_id)
    if room:
        if room.owner_username == user.username:
            games = BokaGame.query.filter_by(room_id=room.id).all()
            for g in games:
                BokaGamePlayer.query.filter_by(game_id=g.id).delete()
                db.session.delete(g)
            BokaPlayer.query.filter_by(room_id=room.id).delete()
            db.session.delete(room)
        else:
            BokaPlayer.query.filter_by(room_id=room.id, username=user.username).delete()
    user.boka_room_id = None
    db.session.commit()


# ========== 房间页 ==========

@app.route('/boka/room/<room_code>')
@login_required
def boka_room(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room:
        return redirect(url_for('boka'))

    cleanup_expired_players(room)

    # playing 状态：局内玩家直接跳战斗页（防手动输 URL 进房间页）
    if room.status == "playing":
        game = BokaGame.query.filter_by(room_id=room.id).order_by(BokaGame.id.desc()).first()
        if game and not game.finished_at:
            gp = BokaGamePlayer.query.filter_by(game_id=game.id, username=current_user.username).first()
            if gp:
                return redirect(url_for('boka_battle', room_code=room_code))

    me = BokaPlayer.query.filter_by(room_id=room.id, username=current_user.username).first()
    
    # 如果我不在这个房间的数据库里，立刻尝试加入
    if not me:
        # 1. 如果我在别的房间，先退掉那个房间
        if current_user.boka_room_id and current_user.boka_room_id != room.id:
            leave_any_room(current_user)
            
        player_count = BokaPlayer.query.filter_by(room_id=room.id).count()
        if player_count >= room.max_players:
            return "房间已满", 403
            
        # 2. 顺排到最后
        max_seat = db.session.query(db.func.max(BokaPlayer.seat)).filter_by(room_id=room.id).scalar()
        next_seat = (max_seat + 1) if max_seat is not None else 0

        me = BokaPlayer(
            room_id=room.id,
            username=current_user.username,
            nickname=current_user.nickname or current_user.username,
            ready=False,
            seat=next_seat,
            joined_at=datetime.now(),
            status_changed_at=datetime.now(),
            is_ai=False,
        )
        db.session.add(me)
        current_user.boka_room_id = room.id
        touch_room(room)
        refresh_all_ready_since(room)
        db.session.commit()
        
        # ★ 核心修复：如果有旧的缓存，强制刷新它！
        if room_code in BOKA_ROOM_CACHE:
            # 重新从数据库加载一次缓存
            db_players = BokaPlayer.query.filter_by(room_id=room.id).order_by(BokaPlayer.seat).all()
            BOKA_ROOM_CACHE[room_code] = [
                {
                    "username": p.username,
                    "nickname": p.nickname or p.username,
                    "is_owner": p.username == room.owner_username,
                    "ready": p.ready,
                    "is_ai": p.is_ai,
                    "is_me": p.username == current_user.username,
                    "id": p.id
                } for p in db_players
            ]
    else:
        # 如果我已经在房间里，更新一下时间并保存
        me.status_changed_at = datetime.now()
        touch_room(room)
        db.session.commit()

    players = BokaPlayer.query.filter_by(room_id=room.id).order_by(BokaPlayer.seat).all()
    ready_count = sum(1 for p in players if p.ready)
    is_owner = room.owner_username == current_user.username
    
    return render_template('boka_room.html',
                           room_code=room.room_code,
                           room_id=room.id,
                           invite_url=request.url,
                           ready_count=ready_count,
                           player_count=len(players),
                           is_ready=me.ready,
                           is_owner=is_owner,
                           players=[
                               {"username": p.username, "nickname": p.nickname or p.username,
                                "is_owner": p.username == room.owner_username,
                                "ready": p.ready}
                               for p in players
                           ])

@app.route('/boka/room/<room_code>/state')
@login_required
def boka_room_state(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room:
        return jsonify({"error": "房间不存在"}), 404

    cleanup_expired_players(room)
    abort_zombie_rooms()

    # 检查玩家是否还在房间（可能被 cleanup 踢了）
    still_in_room = BokaPlayer.query.filter_by(room_id=room.id, username=current_user.username).first()
    if not still_in_room:
        return jsonify({"error": "你已被移出房间"}), 404

    # 1. 初始化/读取玩家缓存
    if room_code not in BOKA_ROOM_CACHE:
        db_players = BokaPlayer.query.filter_by(room_id=room.id).order_by(BokaPlayer.seat).all()
        BOKA_ROOM_CACHE[room_code] = [
            {
                "username": p.username,
                "nickname": p.nickname or p.username,
                "is_owner": p.username == room.owner_username,
                "ready": p.ready,
                "is_ai": p.is_ai,
                "is_me": p.username == current_user.username,
                "id": p.id
            } for p in db_players
        ]
    
    players_cache = BOKA_ROOM_CACHE[room_code]
    me = next((p for p in players_cache if p["username"] == current_user.username), None)

    # 2. 如果房间正在游戏，我们需要查出谁还在牌局里（谁被淘汰了）
    playing_usernames = set()
    eliminated_usernames = set()
    
    if room.status == "playing":
        game = BokaGame.query.filter_by(room_id=room.id).order_by(BokaGame.id.desc()).first()
        if game:
            gps = BokaGamePlayer.query.filter_by(game_id=game.id).all()
            for gp in gps:
                if gp.surrendered or len(json_loads_safe(gp.hand)) == 0:
                    eliminated_usernames.add(gp.username)
                else:
                    playing_usernames.add(gp.username)

    # ★ 核心修复：从数据库查出真实的座位顺序，强制给缓存排序，防止玩家上下乱跳
    db_order = BokaPlayer.query.filter_by(room_id=room.id).order_by(BokaPlayer.seat).all()
    seat_map = {p.username: p.seat for p in db_order}
    players_cache.sort(key=lambda x: seat_map.get(x["username"], 999))

    # 3. 组装返回给前端的 players 数据，并注入 status 字段
    players_data = []
    # 查出本局所有玩家的座位表（提前查一次）
    game_player_map = {}
    if room.status == "playing":
        game = BokaGame.query.filter_by(room_id=room.id).order_by(BokaGame.id.desc()).first()
        if game:
            for gp in BokaGamePlayer.query.filter_by(game_id=game.id).all():
                game_player_map[gp.username] = gp

    for p in players_cache:
        # ★ 核心：计算 status_text
        if room.status == "playing":
            if p["username"] in playing_usernames:
                status_text = "搏卡中"
            elif p["username"] in eliminated_usernames:
                status_text = "已淘汰"
            else:
                status_text = "已准备" if p["ready"] else "未准备"
        else:
            status_text = "已准备" if p["ready"] else "未准备"

        # ★ 获取座位号（如果有的话）
        game_seat = None
        if p["username"] in game_player_map:
            game_seat = game_player_map[p["username"]].seat if hasattr(game_player_map[p["username"]], 'seat') else 0

        players_data.append({
            "username": p["username"],
            "nickname": p["nickname"],
            "is_owner": p["is_owner"],
            "ready": p["ready"],
            "is_ai": p["is_ai"],
            "is_me": p["is_me"],
            "status": status_text,  # 加上这句之后就不报错了
            "game_seat": game_seat,
            "is_auto": False
        })

    # 4. 返回数据
    return jsonify({
        "room_id": room.room_code,
        "status": room.status,
        "count": len(players_cache),
        "max_players": room.max_players,
        "ready_count": sum(1 for p in players_cache if p["ready"]),
        "owner": room.owner_username,
        "is_ready": me["ready"] if me else False,
        "is_owner": (room.owner_username == current_user.username),
        "players": players_data # 使用组装好的新列表
    })

@app.route('/boka/room/<room_code>/ready', methods=['POST'])
@login_required
def boka_ready(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room:
        return jsonify({"error": "房间不存在"}), 404

    if room_code not in BOKA_ROOM_CACHE:
        db_players = BokaPlayer.query.filter_by(room_id=room.id).order_by(BokaPlayer.seat).all()
        BOKA_ROOM_CACHE[room_code] = [
            {"username": p.username, "nickname": p.nickname or p.username,
             "is_owner": p.username == room.owner_username, "ready": p.ready,
             "is_ai": p.is_ai, "is_me": p.username == current_user.username, "id": p.id}
            for p in db_players
        ]
    
    players_cache = BOKA_ROOM_CACHE[room_code]

    # ★ 核心修复：在这里强制按数据库的座位号排序
    db_order = BokaPlayer.query.filter_by(room_id=room.id).order_by(BokaPlayer.seat).all()
    seat_map = {p.username: p.seat for p in db_order}
    players_cache.sort(key=lambda x: seat_map.get(x["username"], 999))

    me_cache = next((p for p in players_cache if p["username"] == current_user.username), None)
    if not me_cache:
        return jsonify({"error": "你不在房间"}), 400

    new_ready = not me_cache["ready"]
    me_cache["ready"] = new_ready
    ready_count = sum(1 for p in players_cache if p["ready"])

    # ★ 核心修复：用 filter_by 查，并用同步提交，绝对不会 500
    me_db = BokaPlayer.query.filter_by(id=me_cache["id"]).first()
    if me_db:
        me_db.ready = new_ready
        me_db.status_changed_at = datetime.now()
        touch_room(room)
        refresh_all_ready_since(room)
        db.session.commit()

    return jsonify({
        "room_id": room.room_code,
        "status": room.status,
        "count": len(players_cache),
        "max_players": room.max_players,
        "ready_count": ready_count,
        "owner": room.owner_username,
        "is_ready": new_ready,
        "is_owner": (room.owner_username == current_user.username),
        "players": [
            {"username": p["username"], "nickname": p["nickname"], "is_owner": p["is_owner"],
             "ready": p["ready"], "is_ai": p["is_ai"], "is_me": p["is_me"]}
            for p in players_cache
        ],
    })

@app.route('/boka/room/<room_code>/add_bot', methods=['POST'])
@login_required
def boka_add_bot(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room:
        return jsonify({"error": "房间不存在"}), 404
    if room.owner_username != current_user.username:
        return jsonify({"error": "只有房主能添加机器人"}), 403
    if room.status != "waiting":
        return jsonify({"error": "游戏已开始"}), 400

    player_count = BokaPlayer.query.filter_by(room_id=room.id).count()
    if player_count >= room.max_players:
        return jsonify({"error": "房间已满"}), 400

    existing_names = {p.nickname for p in BokaPlayer.query.filter_by(room_id=room.id).all()}
    candidates = [c["name"] for c in CARDS if c["name"] not in existing_names]
    if not candidates:
        candidates = [c["name"] for c in CARDS]
    ai_name = random.choice(candidates)

    ai_username = f"ai_{ai_name}"
    suffix = 1
    while BokaPlayer.query.filter_by(room_id=room.id, username=ai_username).first():
        ai_username = f"ai_{ai_name}_{suffix}"
        suffix += 1

    # ★ 核心：机器人也排到最后
    max_seat = db.session.query(db.func.max(BokaPlayer.seat)).filter_by(room_id=room.id).scalar()
    next_seat = (max_seat + 1) if max_seat is not None else 0

    p = BokaPlayer(
        room_id=room.id,
        username=ai_username,
        nickname=ai_name,
        ready=True,
        seat=next_seat,
        joined_at=datetime.now(),
        status_changed_at=datetime.now(),
        is_ai=True,
    )
    db.session.add(p)
    touch_room(room)
    refresh_all_ready_since(room)
    db.session.commit()

    if room_code in BOKA_ROOM_CACHE:
        BOKA_ROOM_CACHE[room_code].append({
            "username": p.username,
            "nickname": p.nickname,
            "is_owner": False,
            "ready": True,
            "is_ai": True,
            "is_me": False,
            "id": p.id
        })

    return jsonify({"success": True})

@app.route('/boka/room/<room_code>/kick/<target_username>', methods=['POST'])
@login_required
def boka_kick(room_code, target_username):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room:
        return jsonify({"error": "房间不存在"}), 404
    if room.owner_username != current_user.username:
        return jsonify({"error": "只有房主能踢人"}), 403
    if target_username == current_user.username:
        return jsonify({"error": "不能踢自己"}), 400
    # playing 状态不能踢人
    if room.status == "playing":
        return jsonify({"error": "游戏进行中无法踢人"}), 400
    target = BokaPlayer.query.filter_by(room_id=room.id, username=target_username).first()
    if not target:
        return jsonify({"error": "该玩家不在房间"}), 404
    u = User.query.filter_by(username=target_username).first()
    if u:
        u.boka_room_id = None
    db.session.delete(target)
    touch_room(room)
    refresh_all_ready_since(room)
    db.session.commit()

    if room_code in BOKA_ROOM_CACHE:
        BOKA_ROOM_CACHE[room_code] = [
            p for p in BOKA_ROOM_CACHE[room_code] if p["username"] != target_username
        ]

    return jsonify({"success": True})

@app.route('/boka/room/<room_code>/start', methods=['POST'])
@login_required
def boka_start(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room:
        return jsonify({"error": "房间不存在"}), 404
    if room.owner_username != current_user.username:
        return jsonify({"error": "只有房主能开始"}), 403
    players = BokaPlayer.query.filter_by(room_id=room.id).order_by(BokaPlayer.seat).all()
    if len(players) < 2:
        return jsonify({"error": "至少需要 2 名玩家"}), 400
    if not all(p.ready for p in players):
        return jsonify({"error": "还有玩家未准备"}), 400

    old_games = BokaGame.query.filter_by(room_id=room.id).all()
    for og in old_games:
        BokaGamePlayer.query.filter_by(game_id=og.id).delete()
        db.session.delete(og)
    db.session.flush()
    
    class_records = ClassCollection.query.all()
    n_players = len(players)
    pool_capacity = min(len(class_records), 42)
    if pool_capacity < n_players * 3:
        return jsonify({"error": f"卡池只有 {pool_capacity} 张，{n_players} 人至少需要 {n_players * 3} 张"}), 400

    class_card_ids = [r.card_id for r in class_records]
    PRIORITY_EXTRA = ["扈三娘", "凌振", "陶宗旺", "樊瑞", "白胜", "孙二娘"]
    priority_ids = []
    for c in CARDS:
        if c["id"] <= 36 or c["name"] in PRIORITY_EXTRA:
            priority_ids.append(c["id"])
    available_priority = [cid for cid in priority_ids if cid in class_card_ids]
    available_rest = [cid for cid in class_card_ids if cid not in priority_ids]
    random.shuffle(available_priority)
    random.shuffle(available_rest)
    pool = available_priority[:42]
    if len(pool) < 42:
        need = 42 - len(pool)
        pool += available_rest[:need]

    game = BokaGame(
        room_id=room.id, round_no=0, phase="waiting",
        card_pool=json_dumps_safe([]),
        history=json_dumps_safe([]),
        created_at=datetime.now(),
        beauty_left=3,
    )
    db.session.add(game)
    db.session.flush()

    n = len(players)
    cards_per_player = min(6, len(pool) // n)
    random.shuffle(pool)
    for i, p in enumerate(players):
        start = i * cards_per_player
        end = start + cards_per_player
        hand = pool[start:end]
        gp = BokaGamePlayer(
            game_id=game.id, username=p.username,
            nickname=p.nickname or p.username,
            hand=json_dumps_safe(hand),
            ready_card=json_dumps_safe([]), locked=False,
        )
        db.session.add(gp)
        
    remaining_pool = pool[cards_per_player * n:]
    game.card_pool = json_dumps_safe(remaining_pool)
    room.status = "playing"
    room.started_at = datetime.now()
    # ... 前面的发牌逻辑 ...
    game.round_no = 1
    # ... 原本的发牌代码 ...
    game.phase = "selecting"
    game.round_started_at = datetime.now()
    
    # ★ 第一轮：让 AI 提前算好牌，但绝对不扣手牌
    ai_usernames = {p.username for p in players if p.is_ai}
    gps = BokaGamePlayer.query.filter_by(game_id=game.id).all()
    for gp in gps:
        if gp.username in ai_usernames:
            ai_cards = _boka_ai_choose_cards(game, gp)
            if ai_cards:
                gp.ready_card = json_dumps_safe(ai_cards)

    touch_room(room)
    db.session.commit()
    return jsonify({"success": True})

@app.route('/boka/room/<room_code>/dissolve', methods=['POST'])
@login_required
def boka_dissolve(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room:
        return jsonify({"error": "房间不存在"}), 404
    if room.owner_username != current_user.username:
        return jsonify({"error": "只有房主能解散"}), 403
    # playing 状态不能解散（防房主暂离后进房间页误解散）
    if room.status == "playing":
        return jsonify({"error": "游戏进行中无法解散"}), 400
    players = BokaPlayer.query.filter_by(room_id=room.id).all()
    for p in players:
        u = User.query.filter_by(username=p.username).first()
        if u:
            u.boka_room_id = None
    games = BokaGame.query.filter_by(room_id=room.id).all()
    for g in games:
        BokaGamePlayer.query.filter_by(game_id=g.id).delete()
        db.session.delete(g)
    BokaPlayer.query.filter_by(room_id=room.id).delete()
    db.session.delete(room)
    BOKA_ROOM_CACHE.pop(room_code, None)
    db.session.commit()
    return jsonify({"success": True})

@app.route('/boka/room/<room_code>/leave', methods=['POST'])
@login_required
def boka_leave(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room:
        return jsonify({"error": "房间不存在"}), 404
    me = BokaPlayer.query.filter_by(room_id=room.id, username=current_user.username).first()
    if not me:
        return jsonify({"error": "你不在房间"}), 400
    
    me.status_changed_at = datetime.now()
    db.session.commit()
    return jsonify({"success": True})

@app.route('/boka/room/<room_code>/leave_room', methods=['POST'])
@login_required
def boka_leave_room(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room:
        return jsonify({"error": "房间不存在"}), 404

    me = BokaPlayer.query.filter_by(room_id=room.id, username=current_user.username).first()
    if not me:
        return jsonify({"error": "你不在房间"}), 400

    # 1. 如果是房主，转移房主
    if room.owner_username == current_user.username:
        # 优先转移给除自己外的第一个真人
        next_owner = BokaPlayer.query.filter(BokaPlayer.room_id == room.id, BokaPlayer.username != current_user.username, BokaPlayer.is_ai == False).order_by(BokaPlayer.seat).first()
        if next_owner:
            room.owner_username = next_owner.username
        else:
            # 如果没有其他真人了，直接解散房间
            games = BokaGame.query.filter_by(room_id=room.id).all()
            for g in games:
                BokaGamePlayer.query.filter_by(game_id=g.id).delete()
                db.session.delete(g)
            BokaPlayer.query.filter_by(room_id=room.id).delete()
            db.session.delete(room)
            BOKA_ROOM_CACHE.pop(room_code, None)
            current_user.boka_room_id = None
            db.session.commit()
            return jsonify({"success": True})

    # 2. 删除该玩家
    current_user.boka_room_id = None
    db.session.delete(me)
    
    # 清理缓存
    if room_code in BOKA_ROOM_CACHE:
        BOKA_ROOM_CACHE[room_code] = [p for p in BOKA_ROOM_CACHE[room_code] if p["username"] != current_user.username]
    db.session.commit()

    # ★ 核心修复：判断我走后，房间里是否还有真人？如果全是 AI 或空房，直接销毁！
    remain_real = BokaPlayer.query.filter_by(room_id=room.id, is_ai=False).count()
    if remain_real == 0:
        games = BokaGame.query.filter_by(room_id=room.id).all()
        for g in games:
            BokaGamePlayer.query.filter_by(game_id=g.id).delete()
            db.session.delete(g)
        BokaPlayer.query.filter_by(room_id=room.id).delete()
        db.session.delete(room)
        BOKA_ROOM_CACHE.pop(room_code, None)
        db.session.commit()

    return jsonify({"success": True})

@app.route('/boka/room/<room_code>/quit', methods=['POST'])
@login_required
def boka_quit(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room: return jsonify({"error": "房间不存在"}), 404

    spectate_target = request.args.get('spectate')
    game = BokaGame.query.filter_by(room_id=room.id).order_by(BokaGame.id.desc()).first()
    
    if spectate_target and game:
        is_seated = BokaGamePlayer.query.filter_by(game_id=game.id, username=current_user.username).first()
        if is_seated:
            return jsonify({"success": True, "action": "return_to_battle"})
        else:
            return jsonify({"success": True, "action": "return_to_room"})

    # 下面是非观战者的正常退出逻辑
    if room.status == "playing":
        if game and not game.finished_at:
            me_gp = BokaGamePlayer.query.filter_by(game_id=game.id, username=current_user.username).first()
            is_out = me_gp and (me_gp.surrendered or len(json_loads_safe(me_gp.hand)) == 0)
            if not is_out:
                return jsonify({"error": "游戏进行中无法退出，请先弃卡"}), 400

    if room.status == "finished":
        room.status = "waiting"
        BokaPlayer.query.filter_by(room_id=room.id, is_ai=False).update({"ready": False})
        if game:
            BokaGamePlayer.query.filter_by(game_id=game.id).delete()
            db.session.delete(game)
        BOKA_ROOM_CACHE.pop(room_code, None)
        db.session.commit()
        return jsonify({"success": True, "action": "return_to_lobby"})

    me = BokaPlayer.query.filter_by(room_id=room.id, username=current_user.username).first()
    if not me: return jsonify({"error": "你不在房间"}), 400

    is_owner = (room.owner_username == current_user.username)
    if is_owner:
        # 优先转移给剩下的真人
        next_owner = BokaPlayer.query.filter(BokaPlayer.room_id == room.id, BokaPlayer.username != current_user.username, BokaPlayer.is_ai == False).order_by(BokaPlayer.seat).first()
        if next_owner:
            room.owner_username = next_owner.username
        else:
            # 没有真人了，直接解散
            players = BokaPlayer.query.filter_by(room_id=room.id).all()
            for p in players:
                u = User.query.filter_by(username=p.username).first()
                if u: u.boka_room_id = None
            games = BokaGame.query.filter_by(room_id=room.id).all()
            for g in games:
                BokaGamePlayer.query.filter_by(game_id=g.id).delete()
                db.session.delete(g)
            BokaPlayer.query.filter_by(room_id=room.id).delete()
            db.session.delete(room)
            db.session.commit()
            return jsonify({"success": True, "action": "return_to_lobby"})

    current_user.boka_room_id = None
    db.session.delete(me)
    if room_code in BOKA_ROOM_CACHE:
        BOKA_ROOM_CACHE[room_code] = [p for p in BOKA_ROOM_CACHE[room_code] if p["username"] != current_user.username]
    db.session.commit()

    # ★ 核心修复：再次检查，如果走后没真人了，直接销毁房间！
    remain_real = BokaPlayer.query.filter_by(room_id=room.id, is_ai=False).count()
    if remain_real == 0:
        games = BokaGame.query.filter_by(room_id=room.id).all()
        for g in games:
            BokaGamePlayer.query.filter_by(game_id=g.id).delete()
            db.session.delete(g)
        BokaPlayer.query.filter_by(room_id=room.id).delete()
        db.session.delete(room)
        BOKA_ROOM_CACHE.pop(room_code, None)
        db.session.commit()

    return jsonify({"success": True, "action": "return_to_lobby"})

# ========== 战斗页 ==========
# ========== 搏卡战斗核心 ==========
HANDSOME_NAMES = {"林冲", "柴进", "燕青", "花荣", "徐宁"}
BOMB_NAMES = {"白胜", "孙二娘"}
BEAUTY_NAME = "扈三娘"
SONGJIANG_NAME = "宋江"

def _is_combo_with_special(cards, special_tag):
    if len(cards) < 2:
        return False
    atk, dfn, combo_name = calc_combo_stats(cards)
    if combo_name is None:
        return False
    for combo in COMBOS:
        if combo["name"] == combo_name and combo.get("special") == special_tag:
            return True
    return False

def _boka_ai_choose_cards(game, gp):
    """搏卡 AI 出牌。"""
    hand_ids = json_loads_safe(gp.hand)
    if not hand_ids:
        return None

    is_atk_round = (game.round_no % 2 == 1)

    hand = []
    for cid in hand_ids:
        base = CARD_BY_ID.get(cid)
        if not base:
            continue
        hand.append({
            "id": cid, "name": base["name"], "level": 1,
            "atk": base["atk"], "def": base["def"],
        })
    if not hand:
        return None

    hand_by_name = {}
    for c in hand:
        hand_by_name.setdefault(c["name"], []).append(c)

    songjiang = hand_by_name.get("宋江", [])
    songjiang_card = songjiang[0] if songjiang else None
    pool = json_loads_safe(game.card_pool)
    
    if songjiang_card and pool:
        pool_powers = []  # ★ 核心修复：这里必须有初始化
        for entry in pool:
            pid = entry.get("id") if isinstance(entry, dict) else entry
            pbase = CARD_BY_ID.get(pid)
            if pbase:
                base_power = pbase["atk"] + pbase["def"]
                if pbase["name"] == "扈三娘":
                    pool_powers.append(base_power + 40)
                elif pbase["name"] == "白胜":
                    pool_powers.append(base_power + 90)
                elif pbase["name"] == "孙二娘":
                    pool_powers.append(base_power + 78)
                else:
                    pool_powers.append(base_power)
        if pool_powers:
            avg_power = sum(pool_powers) / len(pool_powers)
            sj_power = songjiang_card["atk"] + songjiang_card["def"]
            
            if avg_power > sj_power:
                idx = random.randrange(len(pool))
                picked = pool.pop(idx)
                picked_id = picked["id"] if isinstance(picked, dict) else picked
                
                pool.append({"id": songjiang_card["id"], "level": 1})
                
                new_hand_ids = [cid for cid in hand_ids if cid != songjiang_card["id"]]
                new_hand_ids.append(picked_id)
                
                gp.hand = json_dumps_safe(new_hand_ids)
                game.card_pool = json_dumps_safe(pool)

                # ★ 核心新增：往 history 里塞一条抽卡记录（不带牌名，保持盲抽）
                history = json_loads_safe(game.history)
                history.append({
                    "round": game.round_no,
                    "dim": "draw",
                    "username": gp.username
                })
                game.history = json_dumps_safe(history)
                
                db.session.commit()
                return _boka_ai_choose_cards(game, gp)

    used_ids = set()
    packages = []

    def try_combo(names):
        if not all(n in hand_by_name for n in names):
            return None
        picked = []
        for n in names:
            for c in hand_by_name[n]:
                if c["id"] not in used_ids:
                    picked.append(c)
                    break
            else:
                return None
        return picked

    def consume(cards):
        for c in cards:
            used_ids.add(c["id"])

    for names in [
        ["关胜", "林冲", "秦明", "呼延灼", "董平"],
        ["阮小二", "阮小五", "阮小七"],
        ["花荣", "徐宁"],
        ["张顺", "李逵"],
        ["解珍", "解宝"],
    ]:
        combo = try_combo(names)
        if combo:
            consume(combo)
            packages.append({"type": "combo", "cards": combo})

    bahu_members = ["花荣", "徐宁", "杨志", "索超", "张清", "朱仝", "史进", "穆弘"]
    bahu_available = [hand_by_name[n][0] for n in bahu_members
                      if n in hand_by_name and hand_by_name[n][0]["id"] not in used_ids]
    if len(bahu_available) >= 8:
        consume(bahu_available)
        packages.append({"type": "combo", "cards": bahu_available})

    for pair in [["阮小二", "阮小五"], ["阮小二", "阮小七"], ["阮小五", "阮小七"], ["张横", "张顺"]]:
        combo = try_combo(pair)
        if combo:
            consume(combo)
            packages.append({"type": "combo", "cards": combo})
            break

    wu = hand_by_name.get("吴用", [])
    if wu and wu[0]["id"] not in used_ids:
        wu_card = wu[0]
        candidates = [c for c in hand
                      if c["id"] not in used_ids
                      and c["name"] != "吴用"
                      and c["name"] not in ("扈三娘", "白胜", "孙二娘")]
        if candidates:
            lowest = min(candidates, key=lambda c: c["atk"] + c["def"])
            combo = [wu_card, lowest]
            consume(combo)
            packages.append({"type": "combo", "cards": combo})

    FUNCTIONAL_NAMES = {"白胜", "孙二娘", "扈三娘"}
    for c in hand:
        if c["id"] in used_ids:
            continue
        if c["name"] in FUNCTIONAL_NAMES:
            packages.append({"type": "func", "cards": [c]})
        else:
            packages.append({"type": "single", "cards": [c]})

    def package_stats(pkg):
        cards = pkg["cards"]
        if len(cards) == 1:
            return cards[0]["atk"], cards[0]["def"]
        combo_cards = []
        for c in cards:
            base = CARD_BY_ID.get(c["id"])
            if base:
                combo_cards.append({**base, "level": 1})
        atk, dfn, _ = calc_combo_stats(combo_cards)
        if atk is None or dfn is None:
            atk = sum(c["atk"] for c in cards)
            dfn = sum(c["def"] for c in cards)
        return atk, dfn

    for pkg in packages:
        pkg["atk"], pkg["def"] = package_stats(pkg)

    TOP_COMBOS = {"五虎将", "八虎骑", "水军三兄弟"}
    atk_pkgs, def_pkgs, func_pkgs = [], [], []
    for pkg in packages:
        if pkg["type"] == "func":
            func_pkgs.append(pkg)
            continue
        names = [c["name"] for c in pkg["cards"]]
        combo_name = None
        if len(pkg["cards"]) > 1:
            _, _, combo_name = calc_combo_stats(pkg["cards"])
        diff = pkg["atk"] - pkg["def"]
        is_single_linchong = (len(pkg["cards"]) == 1 and names[0] == "林冲")

        # 比攻轮候选
        if combo_name in TOP_COMBOS or is_single_linchong or diff >= 43:
            atk_pkgs.append(pkg)
        # 比防轮候选（单张林冲不进）
        if combo_name in TOP_COMBOS or (not is_single_linchong and diff <= 47):
            def_pkgs.append(pkg)

    if is_atk_round:
        candidates = atk_pkgs + func_pkgs
        fallback_key = "def"
    else:
        candidates = def_pkgs + func_pkgs
        fallback_key = "atk"

    if candidates:
        chosen = random.choice(candidates)
    else:
        all_pkgs = atk_pkgs + def_pkgs
        if not all_pkgs:
            return [hand[0]["id"]]
        all_pkgs.sort(key=lambda p: p[fallback_key])
        chosen = all_pkgs[0]

    return [c["id"] for c in chosen["cards"]]

def _classify_play(cards):
    names = [c["name"] for c in cards]
    if not names:
        return {"kind": "empty"}

    if len(cards) >= 2:
        _, _, combo_name = calc_combo_stats(cards)
        if combo_name in ("五虎将", "八虎骑"):
            return {"kind": "top_combo", "combo_name": combo_name, "cards": cards}
        if combo_name == "双炸":
            return {"kind": "double_bomb", "cards": cards}
        if combo_name in ("风流威猛", "水军三兄弟"):
            return {"kind": "eat_combo", "combo_name": combo_name, "cards": cards}

    if any(n in ("白胜", "孙二娘") for n in names):
        return {"kind": "single_bomb", "cards": cards}

    if "扈三娘" in names:
        return {"kind": "beauty", "cards": cards}

    if len(cards) >= 2:
        _, _, combo_name = calc_combo_stats(cards)
        if combo_name:
            return {"kind": "combo", "combo_name": combo_name, "cards": cards}

    return {"kind": "single", "cards": cards}

def resolve_boka_round(game):
    if game.round_resolved:
        return

    gps = BokaGamePlayer.query.filter_by(game_id=game.id).all()
    gps_by_username = {g.username: g for g in gps}
    is_atk_round = (game.round_no % 2 == 1)
    dim = "atk" if is_atk_round else "def"
    other_dim = "def" if is_atk_round else "atk"

    usernames = [g.username for g in gps]
    users_list = User.query.filter(User.username.in_(usernames)).all()
    users_map = {u.username: u for u in users_list}

    played = []
    for g in gps:
        card_ids = json_loads_safe(g.ready_card)
        if not card_ids:
            continue
        cards_raw = []
        for cid in card_ids:
            base = CARD_BY_ID.get(cid)
            if not base:
                continue
            level = 1
            coll_user = users_map.get(g.username)
            if coll_user:
                user_coll = coll_user.get_collection() if hasattr(coll_user, "get_collection") else {}
                entry = user_coll.get(str(cid))
                if entry:
                    level = entry.get("level", 1)
            card = dict(base)
            card["level"] = level
            cards_raw.append(card)
        if not cards_raw:
            continue

        play = _classify_play(cards_raw)
        if len(cards_raw) == 1:
            a, d = card_with_level(cards_raw[0], cards_raw[0]["level"])
            value = a if is_atk_round else d
            other = d if is_atk_round else a
        else:
            atk, dfn, combo_name = calc_combo_stats(cards_raw)
            if atk is None:
                continue
            value = atk if is_atk_round else dfn
            other = dfn if is_atk_round else atk

        played.append({
            "username": g.username,
            "cards": cards_raw,
            "card_ids": card_ids,
            "value": value,
            "other": other,
            "kind": play["kind"],
            "combo_name": play.get("combo_name"),
        })

    if not played:
        return

    round_record = {"round": game.round_no, "dim": dim, "played": [], "winners": []}
    pool = json_loads_safe(game.card_pool)
    winners = []
    
    def distribute_cards(loser_packages, winner_names, to_pool=False):
        if not winner_names: return
        all_cards = []
        for p in loser_packages:
            all_cards.extend(p["cards"])
        
        if to_pool:
            for c in all_cards: pool.append({"id": c["id"], "level": c.get("level", 1)})
            return

        if not all_cards: return
        random.shuffle(all_cards)
        buckets = {w: [] for w in winner_names}
        for i, c in enumerate(all_cards):
            w = winner_names[i % len(winner_names)]
            buckets[w].append(c)

        for w, cards in buckets.items():
            g_w = gps_by_username.get(w)
            if g_w:
                hand = json_loads_safe(g_w.hand)
                for c in cards: hand.append(c["id"])
                g_w.hand = json_dumps_safe(hand)

    top_players = [p for p in played if p["kind"] == "top_combo"]
    eat_players = [p for p in played if p["kind"] == "eat_combo"]
    double_bomb = [p for p in played if p["kind"] == "double_bomb"]
    single_bomb = [p for p in played if p["kind"] == "single_bomb"]
    beauty_players = [p for p in played if p["kind"] == "beauty"]

    if top_players:
        winners = [p["username"] for p in top_players]
        losers = [p for p in played if p not in top_players]
        for p in top_players:
            for c in p["cards"]: pool.append({"id": c["id"], "level": c.get("level", 1)})
        distribute_cards(losers, winners)
        
        stolen_cards = []
        for p in losers:
            g_l = gps_by_username.get(p["username"])
            if g_l:
                l_hand = json_loads_safe(g_l.hand)
                if l_hand:
                    stolen = random.choice(l_hand)
                    l_hand.remove(stolen)
                    g_l.hand = json_dumps_safe(l_hand)
                    stolen_cards.append(CARD_BY_ID.get(stolen))
        distribute_cards([{"cards": stolen_cards}], winners)

    elif eat_players:
        winners = [p["username"] for p in eat_players]
        losers = [p for p in played if p not in eat_players]
        for p in eat_players:
            for c in p["cards"]: pool.append({"id": c["id"], "level": c.get("level", 1)})
        distribute_cards(losers, winners)

    elif double_bomb or single_bomb:
        for p in played:
            for c in p["cards"]: pool.append({"id": c["id"], "level": c.get("level", 1)})
        winners = []

    elif beauty_players:
        beauty_p = random.choice(beauty_players)
        winners = [beauty_p["username"]]
        HANDSOME_NAMES = {"林冲", "柴进", "燕青", "花荣", "徐宁"}
        all_cards = [(p["username"], c) for p in played for c in p["cards"]]
        handsome_cards = [(u, c) for u, c in all_cards if c["name"] in HANDSOME_NAMES]
        non_handsome = [(u, c) for u, c in all_cards if c["name"] not in HANDSOME_NAMES and c["name"] != "扈三娘"]
        
        for u, c in handsome_cards: pool.append({"id": c["id"], "level": c.get("level", 1)})
        distribute_cards([{"cards": [c for u, c in non_handsome]}], winners)

        beauty_left = game.beauty_left if game.beauty_left is not None else 3
        beauty_card = next(c for c in beauty_p["cards"] if c["name"] == "扈三娘")
        if beauty_left <= 1: pool.append({"id": beauty_card["id"], "level": 1})
        else: distribute_cards([{"cards": [beauty_card]}], winners)
        if beauty_left > 1: game.beauty_left = beauty_left - 1

    else:
        best = max(played, key=lambda x: (x["value"], x["other"]))
        top = [p for p in played if p["value"] == best["value"] and p["other"] == best["other"]]
        winners = [p["username"] for p in top]
        losers = [p for p in played if p not in top]
        for p in top:
            for c in p["cards"]: pool.append({"id": c["id"], "level": c.get("level", 1)})
        distribute_cards(losers, winners)

    game.card_pool = json_dumps_safe(pool)
    round_record["winners"] = winners
    game.winner_username = winners[0] if len(winners) == 1 else None

    SPECIAL_NAMES = {"五虎将", "八虎骑", "水军三兄弟", "风流威猛", "双炸", "炸弹", "美女"}
    for p in played:
        cards = p["cards"]
        if len(cards) == 1:
            c = cards[0]
            rec = dict(c)
            if c["name"] in ("扈三娘", "白胜", "孙二娘"): rec["no_stats"] = True
            result = "win" if p["username"] in winners else "lose"
        else:
            _, _, combo_name = calc_combo_stats(cards)
            name = combo_name or "组合"
            rec = {
                "name": name, "level": 1,
                "atk": p["value"] if dim == "atk" else p["other"],
                "def": p["value"] if dim == "def" else p["other"],
                "is_combo": True, "cards": cards,
            }
            if name in SPECIAL_NAMES: rec["no_stats"] = True
            result = "win" if p["username"] in winners else "lose"
        round_record["played"].append({"username": p["username"], "card": rec, "result": result})
    
    history = json_loads_safe(game.history)
    history.append(round_record)
    game.history = json_dumps_safe(history)

    alive_now = [g for g in gps if len(json_loads_safe(g.hand)) > 0 and not g.surrendered]
    alive_count_now = len(alive_now)
    for g in gps:
        if len(json_loads_safe(g.hand)) == 0 and g.finished_order is None and not g.surrendered:
            max_order = db.session.query(db.func.max(BokaGamePlayer.finished_order)).filter_by(game_id=game.id).scalar() or 0
            g.finished_order = max_order + 1
            if g.rank is None:
                g.rank = alive_count_now + 1

    alive = [g for g in gps if len(json_loads_safe(g.hand)) > 0 and not g.surrendered]
    alive_real = [g for g in alive if not g.username.startswith("ai_")]
    snapshot = {g.username: len(json_loads_safe(g.hand)) for g in gps}
    game.hand_count_snapshot = json_dumps_safe(snapshot)

    game.round_resolved = True
    if len(alive) <= 1 or len(alive_real) == 0:
        finish_boka_game(game, alive)

    db.session.commit()

def _finalize_round(game, gps, pool, round_record):
    for g in gps:
        hand = json_loads_safe(g.hand)
        if len(hand) == 0 and g.finished_order is None and not g.surrendered:
            max_order = db.session.query(db.func.max(BokaGamePlayer.finished_order)).filter_by(game_id=game.id).scalar() or 0
            g.finished_order = max_order + 1

    alive = [g for g in gps if len(json_loads_safe(g.hand)) > 0 and not g.surrendered]
    game.card_pool = json_dumps_safe(pool)
    history = json_loads_safe(game.history)
    history.append(round_record)
    game.history = json_dumps_safe(history)

    if len(alive) <= 1:
        finish_boka_game(game, alive)
    else:
        game.phase = "revealing"
        game.revealed_at = datetime.now()
    db.session.commit()

def finish_boka_game(game, alive):
    gps = BokaGamePlayer.query.filter_by(game_id=game.id).all()
    n = len(gps)

    survivors = [g for g in gps if g.username in [a.username for a in alive]]
    finished = [g for g in gps if g.finished_order is not None]
    surrendered = [g for g in gps if g.surrendered]

    for g in finished:
        if g.rank is None:
            g.rank = n - (g.finished_order or 1) + 1
    for g in surrendered:
        if g.rank is None:
            g.rank = g.surrendered_rank or n
    for g in survivors:
        if g.rank is None and not g.surrendered and g.finished_order is None:
            g.rank = 1

    groups = {}
    for g in gps:
        r = int(g.rank or n)
        groups.setdefault(r, []).append(g)
    sorted_ranks = sorted(groups.keys())

    for r_start in sorted_ranks:
        group = groups[r_start]
        k = len(group)
        r_end = min(n, r_start + k - 1)
        for g in group:
            g.rank = r_start
            if g.username.startswith("ai_"):
                g.score_change = 0
                continue
            u = User.query.filter_by(username=g.username).first()
            if not u:
                continue

            other_scores = []
            for other_g in gps:
                if other_g.username == g.username:
                    continue
                other_u = User.query.filter_by(username=other_g.username).first()
                other_scores.append((other_u.score or 0) if other_u else 0)
            avg_score = sum(other_scores) / len(other_scores) if other_scores else 0

            old_score = u.score or 0
            total_change = 0
            for rr in range(r_start, r_end + 1):
                total_change += calc_boka_score_change(old_score, rr, n, avg_score)
            change = round(total_change / k)

            new_score = old_score + change
            if u.max_score is None:
                u.max_score = 0
            floor = min((u.max_score // 1000) * 1000, BOKA_AIR_WALL_CAP)
            if new_score < floor:
                new_score = floor
            if new_score < 0:
                new_score = 0
            if new_score > u.max_score:
                u.max_score = new_score

            g.score_change = new_score - old_score
            u.score = new_score

            rec = BokaGameRecord(
                username=g.username, game_id=game.id, room_code=None,
                rank=g.rank, player_count=n,
                score_before=old_score, score_change=g.score_change,
                score_after=new_score, played_at=datetime.now(),
            )
            db.session.add(rec)

    game.finished_at = datetime.now()
    room = BokaRoom.query.get(game.room_id)
    if room:
        room.status = "finished"
    db.session.commit()

def calc_boka_score_change(my_score, rank, total_players, avg_score):
    base_table = {
        2:  [25, -25],
        3:  [45, 0, -45],
        4:  [60, 15, -15, -60],
        5:  [75, 30, 0, -30, -75],
        6:  [85, 40, 10, -10, -40, -85],
        7:  [95, 50, 20, 0, -20, -50, -95],
        8:  [100, 60, 30, 10, -10, -30, -60, -100],
        9:  [105, 65, 35, 15, 0, -15, -35, -65, -105],
        10: [110, 70, 40, 20, 5, -5, -20, -40, -70, -110],
        11: [115, 75, 45, 25, 10, 0, -10, -25, -45, -75, -115],
        12: [120, 80, 50, 30, 15, 5, -5, -15, -30, -50, -80, -120],
        13: [125, 85, 55, 35, 20, 10, 0, -10, -20, -35, -55, -85, -125],
        14: [130, 90, 60, 40, 25, 15, 5, -5, -15, -25, -40, -60, -90, -130],
    }
    n = max(2, min(14, total_players))
    row = base_table.get(n, base_table[14])
    if rank < 1:
        rank = 1
    if rank > n:
        rank = n
    base = row[rank - 1]
    coef = 1 + 0.5 * math.log((avg_score + 1000) / (my_score + 1000))
    coef = max(0.5, min(3.0, coef))
    if base >= 0:
        return int(base * coef)
    else:
        return -int(-base / coef)
        
def calc_boka_layout(n, my_username, players):
    """PC 端布局：对手尽量在顶部，超出的在两侧"""
    others = [p for p in players if p.username != my_username]
    m = len(others)

    result = {my_username: {"side": "bottom", "index": 0}}

    if m <= 5:
        # 1-5 对手（2-6 人局）→ 全在顶部
        for i, p in enumerate(others):
            result[p.username] = {"side": "top", "index": i}
    elif m == 6:
        # 6 对手（7人局）→ 4 top + 1 left + 1 right
        for i in range(4):
            result[others[i].username] = {"side": "top", "index": i}
        result[others[4].username] = {"side": "left", "index": 0}
        result[others[5].username] = {"side": "right", "index": 0}
    else:
        # 7+ 对手 → 5 top + 剩余左右平分
        for i in range(5):
            result[others[i].username] = {"side": "top", "index": i}
        remaining = others[5:]
        left_count = (len(remaining) + 1) // 2
        right_count = len(remaining) - left_count
        for i in range(left_count):
            result[remaining[i].username] = {"side": "left", "index": i}
        for i in range(right_count):
            result[remaining[left_count + i].username] = {"side": "right", "index": i}

    return result
    
@app.route('/boka/room/<room_code>/battle')
@login_required
def boka_battle(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room:
        return redirect(url_for('boka'))
    game = BokaGame.query.filter_by(room_id=room.id).order_by(BokaGame.id.desc()).first()
    if not game:
        return redirect(url_for('boka_room', room_code=room_code))
    
    gps = BokaGamePlayer.query.filter_by(game_id=game.id).all()
    
    spectate_target = request.args.get('spectate')
    is_spectator = False
    
    # 先找我自己在不在局里
    me = next((g for g in gps if g.username == current_user.username), None)
    
    if spectate_target:
        # ★ 核心防御：如果我自己在局里，且手牌大于0（正在搏卡中），绝对不许看别人！
        if me and len(json_loads_safe(me.hand)) > 0:
            # 强行重定向回自己的战斗视角（去掉 spectate 参数）
            return redirect(url_for('boka_battle', room_code=room_code))
            
        # 如果我不在局里（None）或者已经被淘汰（手牌为0），才能去看别人
        target_gp = next((g for g in gps if g.username == spectate_target), None)
        if target_gp:
            is_spectator = True
            me = target_gp # 把被观战者当成“我”来渲染
    elif not me:
        # 没带观战参数，且我不在局里，踢回房间页
        return redirect(url_for('boka_room', room_code=room_code))
        
    # ================= ★ 核心修复：座位顺序重排 =================
    # 1. 先找出当前视角（我 或 被观战者）在 gps 列表里的位置
    me_idx = -1
    for i, g in enumerate(gps):
        if g.username == me.username:
            me_idx = i
            break

    # 2. 生成按照“下家开始”的新列表
    ordered_gps = []
    n = len(gps)
    if me_idx != -1:
        for i in range(1, n):
            idx = (me_idx + i) % n
            ordered_gps.append(gps[idx])
        ordered_gps.append(gps[me_idx])
    else:
        ordered_gps = gps

    # 3. 用排好序的列表重新生成 layout 和 players_view
    layout = calc_boka_layout(len(gps), me.username, ordered_gps)
    
    my_hand_ids = json_loads_safe(me.hand) if me else []
    my_hand = [CARD_BY_ID.get(cid) for cid in my_hand_ids if CARD_BY_ID.get(cid)]
    
    players_view = []
    for g in ordered_gps:
        players_view.append({
            "username": g.username, "nickname": g.nickname,
            "is_me": g.username == me.username, 
            "hand_count": len(json_loads_safe(g.hand)),
            "locked": g.locked,
        })
    # ==============================================================
        
    round_phase = "比攻" if game.round_no % 2 == 1 else "比防"
    pool_count = len(json_loads_safe(game.card_pool))
    
    display_nickname = me.nickname or me.username
    display_username = me.username

    spectator_return_mode = "lobby"
    my_room_code = ""
    if is_spectator:
        spectator_from = request.args.get('from', '')
        if spectator_from == 'battle':
            spectator_return_mode = "battle"
        elif spectator_from == 'room':
            spectator_return_mode = "room"
            if current_user.boka_room_id:
                my_room = BokaRoom.query.get(current_user.boka_room_id)
                if my_room:
                    my_room_code = my_room.room_code
        elif spectator_from == 'lobby':
            spectator_return_mode = "lobby"
        else:
            seated_gp = BokaGamePlayer.query.filter_by(game_id=game.id, username=current_user.username).first()
            if seated_gp:
                spectator_return_mode = "battle"
            elif current_user.boka_room_id:
                my_room = BokaRoom.query.get(current_user.boka_room_id)
                if my_room:
                    spectator_return_mode = "room"
                    my_room_code = my_room.room_code
    
    return render_template('boka_battle.html',
                           room_code=room_code, room_id=room.id, game_id=game.id,
                           round_no=game.round_no, round_phase=round_phase,
                           phase=game.phase, players=players_view,
                           layout=layout, my_hand=my_hand,
                           pool_count=pool_count,
                           my_ready=json_loads_safe(me.ready_card) if me else [],
                           is_spectator=is_spectator, 
                           spectate_target=spectate_target or me.username,
                           spectator_return_mode=spectator_return_mode,
                           my_room_code=my_room_code,
                           view_username=display_username,
                           view_nickname=display_nickname)
    
@app.route('/boka/room/<room_code>/validate_combo', methods=['POST'])
@login_required
def boka_validate_combo(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room:
        return jsonify({"error": "房间不存在"}), 404
    card_ids = request.json.get('card_ids', [])
    if not isinstance(card_ids, list):
        return jsonify({"error": "参数错误"}), 400
    if len(card_ids) == 0:
        return jsonify({"valid": False, "reason": "至少出 1 张"})
    cards = [CARD_BY_ID.get(cid) for cid in card_ids if CARD_BY_ID.get(cid)]
    if len(cards) != len(card_ids):
        return jsonify({"valid": False, "reason": "卡不存在"})
    if len(cards) == 1:
        return jsonify({"valid": True, "type": "single"})
    atk, dfn, combo_name = calc_combo_stats(cards)
    if atk is None:
        return jsonify({"valid": False, "reason": "不是有效组合"})
    return jsonify({"valid": True, "type": "combo", "name": combo_name, "atk": atk, "def": dfn})

@app.route('/boka/room/<room_code>/play', methods=['POST'])
@login_required
def boka_play(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room: return jsonify({"error": "房间不存在"}), 404
    game = BokaGame.query.filter_by(room_id=room.id).order_by(BokaGame.id.desc()).first()
    if not game or game.phase not in ("selecting",): return jsonify({"error": "当前不可出牌"}), 400
    me = BokaGamePlayer.query.filter_by(game_id=game.id, username=current_user.username).first()
    if not me: return jsonify({"error": "你不在本局"}), 403
    if me.locked: return jsonify({"error": "你已经锁定"}), 400
        
    card_ids = request.json.get('card_ids', [])
    if not isinstance(card_ids, list) or len(card_ids) < 1: return jsonify({"error": "至少出 1 张"}), 400
        
    my_hand = json_loads_safe(me.hand)
    for cid in card_ids:
        if cid not in my_hand: return jsonify({"error": f"卡 {cid} 不在手牌"}), 400

    # 多卡组合校验
    if len(card_ids) > 1:
        cards_tmp = [CARD_BY_ID.get(cid) for cid in card_ids if CARD_BY_ID.get(cid)]
        if len(cards_tmp) != len(card_ids):
            return jsonify({"error": "卡不存在"}), 400
        atk, dfn, combo_name = calc_combo_stats(cards_tmp)
        if atk is None and combo_name != "双炸":
            return jsonify({"error": "无效的组合"}), 400
            
    # 1. 真人扣手牌并锁定
    me.hand = json_dumps_safe([cid for cid in my_hand if cid not in card_ids])
    me.ready_card = json_dumps_safe(card_ids)
    me.locked = True
    touch_room(room)
    db.session.commit()

    # 2. 统计
    bp_list = BokaPlayer.query.filter_by(room_id=room.id).all()
    real_usernames = {bp.username for bp in bp_list if not bp.is_ai}
    ai_usernames = {bp.username for bp in bp_list if bp.is_ai}
    all_players = BokaGamePlayer.query.filter_by(game_id=game.id).all()
    locked_real_count = sum(1 for p in all_players if p.locked and p.username in real_usernames)

    # 3. 所有真人都出了：瞬间扣除 AI 手牌并记录时点 0
    if locked_real_count == len(real_usernames):
        if not game.round_resolved and game.phase != "revealing":
            for gp in all_players:
                if gp.username in ai_usernames and not gp.locked:
                    ai_cards = json_loads_safe(gp.ready_card)
                    if ai_cards:
                        gp_hand = json_loads_safe(gp.hand)
                        gp.hand = json_dumps_safe([cid for cid in gp_hand if cid not in ai_cards])
                        gp.locked = True
            
            game.phase = "revealing"
            game.revealed_at = datetime.now()
            db.session.commit()

    return jsonify({"success": True})

@app.route('/boka/room/<room_code>/songjiang_draw', methods=['POST'])
@login_required
def boka_songjiang_draw(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room:
        return jsonify({"error": "房间不存在"}), 404
    game = BokaGame.query.filter_by(room_id=room.id).order_by(BokaGame.id.desc()).first()
    if not game or game.phase not in ("selecting",):
        return jsonify({"error": "当前不可操作"}), 400
    me = BokaGamePlayer.query.filter_by(game_id=game.id, username=current_user.username).first()
    if not me:
        return jsonify({"error": "你不在本局"}), 403
    if me.locked:
        return jsonify({"error": "你已经锁定"}), 400

    pool = json_loads_safe(game.card_pool)
    if not pool:
        return jsonify({"error": "卡袋为空"}), 400

    my_hand = json_loads_safe(me.hand)
    songjiang_id = None
    for cid in my_hand:
        base = CARD_BY_ID.get(cid)
        if base and base["name"] == "宋江":
            songjiang_id = cid
            break
    if songjiang_id is None:
        return jsonify({"error": "手牌中没有宋江"}), 400

    idx = random.randrange(len(pool))
    picked = pool.pop(idx)
    if isinstance(picked, dict):
        picked_id = picked["id"]; picked_level = picked.get("level", 1)
    else:
        picked_id = picked; picked_level = 1

    my_hand.append(picked_id)
    pool.append({"id": songjiang_id, "level": 1})
    my_hand = [c for c in my_hand if c != songjiang_id]

    me.hand = json_dumps_safe(my_hand)

    # ★ 新增：抽卡后宋江已不在手牌，清掉 ready_card 里的宋江
    # 防止玩家先选了宋江再点抽卡，ready_card 里残留一个已不存在的卡 id
    ready = json_loads_safe(me.ready_card)
    ready = [cid for cid in ready if cid != songjiang_id]
    me.ready_card = json_dumps_safe(ready)

    game.card_pool = json_dumps_safe(pool)

    # 记录抽卡历史
    history = json_loads_safe(game.history)
    history.append({
        "round": game.round_no,
        "dim": "draw",
        "username": current_user.username
    })
    game.history = json_dumps_safe(history)

    touch_room(room)
    db.session.commit()
    return jsonify({"success": True, "picked_id": picked_id, "picked_level": picked_level})

@app.route('/boka/room/<room_code>/battle_state')
@login_required
def boka_battle_state(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room: return jsonify({"error": "房间不存在"}), 404
    game = BokaGame.query.filter_by(room_id=room.id).order_by(BokaGame.id.desc()).first()
    if not game: return jsonify({"error": "无对局"}), 404
    gps = BokaGamePlayer.query.filter_by(game_id=game.id).all()
    
    spectate_target = request.args.get('spectate')
    me = next((g for g in gps if g.username == current_user.username), None)
    
    if spectate_target:
        target_gp = next((g for g in gps if g.username == spectate_target), None)
        if target_gp:
            me = target_gp

    if not me: 
        return jsonify({"error": "你不在本局"}), 403

    elapsed_since_reveal = -1
    snapshot = json_loads_safe(game.hand_count_snapshot) if game.hand_count_snapshot else {}
    pool_count = len(json_loads_safe(game.card_pool))

    if game.phase == "selecting":
        # 5 分钟无操作自动托管
        if game.round_started_at:
            elapsed_selecting = (datetime.now() - game.round_started_at).total_seconds()
            if elapsed_selecting >= 300:
                bp_list_for_auto = BokaPlayer.query.filter_by(room_id=room.id).all()
                real_names_for_auto = {bp.username for bp in bp_list_for_auto if not bp.is_ai}
                changed_auto = False
                for gp in gps:
                    if gp.username in real_names_for_auto and not gp.locked and not gp.is_auto:
                        gp.is_auto = True
                        changed_auto = True
                if changed_auto:
                    db.session.commit()

        auto_changed = False
        for gp in gps:
            if gp.is_auto and not gp.locked and len(json_loads_safe(gp.hand)) > 0:
                ai_cards = _boka_ai_choose_cards(game, gp)
                if ai_cards:
                    hand = json_loads_safe(gp.hand)
                    gp.hand = json_dumps_safe([cid for cid in hand if cid not in ai_cards])
                    gp.ready_card = json_dumps_safe(ai_cards)
                    gp.locked = True
                    auto_changed = True

        if auto_changed:
            bp_list = BokaPlayer.query.filter_by(room_id=room.id).all()
            real_usernames = {bp.username for bp in bp_list if not bp.is_ai}
            all_players = BokaGamePlayer.query.filter_by(game_id=game.id).all()
            locked_real_count = sum(1 for p in all_players if p.locked and p.username in real_usernames)

            if locked_real_count == len(real_usernames):
                ai_usernames = {bp.username for bp in bp_list if bp.is_ai}
                if not game.round_resolved and game.phase != "revealing":
                    for p in all_players:
                        if p.username in ai_usernames and not p.locked:
                            ai_h = json_loads_safe(p.hand)
                            r_cards = json_loads_safe(p.ready_card)
                            if r_cards:
                                p.hand = json_dumps_safe([cid for cid in ai_h if cid not in r_cards])
                                p.locked = True
                    game.phase = "revealing"
                    game.revealed_at = datetime.now()
            db.session.commit()
    
    if game.phase == "revealing" and game.revealed_at:
        elapsed_since_reveal = (datetime.now() - game.revealed_at).total_seconds()

        if elapsed_since_reveal >= BOKA_TIME_REVEAL and not game.round_resolved:
            resolve_boka_round(game)
            db.session.commit()
            gps = BokaGamePlayer.query.filter_by(game_id=game.id).all()
            snapshot = json_loads_safe(game.hand_count_snapshot) if game.hand_count_snapshot else {}
            history_data = json_loads_safe(game.history)
            # 重新安全获取 me
            if spectate_target:
                me = next((g for g in gps if g.username == spectate_target), None)
            else:
                me = next((g for g in gps if g.username == current_user.username), None)
            if not me:
                return jsonify({"error": "你不在本局"}), 403

        if elapsed_since_reveal >= BOKA_TIME_UPDATE:
            if game.revealed_at is not None:
                game.revealed_at = None
                db.session.commit()

                alive = [g for g in gps if len(json_loads_safe(g.hand)) > 0 and not g.surrendered]
                alive_real = [g for g in alive if not g.username.startswith("ai_")]
                if len(alive) <= 1 or len(alive_real) == 0:
                    if not game.finished_at:
                        finish_boka_game(game, alive)
                        db.session.commit()
                else:
                    game.round_no += 1
                    game.phase = "selecting"
                    game.round_winner_card_id = None
                    game.winner_username = None
                    game.round_resolved = False
                    game.round_started_at = datetime.now()
                    game.hand_count_snapshot = json_dumps_safe({})
                    for g in gps:
                        g.ready_card = json_dumps_safe([])
                        g.locked = False
                    db.session.commit()
                    elapsed_since_reveal = -1

                    bp_list = BokaPlayer.query.filter_by(room_id=room.id).all()
                    ai_usernames = {bp.username for bp in bp_list if bp.is_ai}
                    for gp in gps:
                        if gp.username in ai_usernames:
                            ai_cards = _boka_ai_choose_cards(game, gp)
                            if ai_cards:
                                gp.ready_card = json_dumps_safe(ai_cards)
                    db.session.commit()

    if 'history_data' not in locals():
        history_data = json_loads_safe(game.history)

    my_hand_ids = json_loads_safe(me.hand) if me else []
    
    all_loser = False
    if game.phase == "revealing" and game.round_resolved and len(history_data) > 0:
        if not history_data[-1].get("winners"): all_loser = True

    # ★ 核心：组装出牌展示数据
    all_played = {}
    for g in gps:
        # ★ 如果不是亮牌阶段（即选牌阶段），直接把出牌数据清空，防止前端拿到上一轮的假数据画出问号！
        if game.phase != "revealing":
            all_played[g.username] = {"cards": []}
            continue

        card_ids = json_loads_safe(g.ready_card)
        if card_ids:
            played_cards = [CARD_BY_ID.get(cid) for cid in card_ids if CARD_BY_ID.get(cid)]
            all_played[g.username] = {"cards": played_cards}
        elif game.round_resolved and history_data:
            last_round = history_data[-1]
            entry = next((p for p in last_round.get("played", []) if p["username"] == g.username), None)
            if entry and entry.get("card"):
                c = entry["card"]
                all_played[g.username] = {
                    "cards": c["cards"] if c.get("is_combo") and c.get("cards") else [c]
                }
            else:
                all_played[g.username] = {"cards": []}
        else:
            all_played[g.username] = {"cards": []}

    use_snapshot = (game.phase == "revealing" and 0 <= elapsed_since_reveal < BOKA_TIME_UPDATE)
    players_info = []    
    for g in gps:
        h_count = snapshot.get(g.username, len(json_loads_safe(g.hand))) if use_snapshot else len(json_loads_safe(g.hand))
        
        # 优先取最终结算名次或弃卡名次
        rank = g.rank or g.surrendered_rank
        if not rank and g.finished_order:
            rank = len(gps) - g.finished_order + 1
        if not rank:
            rank = ''
        
        # 淘汰判定：手牌 0 或弃卡，但并列第一不算"淘汰"（不显示印章）
        is_out = (g.surrendered or h_count == 0) and rank != 1

        players_info.append({
            "username": g.username, "nickname": g.nickname or g.username,
            "hand_count": h_count, "locked": g.locked, 
            "is_me": g.username == me.username, 
            "is_auto": g.is_auto,
            "seat": g.id,
            "is_out": is_out,
            "rank": rank
        })

    all_ranks_data = []
    if game.finished_at:
        all_gps = BokaGamePlayer.query.filter_by(game_id=game.id).all()
        all_gps.sort(key=lambda x: x.rank or 99)
        
        # 计算这局有几个真人
        real_count = sum(1 for p in all_gps if not p.username.startswith("ai_"))
        is_pure_ai = (real_count == 1)
        mat_val = 10 if is_pure_ai else 50

        for g in all_gps:
            if g.username.startswith("ai_"):
                all_ranks_data.append({
                    "username": g.username, "nickname": g.nickname or g.username,
                    "rank": g.rank, "score_change": 0, "materials": 0, 
                    "is_me": g.username == me.username,
                })
            else:
                all_ranks_data.append({
                    "username": g.username, "nickname": g.nickname or g.username,
                    "rank": g.rank, "score_change": g.score_change or 0, 
                    "materials": mat_val, # ★ 用真实值替换了写死的 50
                    "is_me": g.username == me.username,
                })
    
    return jsonify({
        "round_no": game.round_no, "phase": game.phase,
        "round_phase": "比攻" if game.round_no % 2 == 1 else "比防",
        "my_hand": [CARD_BY_ID.get(cid) for cid in my_hand_ids if CARD_BY_ID.get(cid)],
        "my_hand_count": len(my_hand_ids), "history": history_data,
        "finished": game.finished_at is not None,
        "elapsed_since_reveal": elapsed_since_reveal,
        "beauty_left": game.beauty_left if game.beauty_left is not None else 3,
        "my_rank": me.rank if me else None, "my_score_change": me.score_change if me else 0,
        "players_info": players_info, "all_loser": all_loser, "pool_count": pool_count,
        "all_played": all_played,
        "all_ranks": all_ranks_data,
    })

@app.route('/boka/room/<room_code>/surrender', methods=['POST'])
@login_required
def boka_surrender(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room:
        return jsonify({"error": "房间不存在"}), 404
    game = BokaGame.query.filter_by(room_id=room.id).order_by(BokaGame.id.desc()).first()
    if not game or game.phase == "finished":
        return jsonify({"error": "游戏已结束或不存在"}), 400

    me = BokaGamePlayer.query.filter_by(game_id=game.id, username=current_user.username).first()
    if not me or me.surrendered:
        return jsonify({"error": "你无法弃卡"}), 400

    all_players = BokaGamePlayer.query.filter_by(game_id=game.id).all()
    
    # 1. 结算当前弃卡人的排名
    alive_count = sum(1 for g in all_players if not g.surrendered and len(json_loads_safe(g.hand)) > 0)
    me.surrendered = True
    me.surrendered_rank = alive_count
    
    # 2. 把弃卡人的手牌丢进卡袋
    pool = json_loads_safe(game.card_pool)
    hand = json_loads_safe(me.hand)
    ready = json_loads_safe(me.ready_card)
    to_pool = [cid for cid in hand if cid not in ready]
    pool.extend(to_pool)
    game.card_pool = json_dumps_safe(pool)
    
    # 3. 清空他的手牌和出牌状态
    me.hand = json_dumps_safe([])
    me.ready_card = json_dumps_safe([])
    me.locked = True
    touch_room(room)
    db.session.commit()

    ai_usernames = {bp.username for bp in BokaPlayer.query.filter_by(room_id=room.id).all() if bp.is_ai}

    # 存活 = 未弃卡 且 手牌非空
    all_alive = [g for g in all_players if not g.surrendered and len(json_loads_safe(g.hand)) > 0]
    real_alive = [g for g in all_alive if g.username not in ai_usernames]
    ai_alive_list = [g for g in all_alive if g.username in ai_usernames]

    # 结束条件：存活总数 <= 1，或没有真人存活
    game_should_end = (len(all_alive) <= 1) or (len(real_alive) == 0)

    if game_should_end:
        # 真正的存活者：还有手牌且未弃卡（其他已弃卡/已出局的人由 finish_boka_game 自己处理）
        real_survivors = [g for g in all_players if not g.surrendered and len(json_loads_safe(g.hand)) > 0]

        finish_boka_game(game, real_survivors)
        db.session.commit()

        return jsonify({
            "success": True,
            "rank": me.surrendered_rank,
            "finished": True,
        })

    # 游戏未结束（还有其他真人存活，且存活总数 >= 2）
    return jsonify({
        "success": True,
        "rank": me.surrendered_rank,
        "finished": False
    })

@app.route('/boka/room/<room_code>/toggle_auto', methods=['POST'])
@login_required
def boka_toggle_auto(room_code):
    room = BokaRoom.query.filter_by(room_code=room_code).first()
    if not room: return jsonify({"error": "房间不存在"}), 404
    game = BokaGame.query.filter_by(room_id=room.id).order_by(BokaGame.id.desc()).first()
    if not game or game.phase == "finished":
        return jsonify({"error": "当前无法操作"}), 400
        
    me = BokaGamePlayer.query.filter_by(game_id=game.id, username=current_user.username).first()
    if not me: return jsonify({"error": "你不在本局"}), 403
    
    # 切换状态
    me.is_auto = not me.is_auto
    touch_room(room)
    db.session.commit()
    return jsonify({"success": True, "is_auto": me.is_auto})

# ========== 世界 Boss ==========
@app.route('/world_boss')
@login_required
def world_boss():
    wb = ensure_world_boss()
    current_week = wb.week_num
    if current_user.boss_fatigue_week != current_week:
        current_user.set_boss_fatigue({})
        current_user.boss_fatigue_week = current_week
        db.session.commit()
    today_weak = get_today_weak_attr(wb)
    today_weak_cn = ATTR_CN[today_weak]
    today_color = ATTR_COLORS[today_weak]
    coll = ensure_collection_migrated(current_user)
    owned_ids = set(int(cid) for cid in coll.keys() if coll[cid].get("count", 0) > 0)
    owned = [c for c in CARDS if c["id"] in owned_ids]
    fatigue = current_user.get_boss_fatigue()

    from game_logic import (calc_relation_bonus, calc_region_bonus, calc_position_bonus, calc_enemy_bonus)

    def enrich_card(c, level_override=None):
        if not c: return None
        c2 = dict(c)
        cid = str(c2["id"])
        if level_override is not None:
            lv = level_override
        else:
            entry = coll.get(cid)
            lv = entry.get("level", 1) if entry else 1
        bonus = lv - 1
        for attr in ("lead", "might", "intel", "politics", "charm"):
            c2[attr] = c2[attr] + bonus
        c2["level"] = lv
        quality, star = level_to_quality_star(lv)
        c2["quality_color"] = QUALITY_COLORS[quality]
        c2["star"] = star
        return c2

    decks = BossDeck.query.filter_by(user_id=current_user.id).all()
    my_decks = []
    for d in decks:
        card_ids = json_loads_safe(d.card_ids)
        cards = [enrich_card(CARD_BY_ID.get(cid)) for cid in card_ids if CARD_BY_ID.get(cid)]
        cards = [c for c in cards if c]
        dmg = boss_deck_damage_with_bond(cards, today_weak, fatigue) if cards else 0
        names = [c["name"] for c in cards] if cards else []

        bonds_display = calc_bonds_display(names) if names else {}
        for c in cards:
            c["my_bonds"] = bonds_display.get(c["name"], [])

        detail = calc_damage_detail(cards, today_weak, fatigue) if cards else {"total": 0, "cards": []}

        my_decks.append({
            "id": d.id, "name": d.name or f"卡组{d.id}",
            "cards": cards, "damage": dmg, "detail": detail,
        })

    my_dmg = BossDamage.query.filter_by(user_id=current_user.id, week_num=current_week).first()
    my_total_damage = my_dmg.total_damage if my_dmg else 0
    all_records = BossDamage.query.filter_by(week_num=current_week).order_by(BossDamage.total_damage.desc()).all()
    uids = [r.user_id for r in all_records]
    users_map = {u.id: u for u in User.query.filter(User.id.in_(uids)).all()} if uids else {}
    ranks = []
    rank_counter = 0
    for r in all_records:
        u = users_map.get(r.user_id)
        if not u or u.username.startswith('ai_'):
            continue
        rank_counter += 1
        ranks.append({"rank": rank_counter, "nickname": u.nickname or u.username,
                      "username": u.username, "avatar": f"/static/avatars/{u.username}.jpg",
                      "damage": r.total_damage, "is_me": r.user_id == current_user.id})
    today_count = get_today_battle_count(current_user.id)
    remaining = max(0, BOSS_DAILY_LIMIT - today_count)
    active_battles = BossBattle.query.filter_by(
        user_id=current_user.id, finished=False
    ).order_by(BossBattle.started_at).all()
    active_battles_data = []
    active_card_ids = set()
    for ab in active_battles:
        raw_snapshot = json_loads_safe(ab.card_ids)
        snapshot = []
        for item in raw_snapshot:
            if isinstance(item, dict):
                snapshot.append((str(item["id"]), item.get("level")))
            else:
                snapshot.append((str(item), None))
        cards = []
        for cid_str, snap_level in snapshot:
            base = CARD_BY_ID.get(int(cid_str)) or CARD_BY_ID.get(cid_str)
            if not base:
                continue
            c2 = enrich_card(base, level_override=snap_level)
            if c2:
                cards.append(c2)
        names = [c["name"] for c in cards]
        bonds_display = calc_bonds_display(names) if names else {}
        for c in cards:
            c["my_bonds"] = bonds_display.get(c["name"], [])
        now = datetime.now()
        total_secs = int((ab.ends_at - ab.started_at).total_seconds())
        passed = int((now - ab.started_at).total_seconds())
        progress = min(100, max(0, int(passed / total_secs * 100))) if total_secs else 100
        is_finished = now >= ab.ends_at
        active_battles_data.append({"id": ab.id, "cards": cards, "progress": progress,
                                    "is_finished": is_finished, "damage": ab.damage,
                                    "started_at": ab.started_at.strftime("%H:%M"),
                                    "ends_at": ab.ends_at.strftime("%H:%M")})
        for cid_str, _ in snapshot:
            try:
                active_card_ids.add(int(cid_str))
            except (ValueError, TypeError):
                pass
    next_week = get_next_week_start()
    retreat_str = f"{next_week.month}月{next_week.day}日6时撤退"
    return render_template('world_boss.html',
                           boss={"name": wb.boss_name, "troop": wb.boss_troop},
                           hp_current=wb.current_hp, hp_max=wb.max_hp,
                           hp_percent=max(0, int(wb.current_hp / wb.max_hp * 100)) if wb.max_hp else 0,
                           today_weak=today_weak, today_weak_cn=today_weak_cn, today_color=today_color,
                           retreat_str=retreat_str, killed=wb.current_hp <= 0,
                           cards=owned, fatigue=fatigue, decks=my_decks,
                           my_total_damage=my_total_damage, ranks=ranks,
                           today_count=today_count, remaining=remaining,
                           active_battles=active_battles_data,
                           active_card_ids=list(active_card_ids),
                           boss_display_level=get_boss_display_level(),
                           max_attr_val=get_owned_max_attr(current_user))

@app.route('/world_boss/picker')
@login_required
def world_boss_picker():
    deck_id_raw = request.args.get('deck_id')
    deck_id = None
    if deck_id_raw:
        try:
            deck_id = int(deck_id_raw)
        except (ValueError, TypeError):
            deck_id = None
    coll = ensure_collection_migrated(current_user)
    owned_ids = set(int(cid) for cid in coll.keys() if coll[cid].get("count", 0) > 0)
    owned = []
    for c in CARDS:
        if c["id"] in owned_ids:
            c2 = dict(c)
            entry = coll.get(str(c["id"]))
            lv = entry.get("level", 1) if entry else 1
            bonus = lv - 1
            for attr in ("lead", "might", "intel", "politics", "charm"):
                c2[attr] = c2[attr] + bonus
            c2["level"] = lv
            quality, star = level_to_quality_star(lv)
            c2["quality_color"] = QUALITY_COLORS[quality]
            c2["star"] = star
            owned.append(c2)
    selected_ids = []
    deck_name = ""
    if deck_id:
        d = BossDeck.query.filter_by(id=deck_id, user_id=current_user.id).first()
        if d:
            selected_ids = json_loads_safe(d.card_ids)
            deck_name = d.name or f"卡组{d.id}"
    return render_template('world_boss_picker.html', cards=owned,
                           selected_ids=selected_ids, deck_id=deck_id or "", deck_name=deck_name,
                           max_attr_val=get_owned_max_attr(current_user))

@app.route('/world_boss/deck/new', methods=['POST'])
@login_required
def world_boss_deck_new():
    count = BossDeck.query.filter_by(user_id=current_user.id).count()
    if count >= 20:
        return jsonify({"error": "最多 20 个卡组"}), 400
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    if not name:
        existing = {d.name for d in BossDeck.query.filter_by(user_id=current_user.id).all()}
        i = 1
        while f"卡组{i}" in existing:
            i += 1
        name = f"卡组{i}"
    d = BossDeck(
        user_id=current_user.id,
        name=name[:50],
        card_ids=json_dumps_safe([]),
        created_at=datetime.now(),
    )
    db.session.add(d)
    db.session.commit()
    return jsonify({"success": True, "deck_id": d.id, "name": d.name})

@app.route('/world_boss/deck/save', methods=['POST'])
@login_required
def world_boss_deck_save():
    deck_id = request.json.get('deck_id')
    card_ids = request.json.get('card_ids', [])
    name = request.json.get('name', '').strip()
    if not isinstance(card_ids, list) or len(card_ids) > 5:
        return jsonify({"error": "卡组最多 5 张卡"}), 400
    coll = ensure_collection_migrated(current_user)
    for cid in card_ids:
        entry = coll.get(str(cid))
        if not entry or entry["count"] <= 0:
            return jsonify({"error": "拥有卡不足"}), 400

    d = None
    if deck_id:
        try:
            deck_id_int = int(deck_id)
        except (ValueError, TypeError):
            deck_id_int = None
        if deck_id_int:
            d = BossDeck.query.filter_by(id=deck_id_int, user_id=current_user.id).first()
            if not d:
                return jsonify({"error": "卡组不存在"}), 404

    if d is None:
        count = BossDeck.query.filter_by(user_id=current_user.id).count()
        if count >= 20:
            return jsonify({"error": "最多 20 个卡组"}), 400
        d = BossDeck(user_id=current_user.id, created_at=datetime.now())
        db.session.add(d)

    d.card_ids = json_dumps_safe(card_ids)
    if name:
        d.name = name[:50]
    db.session.commit()
    return jsonify({"success": True, "deck_id": d.id, "name": d.name})

@app.route('/world_boss/deck/delete', methods=['POST'])
@login_required
def world_boss_deck_delete():
    deck_id = request.json.get('deck_id')
    d = BossDeck.query.filter_by(id=deck_id, user_id=current_user.id).first()
    if not d:
        return jsonify({"error": "卡组不存在"}), 404
    db.session.delete(d)
    db.session.commit()
    return jsonify({"success": True})

@app.route('/world_boss/deck/rename', methods=['POST'])
@login_required
def world_boss_deck_rename():
    deck_id = request.json.get('deck_id')
    name = request.json.get('name', '').strip()[:50]
    if not name:
        return jsonify({"error": "名字不能为空"}), 400
    d = BossDeck.query.filter_by(id=deck_id, user_id=current_user.id).first()
    if not d:
        return jsonify({"error": "卡组不存在"}), 404
    d.name = name
    db.session.commit()
    return jsonify({"success": True, "name": name})

@app.route('/world_boss/attack', methods=['POST'])
@login_required
def world_boss_attack():
    deck_id = request.json.get('deck_id')
    d = BossDeck.query.filter_by(id=deck_id, user_id=current_user.id).first()
    if not d:
        return jsonify({"error": "卡组不存在"}), 404
    today_count = get_today_battle_count(current_user.id)
    if today_count >= BOSS_DAILY_LIMIT:
        return jsonify({"error": "今日出战次数已用完"}), 400
    card_ids = json_loads_safe(d.card_ids)
    if not card_ids:
        return jsonify({"error": "卡组为空"}), 400

    # 检测英雄冲突（兼容新旧快照格式）
    active_battles = BossBattle.query.filter_by(
        user_id=current_user.id, finished=False
    ).all()
    active_card_ids = set()
    for ab in active_battles:
        for item in json_loads_safe(ab.card_ids):
            if isinstance(item, dict):
                try:
                    active_card_ids.add(int(item["id"]))
                except (ValueError, TypeError):
                    pass
            else:
                try:
                    active_card_ids.add(int(item))
                except (ValueError, TypeError):
                    pass

    conflicts = []
    for cid in card_ids:
        try:
            cid_int = int(cid)
        except (ValueError, TypeError):
            continue
        if cid_int in active_card_ids:
            card = CARD_BY_ID.get(cid_int) or CARD_BY_ID.get(str(cid))
            if card:
                conflicts.append(card["name"])
    if conflicts:
        return jsonify({"error": f"英雄正在出战中：{'、'.join(conflicts)}"}), 400

    coll = ensure_collection_migrated(current_user)
    cards = []
    snapshot = []
    for cid in card_ids:
        base = CARD_BY_ID.get(int(cid)) or CARD_BY_ID.get(str(cid))
        if not base:
            continue
        c2 = dict(base)
        entry = coll.get(str(cid))
        lv = entry.get("level", 1) if entry else 1
        bonus = lv - 1
        for attr in ("lead", "might", "intel", "politics", "charm"):
            c2[attr] = c2[attr] + bonus
        cards.append(c2)
        snapshot.append({"id": str(cid), "level": lv})

    if not cards:
        return jsonify({"error": "卡组为空"}), 400

    wb = ensure_world_boss()
    today_weak = get_today_weak_attr(wb)
    fatigue = current_user.get_boss_fatigue()
    damage = boss_deck_damage_with_bond(cards, today_weak, fatigue)
    now = datetime.now()
    battle = BossBattle(
        user_id=current_user.id, week_num=wb.week_num, deck_id=d.id,
        card_ids=json_dumps_safe(snapshot), damage=damage,
        started_at=now, ends_at=now + timedelta(hours=BOSS_BATTLE_DURATION_HOURS),
        finished=False,
    )
    db.session.add(battle)
    for c in cards:
        cid = str(c["id"])
        fatigue[cid] = fatigue.get(cid, 0) + 1
    current_user.set_boss_fatigue(fatigue)
    db.session.commit()
    return jsonify({"success": True, "battle_id": battle.id, "damage": damage})

@app.route('/world_boss/finish', methods=['POST'])
@login_required
def world_boss_finish():
    battle_id = request.json.get('battle_id')
    b = BossBattle.query.filter_by(id=battle_id, user_id=current_user.id, finished=False).first()
    if not b:
        return jsonify({"error": "出战记录不存在"}), 404
    now = datetime.now()
    if now < b.ends_at:
        return jsonify({"error": "还没到时间"}), 400

    dmg = b.damage
    battle_week = b.week_num
    wb = ensure_world_boss()

    if battle_week != wb.week_num:
        current_user.boss_total_games = (current_user.boss_total_games or 0) + 1
        current_user.boss_total_damage = (current_user.boss_total_damage or 0) + dmg
        if dmg > (current_user.boss_max_damage or 0):
            current_user.boss_max_damage = dmg
        db.session.add(BossFightRecord(
            user_id=current_user.id, week_num=battle_week,
            damage=dmg, fought_at=now,
        ))
        cur_hp = wb.current_hp
        max_hp = wb.max_hp
        db.session.delete(b)
        db.session.commit()
        return jsonify({"success": True, "damage": dmg, "expired": True,
                        "hp_current": cur_hp, "hp_max": max_hp,
                        "killed": cur_hp <= 0})

    if wb.current_hp > 0:
        wb.current_hp = max(0, wb.current_hp - dmg)
        if wb.current_hp == 0 and wb.killed_at is None:
            wb.killed_at = datetime.now()

    record = BossDamage.query.filter_by(user_id=current_user.id, week_num=wb.week_num).first()
    if not record:
        record = BossDamage(user_id=current_user.id, week_num=wb.week_num, total_damage=0)
        db.session.add(record)
    record.total_damage += dmg
    record.last_hit_at = now

    current_user.boss_total_games = (current_user.boss_total_games or 0) + 1
    current_user.boss_total_damage = (current_user.boss_total_damage or 0) + dmg
    if dmg > (current_user.boss_max_damage or 0):
        current_user.boss_max_damage = dmg

    db.session.add(BossFightRecord(
        user_id=current_user.id, week_num=wb.week_num,
        damage=dmg, fought_at=now,
    ))

    cur_hp = wb.current_hp
    max_hp = wb.max_hp
    db.session.delete(b)
    db.session.commit()
    return jsonify({"success": True, "damage": dmg,
                    "hp_current": cur_hp, "hp_max": max_hp,
                    "killed": cur_hp <= 0})

# ========== 数据页 ==========
@app.route('/data')
@login_required
def data_page():
    return render_template('data.html')

@app.route('/data/<mode>')
@login_required
def data_rank(mode):
    from sqlalchemy import extract, func
    from datetime import datetime, timedelta

    year = request.args.get('year', 'all')
    month = request.args.get('month', 'all')
    week = request.args.get('week', 'all')

    # 时间范围计算
    start_dt, end_dt = None, None
    if year != 'all' and month != 'all':
        base_month = datetime(int(year), int(month), 1)
        if week != 'all':
            first_monday = base_month + timedelta(days=(7 - base_month.weekday()) % 7)
            start_dt = first_monday + timedelta(days=(int(week) - 1) * 7)
            end_dt = start_dt + timedelta(days=7)
        else:
            start_dt = base_month
            if int(month) == 12:
                end_dt = datetime(int(year) + 1, 1, 1)
            else:
                end_dt = datetime(int(year), int(month) + 1, 1)

    ranks = []

    if mode == 'boka':
        # 核心优化：使用 SQL 聚合，避免 Python 全表循环
        query = db.session.query(
            BokaGameRecord.username,
            func.sum(BokaGameRecord.score_change).label('total_score'),
            func.count(BokaGameRecord.id).label('games')
        )
        if start_dt and end_dt:
            query = query.filter(BokaGameRecord.played_at >= start_dt, BokaGameRecord.played_at < end_dt)
        elif year != 'all':
            query = query.filter(extract('year', BokaGameRecord.played_at) == int(year))
        
        results = query.group_by(BokaGameRecord.username).all()
        for r in results:
            u = User.query.filter_by(username=r.username).first()
            if u and not r.username.startswith('ai_'):
                ranks.append({
                    "username": r.username, "nickname": u.nickname or r.username,
                    "value": r.total_score or 0, "games": r.games
                })

    elif mode == 'challenge':
        query = db.session.query(
            ChallengeRecord.user_id,
            func.max(ChallengeRecord.level).label('max_lv'),
            func.count(ChallengeRecord.id).label('games'),
            func.sum(db.case((ChallengeRecord.won == True, 1), else_=0)).label('wins')
        )
        if start_dt and end_dt:
            query = query.filter(ChallengeRecord.played_at >= start_dt, ChallengeRecord.played_at < end_dt)
        elif year != 'all':
            query = query.filter(extract('year', ChallengeRecord.played_at) == int(year))
            
        results = query.group_by(ChallengeRecord.user_id).all()
        user_ids = [r.user_id for r in results]
        users_map = {u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()}
        
        for r in results:
            u = users_map.get(r.user_id)
            if u and not u.username.startswith('ai_'):
                ranks.append({
                    "username": u.username, "nickname": u.nickname or u.username,
                    "value": r.max_lv or 0, "games": r.games, "wins": r.wins or 0
                })

    elif mode == 'boss':
        query = db.session.query(
            BossFightRecord.user_id,
            func.sum(BossFightRecord.damage).label('total_dmg'),
            func.max(BossFightRecord.damage).label('max_dmg'),
            func.count(BossFightRecord.id).label('games')
        )
        if start_dt and end_dt:
            query = query.filter(BossFightRecord.fought_at >= start_dt, BossFightRecord.fought_at < end_dt)
        elif year != 'all':
            query = query.filter(extract('year', BossFightRecord.fought_at) == int(year))

        results = query.group_by(BossFightRecord.user_id).all()
        user_ids = [r.user_id for r in results]
        users_map = {u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()}
        
        for r in results:
            u = users_map.get(r.user_id)
            if u and not u.username.startswith('ai_'):
                ranks.append({
                    "username": u.username, "nickname": u.nickname or u.username,
                    "value": r.total_dmg or 0, "max_dmg": r.max_dmg or 0, "games": r.games
                })

    # 排序输出
    ranks.sort(key=lambda x: x["value"], reverse=True)
    return jsonify({"ranks": ranks})

# ========== 站内邮件 ==========
MAIL_KEEP_DAYS = 7

def cleanup_expired_mails(user):
    """惰性清理：已读或已领取且超过 7 天的邮件"""
    now = datetime.now()
    cutoff = now - timedelta(days=MAIL_KEEP_DAYS)
    
    # ★ 修改：只要邮件已读 或者 已领取，就参与过期删除
    Mail.query.filter(
        Mail.user_id == user.id,
        db.or_(Mail.is_claimed == True, Mail.is_read == True),
        Mail.created_at < cutoff,
    ).delete(synchronize_session=False)
    db.session.commit()

@app.route('/mail/list')
@login_required
def mail_list():
    # ★ 看邮件前也触发，确保新邮件已生成
    ensure_world_boss_safe()
    ensure_boka_month_settled_safe()
    cleanup_expired_mails(current_user)
    mails = Mail.query.filter_by(user_id=current_user.id).order_by(Mail.created_at.desc()).all()
    unclaimed = sum(1 for m in mails if not m.is_claimed)
    return jsonify({
        "unclaimed": unclaimed,
        "mails": [{
            "id": m.id,
            "title": m.title,
            "content": m.content,
            "gold": m.gold,
            "silver": m.silver,
            "copper": m.copper,
            "materials": m.materials,
            "is_read": m.is_read,
            "is_claimed": m.is_claimed,
            "created_at": m.created_at.strftime("%Y-%m-%d %H:%M"),
        } for m in mails],
    })


@app.route('/mail/read/<int:mid>', methods=['POST'])
@login_required
def mail_read(mid):
    m = Mail.query.filter_by(id=mid, user_id=current_user.id).first()
    if not m:
        return jsonify({"error": "邮件不存在"}), 404
    if not m.is_read:
        m.is_read = True
        db.session.commit()
    return jsonify({"success": True})


@app.route('/mail/claim/<int:mid>', methods=['POST'])
@login_required
def mail_claim(mid):
    m = Mail.query.filter_by(id=mid, user_id=current_user.id).first()
    if not m:
        return jsonify({"error": "邮件不存在"}), 404
    if m.is_claimed:
        return jsonify({"error": "已领取"}), 400

    gold = m.gold or 0
    silver = m.silver or 0
    copper = m.copper or 0
    materials = m.materials or 0
    if gold <= 0 and silver <= 0 and copper <= 0 and materials <= 0:
        return jsonify({"error": "该邮件无奖励"}), 400

    current_user.gold = (current_user.gold or 0) + gold
    current_user.silver = (current_user.silver or 0) + silver
    current_user.copper = (current_user.copper or 0) + copper
    current_user.materials = (current_user.materials or 0) + materials

    # 进位整理
    current_user.silver += current_user.copper // 100
    current_user.copper = current_user.copper % 100
    current_user.gold += current_user.silver // 100
    current_user.silver = current_user.silver % 100

    m.is_claimed = True
    m.is_read = True
    m.claimed_at = datetime.now()
    db.session.commit()

    return jsonify({
        "success": True,
        "gold": gold, "silver": silver, "copper": copper, "materials": materials,
        "total_gold": current_user.gold,
        "total_silver": current_user.silver,
        "total_copper": current_user.copper,
        "total_materials": current_user.materials,
    })

# ========== 我的资料 ==========
def get_profile_stats(user):
    from sqlalchemy import func

    now = datetime.now()
    season_start = get_current_season_start()
    this_week = get_current_week_num()

    # ================= 1. 搏卡数据（本月） =================
    boka_games = db.session.query(func.count(BokaGameRecord.id)).filter(
        BokaGameRecord.username == user.username,
        BokaGameRecord.played_at >= season_start,
    ).scalar() or 0

    month_score = db.session.query(func.sum(BokaGameRecord.score_change)).filter(
        BokaGameRecord.username == user.username,
        BokaGameRecord.played_at >= season_start,
    ).scalar() or 0

    boka_avg = round(month_score / boka_games, 1) if boka_games > 0 else 0

    if boka_games > 0:
        # 本月积分排名
        month_subq = db.session.query(
            BokaGameRecord.username,
            func.sum(BokaGameRecord.score_change).label('total')
        ).filter(
            BokaGameRecord.played_at >= season_start
        ).group_by(BokaGameRecord.username).subquery()
        month_rank = db.session.query(func.count()).select_from(month_subq).filter(
            month_subq.c.total > month_score
        ).scalar() + 1

        # 本月场次排名
        games_subq = db.session.query(
            BokaGameRecord.username,
            func.count(BokaGameRecord.id).label('cnt')
        ).filter(
            BokaGameRecord.played_at >= season_start
        ).group_by(BokaGameRecord.username).subquery()
        boka_games_rank = db.session.query(func.count()).select_from(games_subq).filter(
            games_subq.c.cnt > boka_games
        ).scalar() + 1

        # 本月场均排名
        avg_subq = db.session.query(
            BokaGameRecord.username,
            (func.sum(BokaGameRecord.score_change) * 1.0 / func.nullif(func.count(BokaGameRecord.id), 0)).label('avg')
        ).filter(
            BokaGameRecord.played_at >= season_start
        ).group_by(BokaGameRecord.username).subquery()
        boka_avg_rank = db.session.query(func.count()).select_from(avg_subq).filter(
            avg_subq.c.avg > boka_avg
        ).scalar() + 1
    else:
        month_rank = '--'
        boka_games_rank = '--'
        boka_avg_rank = '--'

    # 历史最高积分（= User.max_score）
    boka_best = user.max_score or 0
    if boka_best > 0:
        boka_best_rank = db.session.query(func.count(User.id)).filter(
            User.max_score > boka_best,
            ~User.username.startswith('ai_'),
        ).scalar() + 1
    else:
        boka_best_rank = '--'

    # ================= 2. 挑战数据（累计，不变） =================
    chal_games = user.chal_total_games or 0
    chal_wins = user.chal_total_wins or 0
    chal_max_lv = user.chal_max_level or 0
    chal_winrate = f"{round((chal_wins / chal_games) * 100, 1)}%" if chal_games else "0%"

    chal_lv_rank = db.session.query(func.count(User.id)).filter(User.chal_max_level > chal_max_lv).scalar() + 1
    chal_games_rank = db.session.query(func.count(User.id)).filter(User.chal_total_games > chal_games).scalar() + 1
    chal_wins_rank = db.session.query(func.count(User.id)).filter(User.chal_total_wins > chal_wins).scalar() + 1
    chal_winrate_rank = db.session.query(func.count(User.id)).filter(
        (User.chal_total_wins * 1.0 / func.nullif(User.chal_total_games, 0)) > (chal_wins / chal_games if chal_games else 0)
    ).scalar() + 1 if chal_games > 0 else '--'

    # ================= 3. Boss 数据（本周） =================
    week_damage = db.session.query(func.sum(BossFightRecord.damage)).filter(
        BossFightRecord.user_id == user.id,
        BossFightRecord.week_num == this_week,
    ).scalar() or 0

    boss_games = db.session.query(func.count(BossFightRecord.id)).filter(
        BossFightRecord.user_id == user.id,
        BossFightRecord.week_num == this_week,
    ).scalar() or 0

    boss_avg = round(week_damage / boss_games, 1) if boss_games > 0 else 0

    if week_damage > 0:
        # 本周伤害排名
        week_subq = db.session.query(
            BossFightRecord.user_id,
            func.sum(BossFightRecord.damage).label('total')
        ).filter(
            BossFightRecord.week_num == this_week
        ).group_by(BossFightRecord.user_id).subquery()
        week_rank = db.session.query(func.count()).select_from(week_subq).filter(
            week_subq.c.total > week_damage
        ).scalar() + 1

        # 本周场均排名
        week_avg_subq = db.session.query(
            BossFightRecord.user_id,
            (func.sum(BossFightRecord.damage) * 1.0 / func.nullif(func.count(BossFightRecord.id), 0)).label('avg')
        ).filter(
            BossFightRecord.week_num == this_week
        ).group_by(BossFightRecord.user_id).subquery()
        boss_avg_rank = db.session.query(func.count()).select_from(week_avg_subq).filter(
            week_avg_subq.c.avg > boss_avg
        ).scalar() + 1
    else:
        week_rank = '--'
        boss_avg_rank = '--'

    # 历史最高（单次最高伤害）
    boss_best = user.boss_max_damage or 0
    if boss_best > 0:
        boss_best_rank = db.session.query(func.count(User.id)).filter(
            User.boss_max_damage > boss_best,
            ~User.username.startswith('ai_'),
        ).scalar() + 1
    else:
        boss_best_rank = '--'

    return {
        "month_score": month_score, "month_rank": month_rank,
        "boka_best": boka_best, "boka_best_rank": boka_best_rank,
        "boka_avg": boka_avg, "boka_avg_rank": boka_avg_rank,
        "boka_games": boka_games, "boka_games_rank": boka_games_rank,

        "chal_max_lv": chal_max_lv, "chal_lv_rank": chal_lv_rank,
        "chal_games": chal_games, "chal_games_rank": chal_games_rank,
        "chal_wins": chal_wins, "chal_wins_rank": chal_wins_rank,
        "chal_winrate": chal_winrate, "chal_winrate_rank": chal_winrate_rank,

        "week_damage": week_damage, "week_rank": week_rank,
        "boss_best": boss_best, "boss_best_rank": boss_best_rank,
        "boss_avg": boss_avg, "boss_avg_rank": boss_avg_rank,
    }

# ---- 主页看自己（全屏页面） ----
@app.route('/profile')
@login_required
def profile():
    stats = get_profile_stats(current_user)
    return render_template('profile.html', trophies=current_user.get_champion_months(), **stats)

# ---- 弹窗看任何人（包含自己） ----
@app.route('/user/<username>')
@login_required
def user_profile(username):
    user = User.query.filter_by(username=username).first()
    if not user:
        return "玩家不存在", 404
    stats = get_profile_stats(user)
    return render_template('user_profile.html', profile_user=user, trophies=user.get_champion_months(), **stats)

@app.route('/change_password', methods=['POST'])
@login_required
def change_password():
    old = request.form.get('old_password', '')
    new = request.form.get('new_password', '')
    confirm = request.form.get('confirm_password', '')
    if not current_user.check_password(old):
        return redirect(url_for('profile') + '?password_err=当前密码错误')
    if new != confirm:
        return redirect(url_for('profile') + '?password_err=两次密码不一致')
    current_user.set_password(new)
    db.session.commit()
    return redirect(url_for('profile') + '?password_ok=1')

@app.route('/upload_avatar', methods=['POST'])
@login_required
def upload_avatar():
    file = request.files.get('avatar')
    if not file or not file.filename:
        return redirect(url_for('profile') + '?avatar_err=没有选择文件')

    # 大小限制 5MB
    file.seek(0, 2)
    size = file.tell()
    file.seek(0)
    if size > 5 * 1024 * 1024:
        return redirect(url_for('profile') + '?avatar_err=文件太大（最大 5MB）')

    avatars_dir = os.path.join(app.static_folder, 'avatars')
    os.makedirs(avatars_dir, exist_ok=True)
    path = os.path.join(avatars_dir, f"{current_user.username}.jpg")

    try:
        from PIL import Image
        import io
        img = Image.open(io.BytesIO(file.read()))
        # 处理透明底（png 转 jpg 需要）
        if img.mode in ('RGBA', 'LA', 'P'):
            bg = Image.new('RGB', img.size, (255, 255, 255))
            if img.mode == 'P':
                img = img.convert('RGBA')
            bg.paste(img, mask=img.split()[-1] if img.mode == 'RGBA' else None)
            img = bg
        else:
            img = img.convert('RGB')
        # 等比缩放，最长边 512
        img.thumbnail((512, 512))
        img.save(path, 'JPEG', quality=85)
    except ImportError:
        # 没装 Pillow → 回退到旧逻辑
        fname = file.filename or ''
        if '.' not in fname:
            return redirect(url_for('profile') + '?avatar_err=文件名无扩展名')
        ext = fname.rsplit('.', 1)[1].lower()
        if ext not in ('png', 'jpg', 'jpeg'):
            return redirect(url_for('profile') + '?avatar_err=只支持 png/jpg/jpeg')
        file.save(path)
    except Exception as e:
        print(f"⚠️ avatar upload failed: {e}", flush=True)
        return redirect(url_for('profile') + f'?avatar_err=处理失败：{str(e)[:60]}')

    # 删除同名其他扩展名旧文件，避免 serve_avatar 优先匹配旧文件
    for old_ext in ['.JPG', '.PNG', '.png', '.jpeg', '.JPEG', '.webp', '.WEBP']:
        old_path = os.path.join(avatars_dir, f"{current_user.username}{old_ext}")
        if os.path.exists(old_path):
            try:
                os.remove(old_path)
            except Exception:
                pass

    current_user.last_avatar_change = datetime.now()
    db.session.commit()
    return redirect(url_for('profile') + '?avatar_ok=1') 
    
    current_user.last_avatar_change = datetime.now()
    db.session.commit()
    return redirect(url_for('profile') + '?avatar_ok=1')

@app.route('/cleanup_old_avatars')
def cleanup_old_avatars():
    base = os.path.join(app.static_folder, 'avatars')
    if not os.path.exists(base):
        return "avatars 目录不存在"
    removed = []
    for f in os.listdir(base):
        name_no_ext, ext = os.path.splitext(f)
        # 存在同名 .jpg 时删掉 .JPG/.PNG/.JPEG/.jpeg/.PNG 等大写或异名文件
        if ext in ('.JPG', '.PNG', '.JPEG', '.jpeg', '.webp', '.WEBP'):
            jpg_path = os.path.join(base, name_no_ext + '.jpg')
            if os.path.exists(jpg_path):
                try:
                    os.remove(os.path.join(base, f))
                    removed.append(f)
                except Exception:
                    pass
    return f"清理 {len(removed)} 个旧文件: {removed}"

# ========== 临时创建账号 ==========

@app.route('/create_doudou')
def create_doudou():
    u = User.query.filter_by(username='doudou').first()
    if u:
        return f"已存在：{u.username} / 昵称 {u.nickname}"
    u = User(username='doudou', nickname='豆豆')
    u.set_password('doudou')
    db.session.add(u)
    db.session.commit()
    return f"创建成功：账号 {u.username} / 密码 doudou / 昵称 {u.nickname}"

@app.route('/init_accounts')
def init_accounts():
    ACCOUNTS = [
        ("gelu", "gelu", "格鲁"),
        ("benlei", "benlei", "奔雷"),
        ("nanju", "nanju", "楠局"),
        ("jiangzha", "jiangzha", "蒋渣"),
        ("shuanan", "shuanan", "耍男"),
        ("chenran", "chenran", "陈然"),
        ("diaonan", "diaonan", "吊男"),
        ("biesan", "biesan", "瘪三"),
        ("zhengwei", "zhengwei", "政委"),
        ("jiangmen", "jiangmen", "姜门"),
        ("xiaoxu", "xiaoxu", "小旭"),
        ("kaxiang", "kaxiang", "卡翔"),
        ("tieniu", "tieniu", "铁牛"),
        ("denghuang", "denghuang", "登黄"),
        ("tianhua", "tianhua", "天花"),
        ("haohao", "haohao", "浩浩"),
        ("lafang", "lafang", "拉芳"),
    ]

    # 满收藏：108 张，每张 3 级（Lv1）
    full_coll = {}
    for c in CARDS:
        full_coll[str(c["id"])] = {"count": 3, "level": 1}

    created = []
    for username, password, nickname in ACCOUNTS:
        u = User.query.filter_by(username=username).first()
        if u:
            u.gold = 10
            u.set_collection(full_coll)
            u.collection_migrated = True
            u.silver = 0
            u.copper = 0
            created.append(f"重置：{username}")
        else:
            u = User(username=username, nickname=nickname)
            u.set_password(password)
            u.gold = 10
            u.set_collection(full_coll)
            u.collection_migrated = True
            db.session.add(u)
            created.append(f"已创建：{username}")
    db.session.commit()
    return "<br>".join(created)

# ========== 启动 ==========
with app.app_context():
    db.create_all()
    from sqlalchemy import text
    migration_sql = [
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS collection_migrated BOOLEAN DEFAULT FALSE',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boss_fatigue TEXT DEFAULT \'{}\'',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boss_fatigue_reset DATE',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boss_fatigue_week INTEGER DEFAULT 0',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boss_week INTEGER DEFAULT 1',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boss_hp_current INTEGER DEFAULT 300000',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boss_best_damage INTEGER DEFAULT 0',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boss_best_time VARCHAR(20) DEFAULT \'\'',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boka_room_id INTEGER',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS max_score INTEGER DEFAULT 0',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS monthly_score INTEGER DEFAULT 0',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boka_champion_months TEXT DEFAULT \'[]\'',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boka_best_score INTEGER DEFAULT 0',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boka_best_time VARCHAR(20) DEFAULT \'\'',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS challenge_deck TEXT DEFAULT \'[]\'',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS challenge_wins_total INTEGER DEFAULT 0',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS challenge_losses_total INTEGER DEFAULT 0',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS challenge_today_wins INTEGER DEFAULT 0',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS challenge_today_reset DATE',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS challenge_active_game TEXT DEFAULT \'\'',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS last_avatar_change TIMESTAMP',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS last_collect TIMESTAMP',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS got_starter BOOLEAN DEFAULT FALSE',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS avatar VARCHAR(255) DEFAULT \'\'',
        'ALTER TABLE "boka_game" ADD COLUMN IF NOT EXISTS revealed_at TIMESTAMP',
        'ALTER TABLE "boka_game" ADD COLUMN IF NOT EXISTS round_winner_card_id INTEGER',
        'ALTER TABLE "boka_game" ADD COLUMN IF NOT EXISTS beauty_left INTEGER DEFAULT 3',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS building_last_collect TEXT DEFAULT \'{}\'',
        'ALTER TABLE "mail" ADD COLUMN IF NOT EXISTS claimed_at TIMESTAMP',
        'ALTER TABLE "boka_player" ADD COLUMN IF NOT EXISTS status_changed_at TIMESTAMP',
        'ALTER TABLE "boka_player" ADD COLUMN IF NOT EXISTS is_ai BOOLEAN DEFAULT FALSE',
        'ALTER TABLE "boka_room" ADD COLUMN IF NOT EXISTS pool_capacity INTEGER DEFAULT 0',
        'ALTER TABLE "boka_room" ADD COLUMN IF NOT EXISTS last_activity_at TIMESTAMP',
        'ALTER TABLE "boka_room" ADD COLUMN IF NOT EXISTS all_ready_since TIMESTAMP',
        'ALTER TABLE "boka_game" ADD COLUMN IF NOT EXISTS hand_count_snapshot TEXT DEFAULT \'{}\'',
        'ALTER TABLE "boka_game" ADD COLUMN IF NOT EXISTS round_resolved BOOLEAN DEFAULT FALSE',
        'ALTER TABLE "boka_game" ADD COLUMN IF NOT EXISTS round_started_at TIMESTAMP',
        'ALTER TABLE "boka_game_player" ADD COLUMN IF NOT EXISTS beauty_used INTEGER DEFAULT 0',
        'ALTER TABLE "boka_game_player" ADD COLUMN IF NOT EXISTS beauty_used INTEGER DEFAULT 0',
        'ALTER TABLE "boka_game_player" ADD COLUMN IF NOT EXISTS is_auto BOOLEAN DEFAULT FALSE',
        'ALTER TABLE "boss_fight_record" ADD COLUMN IF NOT EXISTS fought_at TIMESTAMP',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boka_total_games INTEGER DEFAULT 0',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boka_total_score INTEGER DEFAULT 0',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS chal_total_games INTEGER DEFAULT 0',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS chal_total_wins INTEGER DEFAULT 0',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS chal_max_level INTEGER DEFAULT 0',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boss_total_games INTEGER DEFAULT 0',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boss_total_damage BIGINT DEFAULT 0',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS boss_max_damage INTEGER DEFAULT 0',
        'CREATE INDEX IF NOT EXISTS ix_boka_game_record_username ON boka_game_record (username)',
        'CREATE INDEX IF NOT EXISTS ix_boka_game_record_played_at ON boka_game_record (played_at)',
        'CREATE INDEX IF NOT EXISTS ix_challenge_record_user_id ON challenge_record (user_id)',
        'CREATE INDEX IF NOT EXISTS ix_challenge_record_played_at ON challenge_record (played_at)',
        'CREATE INDEX IF NOT EXISTS ix_boss_fight_record_user_id ON boss_fight_record (user_id)',
        'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS secondary_deputies TEXT DEFAULT \'{}\'',
        'ALTER TABLE "mail" ADD COLUMN IF NOT EXISTS materials INTEGER DEFAULT 0',
        'ALTER TABLE "mail" ADD COLUMN IF NOT EXISTS silver INTEGER DEFAULT 0',
        'ALTER TABLE "mail" ADD COLUMN IF NOT EXISTS copper INTEGER DEFAULT 0',
    ]
    if database_url.startswith('sqlite'):
        print("ℹ️ SQLite detected, skipping ALTER migration (db.create_all handles new columns)")
    else:
        ok_count = 0
        skip_count = 0
        for sql in migration_sql:
            try:
                with db.engine.begin() as conn:
                    conn.execute(text(sql))
                ok_count += 1
            except Exception as e:
                msg = str(e).lower()
                if "already exists" in msg or "duplicate" in msg:
                    skip_count += 1
                else:
                    print(f"⚠️ migration failed: {sql[:80]} → {e}")
        print(f"✅ DB migration done: {ok_count} ok, {skip_count} skipped")

    try:
        empty_decks = BossDeck.query.all()
        removed = 0
        for d in empty_decks:
            ids = json_loads_safe(d.card_ids)
            if not ids:
                db.session.delete(d)
                removed += 1
        if removed:
            db.session.commit()
            print(f"🧹 清理了 {removed} 个空卡组")
    except Exception as e:
        print("⚠️ 清理空卡组出错:", e)


if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=int(os.getenv('PORT', 5000)))
