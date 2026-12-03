import unittest
from providers.ncaa.baseball import outs, batting, pitching, team_block, unique_index, day

class BaseballTests(unittest.TestCase):
    def test_innings(self):
        self.assertEqual(outs('6.1'),19)
        self.assertEqual(outs('6.2'),20)
        self.assertIsNone(outs('6.3'))
    def test_batting(self):
        row={'ab':'4','h':'2','bb':'1','hbp':'0','sf':'0','tb':'5','hr':'1'}
        result=batting([row]);self.assertEqual(result['avg'],.5);self.assertAlmostEqual(result['obp'],.6);self.assertEqual(result['hr_game_pct'],100)
        self.assertIsNone(result['rbi'])
    def test_pitching(self):
        r=pitching([{'ip':'6.1','er':'2','h':'4','bb':'1','so':'7','hr_a':'1'}]);self.assertEqual(r['outs'],19);self.assertEqual(r['ip'],'6.1');self.assertAlmostEqual(r['era'],54/19);self.assertAlmostEqual(r['whip'],15/19)
    def test_missing_and_ties(self):
        r=team_block([{'away_id':'a','home_id':'b','away_runs':3,'home_runs':3}],'a');self.assertEqual(r['ties'],1);self.assertEqual(r['win_pct'],.5);self.assertIsNone(team_block([],'a')['rs_g'])
    def test_identity(self):
        r=unique_index({'1':{'name':'A Tigers','aliases':['Tigers']},'2':{'name':'B Tigers','aliases':['Tigers']}});self.assertNotIn('tigers',r);self.assertEqual(r['atigers'],'1')
        self.assertEqual(day('02/15/2026 1:00 PM'),'2026-02-15')
if __name__=='__main__':unittest.main()
