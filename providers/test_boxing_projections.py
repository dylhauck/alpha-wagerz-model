"""Synthetic regression fixtures; no synthetic data is published by production code."""
import re
import unittest
from providers.boxing_projections import train_methods, project_methods, fit_rounds, fit_durations, project_timing
from providers.boxing_quotes import parse_quotes


def fight(i, method='KO/TKO', **extra):
    return dict(id=str(i),scheduled_time=f'{i:05}',fighter_a='A Boxer',fighter_b='B Boxer',
                fighter_a_id='aboxer',fighter_b_id='bboxer',winner='a',method=method,
                scheduled_rounds=12,gender='men',**extra)


def rate(rows):
    return (sum(rows)+1)/(len(rows)+2), {'validated':True}


class BoxingProjectionTests(unittest.TestCase):
    def test_individualized_holdout_and_mass(self):
        history = [fight(i,'KO/TKO' if i%2==0 else 'Decision') for i in range(240)]
        for i,f in enumerate(history):
            if i%2:f['winner']='b'
        model,status = train_methods(history)
        self.assertTrue(status['validated'])
        f=fight(300);f['win_probability_a']=.5
        project_methods(f,.04,.5,model)
        p=f['method_probabilities']
        self.assertGreater(p['A Boxer by KO/TKO'],p['B Boxer by KO/TKO'])
        self.assertAlmostEqual(sum(p.values())+.04,1)
        self.assertAlmostEqual(p['A Boxer by KO/TKO']+p['A Boxer by Decision'],.48)

    def test_missing_draw_and_small_sample(self):
        self.assertIsNone(train_methods([fight(1)])[0])
        f=fight(300);f['win_probability_a']=.6
        project_methods(f,None,.5,None)
        self.assertNotIn('method_probabilities',f)

    def test_missing_methods_do_not_become_decisions(self):
        self.assertIsNone(train_methods([fight(i, None if i%2 else 'KO/TKO') for i in range(240)])[0])

    def test_round_distribution_mass_and_length(self):
        h=[fight(i,finish_round=2 if i%5 else 12) for i in range(240)]
        rounds=fit_rounds(h)
        self.assertEqual(len(rounds[(12,'men')]),12)
        f=fight(300);f['win_probability_a']=.6
        project_methods(f,.04,.5,None)
        project_timing(f,rounds,{})
        p=f['round_probabilities']
        self.assertAlmostEqual(sum(p[f'A Boxer wins in round {i}'] for i in range(1,13)),f['method_probabilities']['A Boxer by KO/TKO'])
        self.assertNotIn('A Boxer wins in round 13',p)
        self.assertNotIn('distance_probability',f)
        self.assertEqual(f['round_totals'],{})

    def test_duration_counts_draw_and_rejects_exact_boundary(self):
        h=[fight(i,duration_rounds=12 if i%2 else 2.5) for i in range(200)]
        for i,f in enumerate(h):
            if i%2:f['winner']='draw'
        durations=fit_durations(h,rate)
        f=fight(300);project_timing(f,{},durations)
        self.assertAlmostEqual(f['distance_probability'],.5)
        self.assertNotIn('2.5',f['round_totals'])
        self.assertAlmostEqual(f['round_totals']['3.5']+f['round_totals_under']['3.5'],1)
        f['gender']=None;f.pop('distance_probability');project_timing(f,{},durations)
        self.assertNotIn('distance_probability',f)

    def test_quotes(self):
        f=fight(1);f.update(win_probability_a=.5,win_probability_b=.45,draw_probability=.05,
            distance_probability=.4,round_totals={'7.5':.6},round_totals_under={'7.5':.4},
            method_probabilities={'A Boxer by KO/TKO':.3},round_probabilities={'A Boxer wins in round 12':.02})
        item={'id':'1','bookmakers':{'TestBook':[
            {'name':'ML','odds':[{'home':-110,'away':-110}]},
            {'name':'ML','odds':[{'home':-110,'away':110,'draw':800}]},
            {'name':'Spread','odds':[{'hdp':-3.5,'home':-110,'away':-110}]},
            {'name':'Totals','odds':[{'hdp':7.5,'over':-110,'under':-110}]},
            {'name':'Fight to Go the Distance','odds':[{'yes':120,'no':-140}]},
            {'name':'Method of Victory','odds':[{'label':'A Boxer by KO/TKO','price':250},{'label':'KO/TKO (1)','price':250}]},
            {'name':'Round Betting','odds':[{'label':'A Boxer wins in round 12','price':1500},{'label':'A Boxer wins in round 13','price':1500}]},
        ]}}
        q=parse_quotes(f,item,['TestBook'],american=lambda x:x,bookmaker_items=lambda x,b:x['bookmakers'].items(),market_name=lambda m:m['name'],market_rows=lambda m:m['odds'],norm=lambda s:re.sub('[^a-z0-9]','',str(s).lower()))
        by={r['pick']:r for r in q}
        self.assertEqual(by['A Boxer -3.5']['probability'],None)
        self.assertIn('B Boxer +3.5',by)
        self.assertAlmostEqual(by['A Boxer ML (2-way)']['probability'], .5 / (1 - .05))
        self.assertEqual(by['A Boxer ML']['probability'],.5)
        self.assertEqual(by['Goes the distance — Yes']['probability'],.4)
        self.assertEqual(by['A Boxer by KO/TKO']['probability'],.3)
        self.assertEqual(by['A Boxer wins in round 12']['probability'],.02)
        self.assertNotIn('A Boxer wins in round 13',by)
        self.assertNotIn('KO/TKO (1)',by)
        self.assertEqual(by['Under 7.5 rounds']['probability'],.4)

if __name__=='__main__':unittest.main()
