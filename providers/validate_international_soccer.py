"""Validate each successfully refreshed competition before daily publication."""
import json
from providers.international_soccer import DEST, COMPETITIONS

def validate():
    index=json.loads((DEST/"index.json").read_text())
    failures=[]
    for label,(code,_) in COMPETITIONS.items():
        status=index["leagues"].get(label,{})
        if status.get("status")!="ok":
            failures.append(label)
            print(label, "unavailable:", status)
            continue
        folder=DEST/code
        stored=json.loads((folder/"tickets.json").read_text())
        for slate in ("current","next","previous"):
            feed=json.loads((folder/slate/"slate.json").read_text())
            assert feed["league"]==label and feed["schedule_status"]=="ok" and feed["teams"]
            games=feed["games"]; ids={g["game_id"] for g in games}
            assert len(ids)==len(games)
            for game in games:
                assert game["league"]==label
                for model in game["projections"].values():
                    probs=[model[k] for k in ("away_win_probability","draw_probability","home_win_probability")]
                    assert all(0<=p<=1 for p in probs) and abs(sum(probs)-1)<.00001
            groups=feed["ticket_groups"]
            if slate!="previous":
                assert groups==stored.get(feed["slate_date"],{}), f"{label} {slate} {feed['slate_date']}: ticket groups differ from archive"
            for category,tickets in groups.items():
                assert len(tickets)<=6
                for ticket in tickets:
                    legs=ticket["legs"]
                    assert len({l["game_id"] for l in legs})==len(legs)
                    if category.startswith("Straight Bets:"):
                        assert len(legs)==1 and legs[0]["odds"]>=-150
                    else:
                        assert 3<=len(legs)<=20 and ticket["d"]>=(101 if category.startswith("Lottos:") else 6)
            print(label,slate,"fixtures",len(games),"coverage",feed["coverage"],flush=True)
    if len(failures)==len(COMPETITIONS):raise RuntimeError("No validated soccer competition feeds")
    if failures:print("::warning::Unavailable competitions: "+", ".join(failures))

if __name__=="__main__":validate()
