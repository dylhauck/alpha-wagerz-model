"""Offline tests: synthetic data only, not a claim of live API verification."""
import unittest
from datetime import datetime, timedelta, timezone
from collections import Counter
from unittest.mock import patch
import pandas as pd
from providers.wnba.update import (FIELDS, CENTRAL, prepare_players, stats_block,
    player_directory, period_games, train_scores, first_history, game_products,
    team_stats, slates, historical_directory)


def player_row(game_id, pid, team, opponent, year, points, starter=True, dnp=False):
    d={'game_id':str(game_id),'athlete_id':pid,'team_id':team,'opponent_team_id':opponent,
       'season':year,'game_date':datetime(year,6,1).date(),'starter':starter,'did_not_play':dnp}
    d.update({v:0 for v in FIELDS.values()})
    d.update(minutes=30 if not dnp else 0,points=points,field_goals_made=points//2,field_goals_attempted=10)
    return d

class WNBATests(unittest.TestCase):
    def test_regular_player_career_and_dnp(self):
        raw=pd.DataFrame([player_row(1,123,10,20,2024,10),player_row(2,123,10,20,2025,14),player_row(3,123,30,20,2026,18),player_row(4,123,30,20,2026,0,dnp=True)])
        players=prepare_players(raw)
        roster=[{'player_id':123,'player_name':'Synthetic Player','team_id':'30','team':'NEW','team_name':'Synthetic','position':'G','position_group':'G','number':'1'}]
        rows,_=player_directory(roster,players,2026)
        p=rows[0];self.assertEqual(p['team'],'NEW');self.assertEqual(p['career']['games'],3)
        self.assertEqual(p['current_season']['games'],1);self.assertEqual(p['last_season']['per_game']['pts'],14)
        self.assertEqual(p['career']['totals']['pts'],42)
    def test_missing_stats_not_invented(self):
        f=prepare_players(pd.DataFrame([player_row(1,123,10,20,2026,10)]))
        f['stl']=float('nan');b=stats_block(f,2026)
        self.assertNotIn('stl',b['totals']);self.assertNotIn('stl',b['per_game'])
    def test_period_score_reconciliation_and_overtime(self):
        # Synthetic game with 4 regulation periods, then OT.
        team=pd.DataFrame([{'game_id':'1','team_id':'10','pts':10},{'game_id':'1','team_id':'20','pts':12}])
        plays=pd.DataFrame([{'game_id':'1','team_id':t,'period_number':r,'scoring_play':True,
            'score_value':2 if t==10 or r<5 else 4,'home_team_id':20,'away_team_id':10} for t in (10,20) for r in range(1,6)])
        p=period_games(plays,team)
        self.assertEqual(p['1']['Q1'],(2,2));self.assertEqual(p['1']['2H'],(4,4))
        self.assertEqual(period_games(plays.iloc[:-1],team),{})
    def test_first_basket_excludes_first_free_throw(self):
        players=prepare_players(pd.DataFrame([player_row(1,pid,10 if pid<=5 else 20,20 if pid<=5 else 10,2026,8) for pid in range(1,11)]))
        p=pd.DataFrame([{'game_id':'1','sequence_number':i,'period_number':1,'shooting_play':True,'scoring_play':True,'score_value':v,'athlete_id_1':pid,'team_id':10,'type_text':t} for i,v,pid,t in [(1,1,1,'Free Throw'),(2,2,2,'Jump Shot')]])
        opening,last,count=first_history(p,players)
        self.assertEqual(count,1);self.assertEqual(opening['baskets']['2'],1);self.assertEqual(opening['baskets']['1'],0)
        self.assertEqual(len(last['10'][1]),5)
    def test_train_wnba_baseline_uses_measured_errors(self):
        rows=[];start=datetime(2025,5,1).date()
        for i in range(120):
            a,h=('10','20') if i%2==0 else ('20','10')
            rows.extend([{'game_id':str(i),'game_date':start+timedelta(days=i),'team_id':a,'team_home_away':'away','pts':76+(i%9)},
                         {'game_id':str(i),'game_date':start+timedelta(days=i),'team_id':h,'team_home_away':'home','pts':80+(i%7)}])
        forecast,report=train_scores(pd.DataFrame(rows),{})
        q=forecast('10','20','Full Game');self.assertGreater(q['margin_sd'],0)
        self.assertAlmostEqual(q['away_win_probability']+q['home_win_probability'],100)
        self.assertIsNone(forecast('10','999','Full Game'));self.assertIsNone(forecast('10','20','Q1'))
        self.assertGreater(report['Full Game']['residual_samples'],50)
    @patch('providers.wnba.update.fetch')
    def test_empty_offseason_not_fake_slate(self,get):
        get.return_value={'events':[]}
        self.assertEqual(slates({}),[[],[]])
    @patch('providers.wnba.update.fetch')
    def test_scoreboard_uses_single_dates(self,get):
        get.return_value={'events':[]}
        self.assertEqual(slates({}),[[],[]])
        self.assertTrue(all(len(c.args[1]['dates'])==8 for c in get.call_args_list))
    def test_historical_directory_survives_empty_roster(self):
        row=player_row(1,123,10,20,2026,10)
        row.update(athlete_display_name='Synthetic Player',athlete_position_abbreviation='G')
        players=prepare_players(pd.DataFrame([row]))
        directory=historical_directory([],players,{'10':{'abbr':'TST','name':'Synthetic Team'}},2026)
        self.assertEqual(directory[0]['player_id'],123)
        self.assertEqual(directory[0]['roster_source'],'Most recent regular-season appearance')
        self.assertEqual(player_directory(directory,players,2026)[0][0]['current_season']['games'],1)
    def test_first_basket_no_unverified_roster_or_injury(self):
        d=datetime.now(CENTRAL).date().isoformat()
        g={'game_id':'1','game_date':d,'away_team_id':'10','home_team_id':'20','away_team':'A','home_team':'B'}
        result,match,basket=game_products(g,[],{},2026,lambda *_:None,[],False,set(),{}, {},100)
        self.assertEqual(result['player_projections'],{'away':[],'home':[]});self.assertEqual(basket['players'],[])

if __name__=='__main__':unittest.main()
