"""Boxing-only probabilities, trained on chronological, verified fight results."""
from collections import Counter, defaultdict
import math

METHODS = ('KO/TKO', 'Decision')
MIN_SAMPLE = 150
MIN_FIGHTER = 3
PRIOR = 8


def ordered(history):
    return sorted(history, key=lambda f: (f['scheduled_time'], f['id']))


def method_examples(history):
    decisive = [f for f in ordered(history) if f.get('winner') in ('a', 'b')]
    known = [f for f in decisive if f.get('method') in METHODS]
    return known if decisive and len(known) >= .9 * len(decisive) else []


def identities(f):
    s = f['winner']
    return f['fighter_' + s + '_id'], f['fighter_' + ('b' if s == 'a' else 'a') + '_id']


def observe(counts, f):
    winner, loser = identities(f)
    y = int(f['method'] == 'KO/TKO')
    for k in (('win', winner), ('loss', loser)):
        counts[k][0] += y
        counts[k][1] += 1


def individual(counts, winner, loser, base):
    # Winner's stoppage ability and opponent's stoppage vulnerability.
    # Low-sample profiles shrink toward the boxing-only population rate.
    w, l = counts.get(('win', winner), (0, 0)), counts.get(('loss', loser), (0, 0))
    if max(w[1], l[1]) < MIN_FIGHTER:
        return None
    p = [(x[0] + PRIOR * base) / (x[1] + PRIOR) for x in (w, l)]
    logit = lambda x: math.log(x / (1 - x))
    z = logit(p[0]) + logit(p[1]) - logit(base)
    return 1 / (1 + math.exp(-z))


def train_methods(history):
    h = method_examples(history)
    n = len(h)
    status = {'samples': n, 'validated': False}
    if n < MIN_SAMPLE:
        return None, status
    cut = int(n * .8)
    counts = defaultdict(lambda: [0, 0])
    for f in h[:cut]:
        observe(counts, f)
    base = (1 + sum(f['method'] == 'KO/TKO' for f in h[:cut])) / (cut + 2)
    scores = []
    for f in h[cut:]:
        p = individual(counts, *identities(f), base)
        if p is not None:
            y = int(f['method'] == 'KO/TKO')
            scores.append(((p-y)**2, (base-y)**2))
        # Holdout stays frozen: no future records influence earlier predictions.
    if len(scores) < 30:
        return None, {**status, 'test_samples': len(scores)}
    brier, baseline = (sum(s[i] for s in scores)/len(scores) for i in (0, 1))
    status.update(test_samples=len(scores), brier=brier, pooled_brier=baseline, validated=brier < baseline)
    if not status['validated']:
        return None, status
    counts.clear()
    for f in h:
        observe(counts, f)
    base = (1 + sum(f['method'] == 'KO/TKO' for f in h)) / (n + 2)
    return (counts, base), status


def project_methods(f, draw, pooled, model):
    """Unconditional four-way method probabilities; preserve draw mass."""
    if draw is None or f.get('win_probability_a') is None:
        return
    if not 0 <= draw <= 1:
        return
    a = f['win_probability_a']
    f.update(draw_probability=draw, win_probability_a=a*(1-draw),
             win_probability_b=(1-a)*(1-draw), win_model_status='Unconditional win probabilities; observed draw rate')
    if pooled is None and model is None:
        return
    methods, labels = {}, []
    for side, other in (('a','b'), ('b','a')):
        p = individual(model[0], f['fighter_'+side+'_id'], f['fighter_'+other+'_id'], model[1]) if model else None
        labels.append('individualized' if p is not None else 'pooled')
        if p is None:
            if pooled is None:
                return
            p = pooled
        win = f['win_probability_'+side]
        name = f['fighter_'+side]
        methods[name+' by KO/TKO'] = win*p
        methods[name+' by Decision'] = win*(1-p)
    f['method_probabilities'] = methods
    f['method_model_status'] = 'Boxing holdout-validated method model (' + ', '.join(labels) + ')'


def format_key(f):
    n, gender = f.get('scheduled_rounds'), f.get('gender')
    # Unknown gender/format is not silently merged into a known cohort.
    return (n, gender) if type(n) is int and 1 <= n <= 12 and gender in ('men','women') else None


def fit_rounds(history):
    """Conditional KO round distribution, validated versus uniform on holdout."""
    groups = defaultdict(list)
    for f in ordered(history):
        key = format_key(f)
        if key and f.get('winner') in ('a','b') and f.get('method') == 'KO/TKO':
            groups[key].append(f)
    models = {}
    for key, fs in groups.items():
        n = key[0]
        rounds = [f['finish_round'] for f in fs if type(f.get('finish_round')) is int and 1 <= f['finish_round'] <= n]
        if len(rounds) < MIN_SAMPLE or len(rounds) < .9*len(fs):
            continue
        cut = int(len(rounds)*.8)
        c = Counter(rounds[:cut])
        prob = [(c[i]+1)/(cut+n) for i in range(1,n+1)]
        loss = -sum(math.log(prob[r-1]) for r in rounds[cut:]) / (len(rounds)-cut)
        if loss >= math.log(n):
            continue
        c = Counter(rounds)
        models[key] = [(c[i]+1)/(len(rounds)+n) for i in range(1,n+1)]
    return models


def fit_durations(history, rate_model):
    groups = defaultdict(list)
    for f in ordered(history):
        key = format_key(f)
        if key:
            groups[key].append(f)
    models = {}
    for key, fs in groups.items():
        n = key[0]
        durations = [f['duration_rounds'] for f in fs if isinstance(f.get('duration_rounds'), (int,float)) and 0 <= f['duration_rounds'] <= n]
        if len(durations) < MIN_SAMPLE or len(durations) < .9*len(fs):
            continue
        # Full duration includes draws and excludes early technical decisions.
        distance, _ = rate_model([int(d == n) for d in durations])
        totals, unders = {}, {}
        for i in range(n):
            line = i+.5
            p, _ = rate_model([int(d > line) for d in durations])
            if p is not None and not any(d == line for d in durations):
                totals[str(line)] = p
                unders[str(line)] = 1-p
        models[key] = (distance, totals, unders)
    return models


def project_timing(f, rounds, durations):
    key = format_key(f)
    distance, totals, unders = durations.get(key, (None, {}, {}))
    f['round_totals'] = totals
    f['round_totals_under'] = unders
    if distance is not None:
        f['distance_probability'] = distance
    dist = rounds.get(key)
    methods = f.get('method_probabilities', {})
    if not dist or not methods:
        return
    probabilities = {}
    for side in ('a','b'):
        name = f['fighter_'+side]
        p = methods.get(name+' by KO/TKO')
        if p is None:
            return
        for i, share in enumerate(dist, 1):
            probabilities[name+' wins in round '+str(i)] = p*share
    for i in range(1,len(dist)+1):
        probabilities['Either fighter wins in round '+str(i)] = sum(probabilities[f['fighter_'+side]+' wins in round '+str(i)] for side in ('a','b'))
    f['round_probabilities'] = probabilities
