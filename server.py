import itertools
import json
import secrets
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RNG = secrets.SystemRandom()
LOCK = threading.RLock()
S = {}


def score(cards):
    """Comparable five/seven-card hand rank, including ace-low straights."""
    def five(hand):
        ranks = sorted(('23456789TJQKA'.index(c[0]) + 2 for c in hand), reverse=True)
        counts = Counter(ranks)
        groups = sorted(((n, r) for r, n in counts.items()), reverse=True)
        unique = sorted(counts)
        straight = 5 if unique == [2, 3, 4, 5, 14] else (max(unique) if len(unique) == 5 and max(unique)-min(unique) == 4 else 0)
        flush = len({c[1] for c in hand}) == 1
        if flush and straight: return (8, straight)
        if groups[0][0] == 4: return (7, groups[0][1], groups[1][1])
        if [g[0] for g in groups] == [3, 2]: return (6, groups[0][1], groups[1][1])
        if flush: return (5, *ranks)
        if straight: return (4, straight)
        if groups[0][0] == 3: return (3, groups[0][1], *sorted((r for r in ranks if r != groups[0][1]), reverse=True))
        if groups[0][0] == groups[1][0] == 2: return (2, *sorted([groups[0][1], groups[1][1]], reverse=True), groups[2][1])
        if groups[0][0] == 2: return (1, groups[0][1], *sorted((r for r in ranks if r != groups[0][1]), reverse=True))
        return (0, *ranks)
    return max(five(c) for c in itertools.combinations(cards, 5))


def log(player, action, amount=None):
    entry = {'player': player, 'action': action}
    if amount is not None: entry['amount'] = amount
    S['history'].append(entry)


def active(): return [i for i,p in enumerate(S['players']) if not p['folded']]
def able(): return [i for i in active() if S['players'][i]['stack'] > 0]
def pay(i, amount):
    p = S['players'][i]
    amount = min(amount, p['stack'])
    p['stack'] -= amount
    p['street_contribution'] += amount
    p['total_contribution'] += amount
    S['pot'] += amount


def settle():
    live = active()
    # Return the uncalled part of a bet before building side pots.
    totals = sorted((p['total_contribution'], i) for i,p in enumerate(S['players']))
    if totals[-1][0] > totals[-2][0]:
        refund = totals[-1][0] - totals[-2][0]
        p = S['players'][totals[-1][1]]
        p['stack'] += refund
        p['total_contribution'] -= refund
        S['pot'] -= refund
        log(p['name'], '退回未被跟注筹码', refund)
    S['showdown'] = len(live) > 1
    ranks = {i: score(S['players'][i]['hole'] + S['board']) for i in live} if S['showdown'] else {}
    levels = sorted({p['total_contribution'] for p in S['players'] if p['total_contribution']})
    prev = 0
    awards = Counter()
    for level in levels:
        participants = [i for i,p in enumerate(S['players']) if p['total_contribution'] >= level]
        pool = (level-prev)*len(participants)
        eligible = [i for i in participants if i in live]
        if not eligible: raise RuntimeError('No eligible side-pot player')
        best = max((ranks[i] for i in eligible), default=None) if ranks else None
        winners = [i for i in eligible if not ranks or ranks[i] == best]
        winners.sort(key=lambda i: (i-S['button_seat']-1) % 8)
        for n,i in enumerate(winners): awards[i] += pool//len(winners) + (n < pool%len(winners))
        prev = level
    S['awards'] = dict(awards)
    for i,amount in awards.items():
        S['players'][i]['stack'] += amount
        log(S['players'][i]['name'], '赢得底池', amount)
    S['settled_pot'] = S['pot']
    S['pot'] = 0
    S['complete'] = True
    S['to_act'] = None
    S['pending'] = []
    S['message'] = ' · '.join(S['players'][i]['name']+' 赢得 '+str(a) for i,a in awards.items())


def advance(after):
    if len(active()) == 1:
        settle()
        return
    S['pending'] = [i for i in S['pending'] if i in able()]
    # With no second player able to bet, only an outstanding call is meaningful.
    if len(able()) <= 1:
        S['pending'] = [i for i in S['pending'] if S['players'][i]['street_contribution'] < S['current_bet']]
    if S['pending']:
        S['to_act'] = min(S['pending'], key=lambda i:(i-after-1)%8)
        return
    if S['street'] == 'river':
        settle()
        return
    S['deck'].pop()  # burn
    count = 3 if S['street'] == 'preflop' else 1
    S['board'].extend(S['deck'].pop() for _ in range(count))
    S['street'] = {'preflop':'flop','flop':'turn','turn':'river'}[S['street']]
    log('牌桌', {'flop':'发翻牌','turn':'发转牌','river':'发河牌'}[S['street']])
    S['current_bet'] = 0
    S['last_raise'] = 2
    S['acted_since_raise'] = []
    for p in S['players']: p['street_contribution'] = 0
    S['pending'] = able() if len(able()) > 1 else []
    advance(S['button_seat'])


def act(i, kind, target=0):
    if S['complete'] or i != S['to_act']: raise ValueError('尚未轮到你行动')
    p = S['players'][i]
    call = max(0, S['current_bet']-p['street_contribution'])
    if kind == 'fold':
        p['folded'] = True
        p['last_action'] = '弃牌'
    elif kind == 'call':
        paid = min(call,p['stack'])
        pay(i,paid)
        p['last_action'] = ('跟注 '+str(paid)) if call else '过牌'
        if p['stack'] == 0: p['last_action'] += ' · 全下'
    elif kind == 'raise':
        maximum = p['stack']+p['street_contribution']
        minimum = S['current_bet']+S['last_raise']
        if i in S['acted_since_raise']: raise ValueError('短码全下未重新开放你的加注权')
        if not any(j != i for j in able()): raise ValueError('没有可继续下注的对手')
        if type(target) is not int or target > maximum or target <= S['current_bet']: raise ValueError('加注金额超出范围')
        if target < minimum and target != maximum: raise ValueError('最小加注到 '+str(minimum))
        increase = target-S['current_bet']
        if increase >= S['last_raise']:
            S['last_raise'] = increase
            S['acted_since_raise'] = []
            S['pending'] = [j for j in able() if j != i]
        else:
            S['pending'] = list(set(S['pending']) | {j for j in able() if j != i and S['players'][j]['street_contribution'] < target})
        pay(i,target-p['street_contribution'])
        S['current_bet'] = target
        p['last_action'] = ('下注 ' if target == increase else '加注到 ')+str(target)
        if p['stack'] == 0: p['last_action'] += ' · 全下'
    else: raise ValueError('未知行动')
    log(p['name'],p['last_action'])
    S['acted_since_raise'] = list(set(S['acted_since_raise']) | {i})
    S['pending'] = [j for j in S['pending'] if j != i]
    advance(i)


def bot(i):
    p = S['players'][i]
    call = max(0,S['current_bet']-p['street_contribution'])
    # Training profiles are approximations, not a solver or replicas of real players.
    aggression = {1:.20,2:.04,3:.16,4:.10,5:.24,6:.06,7:.12}[i]
    loose = {1:.03,2:-.12,3:.02,4:0,5:.10,6:.20,7:.02}[i]
    if S['street'] == 'preflop':
        a,b = sorted(('23456789TJQKA'.index(c[0])+2 for c in p['hole']),reverse=True)
        strength = (a+b-4)/30 + (.27 if a==b else 0) + (.06 if p['hole'][0][1]==p['hole'][1][1] else 0) + (.04 if a-b==1 else 0)
        if a == 14: strength += .05
        strength = min(.99,strength+loose)
        threshold = .48 if S['current_bet'] <= 2 else (.59 if S['current_bet'] <= 8 else .75)
        if call and strength < threshold and RNG.random() > aggression*.25: return ('fold',0)
        want_raise = strength > (.83 if S['current_bet'] > 2 else .55) and RNG.random() < (.55+aggression)
        target = RNG.choice([5,6]) if S['current_bet'] <= 2 else S['current_bet']*3+sum(q['street_contribution'] == S['current_bet'] for q in S['players'])*S['current_bet']
    else:
        # Estimate equity against random hands using only public cards and our own hand.
        known = set(p['hole']+S['board'])
        unseen = [r+s for r in '23456789TJQKA' for s in 'shdc' if r+s not in known]
        wins = 0
        opponents = len(active())-1
        for _ in range(70):
            draw = RNG.sample(unseen,5-len(S['board'])+opponents*2)
            board = S['board']+draw[:5-len(S['board'])]
            offset = 5-len(S['board'])
            theirs = [score(draw[offset+2*j:offset+2*j+2]+board) for j in range(opponents)]
            ours = score(p['hole']+board)
            best = max([ours]+theirs)
            if ours == best: wins += 1/(1+sum(v==ours for v in theirs))
        equity = wins/70
        odds = min(call,p['stack'])/(S['pot']+min(call,p['stack'])) if call else 0
        if call and equity+loose*.25 < odds+.09 and RNG.random() > aggression*.30: return ('fold',0)
        want_raise = (equity > .70 and RNG.random() < .55) or (call == 0 and RNG.random() < aggression/max(1,opponents))
        target = S['current_bet']+max(S['last_raise'],round(S['pot']*RNG.choice([.4,.65,.8])))
    maximum = p['stack']+p['street_contribution']
    if want_raise and i not in S['acted_since_raise'] and len(able()) > 1 and maximum > S['current_bet']:
        return ('raise',min(maximum,max(target,S['current_bet']+S['last_raise'])))
    return ('call',0)


def initialize():
    S.clear()
    S.update(complete=True, hand_number=0, button_seat=4, players=[
        {'seat': i, 'name': f'练习席 {i}' if i else '你', 'stack': 200}
        for i in range(8)
    ])
    next_hand()


def next_hand():
    if not S['complete']: raise ValueError('当前手牌尚未结束')
    S['hand_number'] += 1
    S['button_seat'] = (S['button_seat']+1)%8
    S.pop('settled_pot', None)
    S['deck'] = [r+s for r in '23456789TJQKA' for s in 'shdc']
    RNG.shuffle(S['deck'])
    S.update(board=[],pot=0,street='preflop',complete=False,showdown=False,awards={},message='',current_bet=2,last_raise=2,acted_since_raise=[])
    for p in S['players']:
        if p['stack'] == 0:
            p['stack'] = 200
        p.update(hole=[],folded=False,street_contribution=0,total_contribution=0,last_action='')
    S['history'] = []
    for _ in range(2):
        for n in range(1,9): S['players'][(S['button_seat']+n)%8]['hole'].append(S['deck'].pop())
    for offset,blind in [(1,1),(2,2)]:
        i = (S['button_seat']+offset)%8
        pay(i,blind)
        S['players'][i]['last_action'] = ('小盲 ' if blind==1 else '大盲 ')+str(blind)
        log(S['players'][i]['name'],S['players'][i]['last_action'])
    S['pending'] = able()
    advance((S['button_seat']+2)%8)


def public():
    result = {k:v for k,v in S.items() if k not in ['deck','players']}
    result['players'] = [{k:v for k,v in p.items() if k != 'hole'} | {'hole':p['hole'] if p['seat']==0 or (S['showdown'] and not p['folded']) else []} for p in S['players']]
    p = S['players'][0]
    result['to_call'] = min(p['stack'],max(0,S['current_bet']-p['street_contribution']))
    result['min_raise'] = S['current_bet']+S['last_raise']
    result['max_raise'] = p['stack']+p['street_contribution']
    result['can_raise'] = 0 not in S['acted_since_raise'] and len(able())>1 and result['max_raise']>S['current_bet']
    return result


class Handler(BaseHTTPRequestHandler):
    def valid_host(self):
        if self.headers.get('Host') in ('127.0.0.1:8878', 'localhost:8878'):
            return True
        self.reply('{}', 403)
        return False
    def log_message(self,*args): pass
    def reply(self,data,status=200,kind='application/json; charset=utf-8'):
        data = data.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type',kind)
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        if not self.valid_host(): return
        with LOCK:
            if self.path.split('?')[0] == '/api/state': self.reply(json.dumps(public(),ensure_ascii=False))
            elif self.path.split('?')[0] in ['/','/table.html']: self.reply((ROOT/'table.html').read_text(encoding='utf-8'),kind='text/html; charset=utf-8')
            else: self.reply('{}',404)
    def do_POST(self):
        if not self.valid_host(): return
        if self.headers.get('Origin') not in [None,'http://127.0.0.1:8878','http://localhost:8878']:
            self.reply('{}',403)
            return
        with LOCK:
            try:
                if self.path != '/api/action': raise ValueError('未知接口')
                size = int(self.headers.get('Content-Length','0'))
                if not 1 <= size <= 2048: raise ValueError('请求过大')
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict): raise ValueError('请求格式错误')
                if data.get('hand') != S['hand_number']: raise ValueError('牌局已更新，请重新选择')
                if data.get('kind') == 'next': next_hand()
                else: act(0,data.get('kind'),data.get('target',0))
                self.reply(json.dumps(public(),ensure_ascii=False))
            except (ValueError,TypeError) as error: self.reply(json.dumps({'error':str(error)},ensure_ascii=False),400)


def worker():
    while True:
        time.sleep(.85)
        with LOCK:
            if not S['complete'] and S['to_act'] != 0:
                i = S['to_act']
                kind,target = bot(i)
                act(i,kind,target)


if __name__ == '__main__':
    initialize()
    threading.Thread(target=worker, daemon=True).start()
    print('Poker table: http://127.0.0.1:8878',flush=True)
    ThreadingHTTPServer(('127.0.0.1',8878),Handler).serve_forever()
