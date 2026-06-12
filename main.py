from flask import Flask, request, jsonify, send_file
from flask_socketio import SocketIO, emit, join_room, leave_room
import random, string, os, uuid
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__)
app.secret_key = 'majabeed_2024_secret'
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

# ── Storage ──────────────────────────────────────────────────────────────────
users_db   = {}   # uid → {name, avatar}
servers_db = {}   # sid → server obj
games_db   = {}   # sid → game state

# ── Card helpers ─────────────────────────────────────────────────────────────
SUITS = ['♠','♥','♦','♣']
RANKS = ['2','3','4','5','6','7','8','9','10','J','Q','K','A']
POINTS = {'10':10,'J':10,'Q':10,'K':10,'A':10,'JOKER':50}

def card_points(rank):
    return POINTS.get(rank, 0)

def make_deck(n_players):
    """
    36 ورقة لـ 2 لاعبين + 18 لكل لاعب إضافي.
    الجوكر = 18 ورقة مدمجة داخل الـ deck قبل الخلط.
    Fisher-Yates shuffle.
    """
    base = []
    for suit in SUITS:
        for rank in RANKS:
            base.append({'rank': rank, 'suit': suit, 'id': f"{rank}{suit}"})
    # 2 جوكر في الـ deck الأساسي (52 ورقة)
    base.append({'rank':'JOKER','suit':'★','id':'JOK1'})
    base.append({'rank':'JOKER','suit':'★','id':'JOK2'})

    total = 36 + (n_players - 2) * 18
    # Fisher-Yates
    deck = base[:total] if len(base) >= total else base
    for i in range(len(deck)-1, 0, -1):
        j = random.randint(0, i)
        deck[i], deck[j] = deck[j], deck[i]
    return deck

def deal(deck, n_players):
    idx = 0
    hands = {}
    for i in range(n_players):
        hands[i] = deck[idx:idx+7]; idx += 7
    field = deck[idx:idx+7]; idx += 7
    draw  = deck[idx:]
    return hands, field, draw

def make_teams(order, mode='auto'):
    """
    mode: 'auto'|'solo'|'2v2'|'2v3'|'3v3'|'4v4'
    returns: {pid: team_id}, [[pid,...],...]
    """
    n = len(order)
    shuffled = order[:]
    random.shuffle(shuffled)

    if mode == 'solo' or n < 4:
        teams  = {p: f"solo_{i}" for i, p in enumerate(shuffled)}
        tlist  = [[p] for p in shuffled]
    elif n == 4:
        teams  = {shuffled[0]:'A', shuffled[1]:'A', shuffled[2]:'B', shuffled[3]:'B'}
        tlist  = [shuffled[:2], shuffled[2:]]
    elif n == 5:
        teams  = {shuffled[0]:'A', shuffled[1]:'A', shuffled[2]:'B', shuffled[3]:'B', shuffled[4]:'B'}
        tlist  = [shuffled[:2], shuffled[2:]]
    elif n == 6:
        teams  = {}
        for i, p in enumerate(shuffled):
            teams[p] = 'A' if i < 3 else 'B'
        tlist  = [shuffled[:3], shuffled[3:]]
    elif n == 7:
        teams  = {}
        for i, p in enumerate(shuffled):
            teams[p] = 'A' if i < 3 else 'B'
        tlist  = [shuffled[:3], shuffled[3:]]
    else:  # 8
        teams  = {}
        for i, p in enumerate(shuffled):
            teams[p] = 'A' if i < 4 else 'B'
        tlist  = [shuffled[:4], shuffled[4:]]
    return teams, tlist

# ── HTTP Routes ───────────────────────────────────────────────────────────────
@app.route('/')
def index():
    return send_file(os.path.join(BASE_DIR, 'index.html'))

@app.route('/api/register', methods=['POST'])
def register():
    d = request.json or {}
    name   = d.get('name','').strip()
    avatar = d.get('avatar','')
    if not name:
        return jsonify({'error':'الاسم مطلوب'}), 400
    uid = str(uuid.uuid4())
    users_db[uid] = {'name': name, 'avatar': avatar}
    return jsonify({'user_id': uid, 'name': name})

@app.route('/api/user/<uid>', methods=['GET'])
def get_user(uid):
    if uid in users_db:
        return jsonify({'ok': True, 'user': users_db[uid]})
    return jsonify({'ok': False}), 404

@app.route('/api/user/<uid>', methods=['PATCH'])
def update_user(uid):
    if uid not in users_db:
        return jsonify({'error':'not found'}), 404
    d = request.json or {}
    if 'name' in d and d['name'].strip():
        users_db[uid]['name'] = d['name'].strip()
    if 'avatar' in d:
        users_db[uid]['avatar'] = d['avatar']
    return jsonify({'ok': True, 'user': users_db[uid]})

@app.route('/api/servers', methods=['GET'])
def list_servers():
    out = []
    for sid, s in servers_db.items():
        out.append({
            'id': sid, 'name': s['name'],
            'players': len(s['players']),
            'max_players': s['max_players'],
            'status': s['status'],
            'has_password': bool(s['password']),
            'mode': s.get('mode','auto'),
            'spectators': len(s.get('spectators',[]))
        })
    return jsonify(out)

@app.route('/api/servers/create', methods=['POST'])
def create_server():
    d = request.json or {}
    name       = d.get('name','').strip()
    password   = d.get('password','')
    host_id    = d.get('user_id','')
    max_pl     = int(d.get('max_players', 8))
    mode       = d.get('mode','auto')   # auto/solo/2v2/...

    if not name:
        return jsonify({'error':'اسم الخادم مطلوب'}), 400

    # ✅ إصلاح: قبول user_id حتى لو غير موجود في الـ DB (إعادة تسجيل تلقائي)
    if host_id not in users_db:
        return jsonify({'error':'يجب تسجيل الدخول أولاً'}), 401

    sid = ''.join(random.choices(string.ascii_uppercase + string.digits, k=6))
    servers_db[sid] = {
        'name': name, 'password': password,
        'host_id': host_id,
        'players': [host_id],
        'spectators': [],
        'status': 'waiting',
        'max_players': max(2, min(8, max_pl)),
        'mode': mode,
        'created_at': datetime.now().isoformat()
    }
    return jsonify({'server_id': sid, 'name': name})

@app.route('/api/servers/join', methods=['POST'])
def join_server():
    d = request.json or {}
    sid      = d.get('server_id','')
    password = d.get('password','')
    uid      = d.get('user_id','')
    as_spec  = d.get('spectator', False)

    if sid not in servers_db: return jsonify({'error':'الخادم غير موجود'}), 404
    if uid not in users_db:   return jsonify({'error':'يجب تسجيل الدخول'}), 401

    srv = servers_db[sid]
    if srv['password'] and srv['password'] != password:
        return jsonify({'error':'كلمة المرور خاطئة'}), 403

    if as_spec:
        if uid not in srv['spectators']:
            srv['spectators'].append(uid)
    else:
        if srv['status'] == 'playing':
            return jsonify({'error':'اللعبة جارية'}), 400
        if len(srv['players']) >= srv['max_players']:
            return jsonify({'error':'الخادم ممتلئ'}), 400
        if uid not in srv['players']:
            srv['players'].append(uid)

    info = lambda p: {'id':p,'name':users_db[p]['name'],'avatar':users_db[p].get('avatar','')} \
                     if p in users_db else {'id':p,'name':'?','avatar':''}
    return jsonify({
        'success': True,
        'players': [info(p) for p in srv['players']],
        'spectator': as_spec
    })

# ── Socket helpers ────────────────────────────────────────────────────────────
def uname(uid): return users_db.get(uid,{}).get('name', uid)
def uav(uid):   return users_db.get(uid,{}).get('avatar','')

def broadcast_players(sid):
    if sid not in servers_db: return
    srv = servers_db[sid]
    info = lambda p: {'id':p,'name':uname(p),'avatar':uav(p)}
    emit('players_update', {
        'players':    [info(p) for p in srv['players']],
        'spectators': [info(p) for p in srv.get('spectators',[])],
        'host_id':    srv['host_id']
    }, room=sid)

# ── Socket events ─────────────────────────────────────────────────────────────
@socketio.on('join_personal_room')
def on_join_personal(data):
    uid = data.get('user_id')
    if uid: join_room(uid)

@socketio.on('join_server_room')
def on_join_server(data):
    sid = data.get('server_id')
    uid = data.get('user_id')
    join_room(sid)
    broadcast_players(sid)

@socketio.on('kick_player')
def on_kick(data):
    sid, hid, tid = data.get('server_id'), data.get('host_id'), data.get('target_id')
    if sid in servers_db:
        srv = servers_db[sid]
        if srv['host_id'] == hid and tid in srv['players']:
            srv['players'].remove(tid)
            emit('kicked', {'user_id': tid}, room=sid)
            broadcast_players(sid)

@socketio.on('start_game')
def on_start_game(data):
    sid = data.get('server_id')
    hid = data.get('host_id')
    if sid not in servers_db: return
    srv = servers_db[sid]
    if srv['host_id'] != hid: return

    players = srv['players']
    n = len(players)
    if n < 2:
        emit('error', {'msg':'يجب أن يكون هناك لاعبان على الأقل'}, room=sid)
        return

    deck = make_deck(n)
    hands, field, draw = deal(deck, n)

    order = players[:]
    random.shuffle(order)

    teams, tlist = make_teams(order, srv.get('mode','auto'))
    team_names = {}
    team_colors = {'A':'#4488ff','B':'#ff6644','C':'#44cc88','D':'#ffcc44'}
    for i, grp in enumerate(tlist):
        tid = chr(65+i)  # A, B, C …
        for p in grp:
            team_names[p] = f"الفريق {tid}"

    game = {
        'sid': sid, 'players': order,
        'hands':  {order[i]: hands[i] for i in range(n)},
        'field':  field,
        'draw':   draw,
        'banks':  {p: [] for p in order},
        'turn_idx': 0,
        'status': 'playing',
        'claim':  None,
        'teams':  teams,
        'tlist':  tlist,
        'tnames': team_names,
        'tcolors':team_colors,
        'start_time': datetime.now().isoformat(),
        'eaten_this_turn': False,   # هل أكل في هذه الجولة؟
    }
    games_db[sid] = game
    srv['status'] = 'playing'

    pnames   = {p: uname(p) for p in order}
    pavatars = {p: uav(p)   for p in order}

    for p in order:
        emit('game_started', {
            'your_hand':      game['hands'][p],
            'field':          field,
            'draw_count':     len(draw),
            'players':        order,
            'player_names':   pnames,
            'player_avatars': pavatars,
            'current_turn':   order[0],
            'your_id':        p,
            'teams':          teams,
            'tnames':         team_names,
            'tlist':          [[x for x in g] for g in tlist],
            'tcolors':        team_colors,
            'total_deck':     len(deck),
        }, room=p)

    # أرسل للمتفرجين
    for sp in srv.get('spectators',[]):
        emit('spectator_update', {
            'field': field, 'draw_count': len(draw),
            'players': order, 'player_names': pnames,
            'current_turn': order[0],
            'hands_count': {p: 7 for p in order}
        }, room=sp)

# ── auto-draw helper ──────────────────────────────────────────────────────────
def auto_draw(game, pid):
    drawn = []
    while len(game['hands'][pid]) < 7 and game['draw']:
        c = game['draw'].pop(0)
        game['hands'][pid].append(c)
        drawn.append(c)
    return drawn

def advance_turn(game):
    n = len(game['players'])
    game['turn_idx'] = (game['turn_idx'] + 1) % n
    game['eaten_this_turn'] = False
    nxt = game['players'][game['turn_idx']]
    drawn = auto_draw(game, nxt)
    return nxt, drawn

def pub_state(game):
    """Public game state for spectators / updates"""
    return {
        'field':       game['field'],
        'draw_count':  len(game['draw']),
        'current_turn': game['players'][game['turn_idx']],
        'hands_count': {p: len(game['hands'][p]) for p in game['players']},
        'banks_count': {p: len(game['banks'][p]) for p in game['players']},
    }

# ── CLAIM ─────────────────────────────────────────────────────────────────────
@socketio.on('claim_card')
def on_claim(data):
    sid       = data.get('server_id')
    uid       = data.get('user_id')
    hand_id   = data.get('hand_card')
    field_id  = data.get('field_card')

    if sid not in games_db: return
    g = games_db[sid]
    cur = g['players'][g['turn_idx']]
    if cur != uid:
        emit('error',{'msg':'ليس دورك'}, to=uid); return

    hcard = next((c for c in g['hands'][uid] if c['id']==hand_id), None)
    fcard = next((c for c in g['field']       if c['id']==field_id), None)
    if not hcard: emit('error',{'msg':'الورقة غير في يدك'}, to=uid); return
    if not fcard: emit('error',{'msg':'الورقة غير في الميدان'}, to=uid); return

    # مطابقة بالرقم فقط (الجوكر يطابق الكل)
    if hcard['rank'] != fcard['rank'] and hcard['rank'] != 'JOKER' and fcard['rank'] != 'JOKER':
        emit('error',{'msg':'الأرقام لا تتطابق'}, to=uid); return

    g['claim'] = {
        'pid': uid, 'hcard': hcard, 'fcard': fcard,
        'challengers': [], 'chal_cards': {}
    }
    g['hands'][uid] = [c for c in g['hands'][uid] if c['id'] != hand_id]

    emit('claim_announced', {
        'player_id':   uid,
        'player_name': uname(uid),
        'hand_card':   hcard,
        'field_card':  fcard
    }, room=sid)

# ── CHALLENGE ─────────────────────────────────────────────────────────────────
@socketio.on('challenge_claim')
def on_challenge(data):
    sid, uid, cid = data.get('server_id'), data.get('user_id'), data.get('card')
    if sid not in games_db: return
    g = games_db[sid]
    if not g['claim']: return
    cl = g['claim']
    if uid == cl['pid']: return

    # لا تعارض شريكك
    if g['teams'].get(uid) == g['teams'].get(cl['pid']) and g['teams'].get(uid, '').startswith('A') or \
       g['teams'].get(uid) == g['teams'].get(cl['pid']) and len(g['teams'].get(uid,'')) == 1:
        emit('error',{'msg':'لا تعارض شريكك!'}, to=uid); return

    card = next((c for c in g['hands'][uid] if c['id']==cid), None)
    if not card: return

    tr = cl['hcard']['rank']
    if card['rank'] != tr and card['rank'] != 'JOKER':
        emit('error',{'msg':'الورقة لا تطابق'}, to=uid); return

    cl['challengers'].append(uid)
    cl['chal_cards'][uid] = card
    g['hands'][uid] = [c for c in g['hands'][uid] if c['id'] != cid]

    emit('challenge_announced',{
        'player_id': uid, 'player_name': uname(uid), 'card': card
    }, room=sid)

# ── RESOLVE ───────────────────────────────────────────────────────────────────
@socketio.on('resolve_claim')
def on_resolve(data):
    sid, uid = data.get('server_id'), data.get('user_id')
    if sid not in games_db: return
    g = games_db[sid]
    cl = g['claim']
    if not cl or cl['pid'] != uid: return

    challengers = cl['challengers']
    winner = uid
    if len(challengers) == 0:
        won = [cl['hcard'], cl['fcard']]
    elif len(challengers) == 1:
        won = [cl['hcard'], cl['fcard'], cl['chal_cards'][challengers[0]]]
    else:
        won = [cl['hcard'], cl['fcard']] + list(cl['chal_cards'].values())

    # ✅ الأوراق الفائزة → بنك الفائز
    g['banks'][winner].extend(won)
    g['field'] = [c for c in g['field'] if c['id'] != cl['fcard']['id']]
    g['claim'] = None
    g['eaten_this_turn'] = True   # أكل في هذه الجولة

    # ✅ اللاعب يستمر في نفس دوره بعد الأكل (لا ننتقل)
    # نسحب له ورقة إذا يده < 7
    drawn = auto_draw(g, winner)

    all_done = all(len(g['hands'][p])==0 for p in g['players']) and not g['draw']
    if all_done:
        _end_game(sid, g); return

    hcount = {p: len(g['hands'][p]) for p in g['players']}
    emit('claim_resolved', {
        'winner':      winner,
        'winner_name': uname(winner),
        'won_cards':   won,
        'banks_count': {p: len(g['banks'][p]) for p in g['players']},
        'field':       g['field'],
        'draw_count':  len(g['draw']),
        'same_turn':   True,   # يستمر في دوره
        'current_turn': winner,
        'hands_count': hcount,
        'drawn':       drawn
    }, room=sid)

    for p in g['players']:
        u = {'hand': g['hands'][p]}
        if p == winner and drawn:
            u['drawn'] = drawn
        emit('your_hand', u, to=p)

    # تحديث المتفرجين
    srv = servers_db.get(sid,{})
    for sp in srv.get('spectators',[]):
        emit('spectator_update', pub_state(g), room=sp)

# ── MEYDANA (ميدنة) ──────────────────────────────────────────────────────────
@socketio.on('meydana')
def on_meydana(data):
    """اللاعب يضع ورقة من يده في الميدان وينتقل الدور"""
    sid, uid, cid = data.get('server_id'), data.get('user_id'), data.get('card_id')
    if sid not in games_db: return
    g = games_db[sid]
    cur = g['players'][g['turn_idx']]
    if cur != uid:
        emit('error',{'msg':'ليس دورك'}, to=uid); return

    card = next((c for c in g['hands'][uid] if c['id']==cid), None)
    if not card:
        emit('error',{'msg':'الورقة غير في يدك'}, to=uid); return

    g['hands'][uid] = [c for c in g['hands'][uid] if c['id'] != cid]
    g['field'].append(card)

    # انتقال الدور
    nxt, drawn = advance_turn(g)

    all_done = all(len(g['hands'][p])==0 for p in g['players']) and not g['draw']
    if all_done:
        _end_game(sid, g); return

    emit('meydana_done', {
        'player_id':   uid,
        'player_name': uname(uid),
        'card':        card,
        'field':       g['field'],
        'next_turn':   nxt,
        'draw_count':  len(g['draw']),
        'hands_count': {p: len(g['hands'][p]) for p in g['players']}
    }, room=sid)

    for p in g['players']:
        u = {'hand': g['hands'][p]}
        if p == nxt and drawn:
            u['drawn'] = drawn
        emit('your_hand', u, to=p)

# ── END TURN (ينهي دوره بدون أكل) ───────────────────────────────────────────
@socketio.on('end_turn')
def on_end_turn(data):
    sid, uid = data.get('server_id'), data.get('user_id')
    if sid not in games_db: return
    g = games_db[sid]
    cur = g['players'][g['turn_idx']]
    if cur != uid:
        emit('error',{'msg':'ليس دورك'}, to=uid); return

    nxt, drawn = advance_turn(g)

    all_done = all(len(g['hands'][p])==0 for p in g['players']) and not g['draw']
    if all_done:
        _end_game(sid, g); return

    hcount = {p: len(g['hands'][p]) for p in g['players']}
    emit('turn_changed', {
        'next_turn':   nxt,
        'draw_count':  len(g['draw']),
        'hands_count': hcount
    }, room=sid)

    for p in g['players']:
        u = {'hand': g['hands'][p]}
        if p == nxt and drawn:
            u['drawn'] = drawn
        emit('your_hand', u, to=p)

# ── GRAB BANK (هات بنكك) ─────────────────────────────────────────────────────
@socketio.on('grab_bank')
def on_grab_bank(data):
    """يسحب أعلى ورقة من بنك لاعب آخر (إذا البنك مكشوف)"""
    sid        = data.get('server_id')
    uid        = data.get('user_id')
    target_uid = data.get('target_id')

    if sid not in games_db: return
    g = games_db[sid]
    cur = g['players'][g['turn_idx']]
    if cur != uid:
        emit('error',{'msg':'ليس دورك'}, to=uid); return

    if target_uid not in g['banks'] or not g['banks'][target_uid]:
        emit('error',{'msg':'بنك الخصم فارغ'}, to=uid); return

    top_card = g['banks'][target_uid].pop()
    g['hands'][uid].append(top_card)

    emit('bank_grabbed', {
        'grabber_id':   uid,
        'grabber_name': uname(uid),
        'target_id':    target_uid,
        'target_name':  uname(target_uid),
        'card':         top_card,
        'banks_count':  {p: len(g['banks'][p]) for p in g['players']}
    }, room=sid)
    emit('your_hand', {'hand': g['hands'][uid]}, to=uid)

# ── BURY ─────────────────────────────────────────────────────────────────────
@socketio.on('bury_cards')
def on_bury(data):
    sid, uid, ids = data.get('server_id'), data.get('user_id'), data.get('card_ids',[])
    if sid not in games_db: return
    g = games_db[sid]
    to_bury = [c for c in g['field'] if c['id'] in ids]
    if not to_bury: return
    g['banks'][uid].extend(to_bury)
    g['field'] = [c for c in g['field'] if c['id'] not in ids]
    emit('cards_buried',{
        'player_id':   uid,
        'cards':       to_bury,
        'field':       g['field'],
        'banks_count': {p: len(g['banks'][p]) for p in g['players']}
    }, room=sid)

# ── SPECTATOR VIEW ────────────────────────────────────────────────────────────
@socketio.on('spectator_view_player')
def on_spec_view(data):
    sid, sp_uid, view_uid = data.get('server_id'), data.get('spectator_id'), data.get('view_id')
    if sid not in games_db: return
    g = games_db[sid]
    emit('spectator_hand', {
        'player_id':   view_uid,
        'player_name': uname(view_uid),
        'hand':        g['hands'].get(view_uid,[]),
        'bank':        g['banks'].get(view_uid,[])
    }, to=sp_uid)

# ── END GAME ─────────────────────────────────────────────────────────────────
def _end_game(sid, g):
    scores, details = {}, {}
    for p in g['players']:
        bank = g['banks'][p]
        pts  = sum(card_points(c['rank']) for c in bank)
        scores[p]  = pts
        details[p] = {
            'no_pts':   [c for c in bank if card_points(c['rank'])==0],
            'with_pts': [c for c in bank if card_points(c['rank'])>0],
            'total':    pts
        }

    ranked = sorted(scores.keys(), key=lambda p: scores[p], reverse=True)

    # نقاط الفرق
    team_scores = {}
    for p, t in g['teams'].items():
        team_scores[t] = team_scores.get(t, 0) + scores.get(p, 0)

    g['status'] = 'ended'
    if sid in servers_db:
        servers_db[sid]['status'] = 'waiting'

    emit('game_ended', {
        'scores':       scores,
        'details':      details,
        'ranking':      ranked,
        'pnames':       {p: uname(p) for p in g['players']},
        'pavatars':     {p: uav(p)   for p in g['players']},
        'top3':         ranked[:3],
        'teams':        g['teams'],
        'tnames':       g['tnames'],
        'tlist':        g['tlist'],
        'team_scores':  team_scores,
        'start_time':   g.get('start_time','')
    }, room=sid)

if __name__ == "__main__":
    socketio.run(app, host="0.0.0.0", port=5000)