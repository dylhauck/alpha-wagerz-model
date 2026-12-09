import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from scripts.previous_slate import period_selections
from scripts.r2_publish import publish, restore, owns
from scripts.r2_seed import digest


class ArchiveTests(unittest.TestCase):
    def test_null_period_moneyline_preserves_model_probabilities(self):
        raw={"projection":{"periods":{"1H":{"away_win_probability":45,
            "home_win_probability":55,"away_score":35,"home_score":38}}},
            "period_markets.json":{"games":[{"periods":{"1H":{"moneyline":None,
                "spread":None,"total":None}}}]}}
        picks=period_selections(raw,"Away","Home","ncaa-basketball")
        self.assertEqual(len(picks),2)
        self.assertEqual([p["probability"] for p in picks],[.45,.55])
        self.assertTrue(all(p["odds"] is None for p in picks))
        raw["period_markets.json"]["games"][0]["periods"]["1H"]["moneyline"]={"away":120,"home":-140}
        self.assertEqual([p["odds"] for p in period_selections(raw,"Away","Home","ncaa-basketball")],[120,-140])


class PublicationSafetyTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/"data"
        self.root.mkdir()
        self.key="nba/slate.json"
        self.file=self.root/self.key
        self.file.parent.mkdir()
        self.good=b'{"games":[{"id":"old"}]}'
        self.file.write_bytes(self.good)
        self.entry={"key":f"objects/nba/{digest(self.good)}/{self.key}",
                    "bytes":len(self.good),"sha256":digest(self.good)}
        self.manifest={"version":1,"sport":"nba","files":{self.key:self.entry}}
        self.client=unittest.mock.Mock()

    def test_invalid_json_never_replaces_manifest(self):
        self.file.write_text('{"games":NaN}')
        with patch("scripts.r2_publish.current",return_value=(self.manifest,"etag")):
            with self.assertRaises(ValueError):
                publish(self.client,self.root,"nba")
        self.client.put_object.assert_not_called()

    def test_missing_file_never_replaces_manifest(self):
        other=self.root/"nba/teams.json"
        other.write_text("[]")
        self.file.unlink()
        with patch("scripts.r2_publish.current",return_value=(self.manifest,"etag")):
            with self.assertRaises(ValueError):
                publish(self.client,self.root,"nba")
        self.client.put_object.assert_not_called()

    def test_corrupt_remote_data_does_not_overwrite_local(self):
        with patch("scripts.r2_publish.current",return_value=(self.manifest,"etag")), patch("scripts.r2_publish.read",return_value=b"corrupt"):
            with self.assertRaises(ValueError):
                restore(self.client,self.root,"nba")
        self.assertEqual(self.file.read_bytes(),self.good)

    def test_remote_failure_does_not_overwrite_local(self):
        with patch("scripts.r2_publish.current",return_value=(self.manifest,"etag")), patch("scripts.r2_publish.read",side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                restore(self.client,self.root,"nba")
        self.assertEqual(self.file.read_bytes(),self.good)

    def test_failed_upload_never_advances_live_pointer(self):
        self.file.write_text('{"games":[]}')
        with patch("scripts.r2_publish.current",return_value=(self.manifest,"etag")), patch("scripts.r2_publish.put_immutable",side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                publish(self.client,self.root,"nba")
        self.client.put_object.assert_not_called()

    def test_sport_scope(self):
        self.assertTrue(owns("ncaa-basketball","ncaa/basketball/slate.json"))
        self.assertFalse(owns("ncaa-basketball","ncaa/football/slate.json"))
        self.assertFalse(owns("nba","nba/../nfl/slate.json"))

if __name__=="__main__":
    unittest.main()
