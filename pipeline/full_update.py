from time import perf_counter
from model.nhl.build_nhl import build_nhl
from providers.nhl.live_markets import build_nhl_live_markets

#MLB
from graphics.create_weather_graphic import create_weather_graphic
from model.nfl.injury_context import build_nfl_injury_context
from providers.mlb.mlb_reference import build_reference_files
from providers.mlb.mlb_players import build_player_reference
from providers.mlb.statcast import (
    get_statcast_batter_events,
    get_statcast_season_events,
    get_statcast_longterm_events,
)
from providers.mlb.weather import build_weather_file
from providers.mlb.pitch_mix import build_pitch_mix
from scripts.mlb.update_today import main as update_today
from model.mlb.attach_weather import attach_weather_to_games
from model.mlb.hitter_metrics import build_hitter_metrics
from model.mlb.pitcher_metrics import build_pitcher_metrics
from model.mlb.hitter_pitch_type_metrics import build_hitter_pitch_type_metrics
from model.mlb.attach_pitcher_metrics import attach_pitcher_metrics_to_games
from model.mlb.attach_pitch_type_matchups import attach_pitch_type_matchups
from model.mlb.attach_hitter_metrics import attach_hitter_metrics_to_games
from model.mlb.enrich_players import enrich_players_in_games
from model.mlb.rankings import build_rankings
from model.mlb.build_all_games import build_all_games
from model.mlb.validate_pipeline import validate_pipeline
from model.mlb.team_offense_metrics import build_team_offense_metrics
from model.mlb.attach_team_context import attach_team_context
from google_sheets.update_full_slate import update_full_slate_sheets
from model.mlb.bullpen_metrics import build_bullpen_metrics
from model.mlb.attach_bullpen_context import attach_bullpen_context
from model.mlb.validate_model_features import validate_model_features
from model.mlb.pitch_arsenal_metrics import build_pitch_arsenal_metrics
from model.mlb.zone_allowed_metrics import build_zone_allowed_metrics
from model.mlb.save_history import save_daily_history
from model.mlb.publish_to_web import publish_to_web
from providers.mlb.standings import build_team_context_file
from model.mlb.attach_team_standings import attach_team_standings
from model.mlb.attach_game_times import attach_game_times
from model.mlb.export_hr_graphic_data import export_hr_graphic_data
from graphics.create_hr_targets_graphic import create_graphic
from model.mlb.export_game_projections import export_game_projections
from providers.mlb.market import build_market_lines
from providers.mlb.espn_injuries import build_injury_report
from pipeline.tomorrow_update import run_tomorrow_update

# NFL
from providers.nfl.nfl_data import build_all_nfl_data
from providers.nfl.nfl_matchups import build_nfl_matchups
from providers.nfl.nfl_injuries import build_nfl_injuries
from providers.nfl.nfl_weather import build_nfl_weather
from providers.nfl.nfl_market import build_nfl_market
from model.nfl.team_metrics import build_team_metrics
from model.nfl.team_rankings import build_nfl_team_rankings
from model.nfl.player_metrics import build_nfl_player_metrics
from model.nfl.matchup_metrics import build_nfl_matchup_metrics
from model.nfl.game_projections import build_nfl_game_projections
from model.nfl.player_projections import build_nfl_player_projections
from model.nfl.edge_engine import build_nfl_edges
from providers.nfl.nfl_player_props import build_nfl_player_props
from model.nfl.player_prop_edges import build_nfl_player_prop_edges
from providers.nfl.nfl_odds import build_nfl_odds
from providers.nfl.nfl_period_markets import build_nfl_period_markets
from model.nfl.rankings import build_nfl_rankings
from model.nfl.touchdown_projections import build_touchdown_projections
from model.nfl.period_projections import build_nfl_period_projections

# NBA
from providers.nba.nba_data import build_nba_data
from providers.nba.nba_players import main as build_nba_players
from model.nba.player_stats import main as build_nba_player_stats
from model.nba.team_stats import main as build_nba_team_stats
from providers.nba.nba_markets import build_nba_markets
from model.nba.team_rankings import build_nba_team_rankings
from model.nba.player_matchups import main as build_nba_player_matchups
from model.nba.first_basket import build_first_basket
from model.nba.betting_projections import build_nba_betting_projections
from model.nba.build_nba_period_projections import main as build_nba_period_projections
from providers.nba.nba_live_markets import main as build_nba_live_markets
from providers.nba.nba_future_pipeline import main as build_nba_future_pipeline
from providers.nba.nba_injuries import build_nba_injuries

def format_duration(seconds):
    minutes, seconds = divmod(seconds, 60)
    return f"{int(minutes)}m {seconds:.2f}s" if minutes >= 1 else f"{seconds:.2f}s"


def timed(label, func, *args, **kwargs):
    start = perf_counter()
    try:
        return func(*args, **kwargs)
    finally:
        print(f"⏱️ {label}: {format_duration(perf_counter() - start)}", flush=True)


def run_mlb_update():
    print("\n📚 Reference data", flush=True)
    timed("build_reference_files", build_reference_files)
    timed("build_player_reference", build_player_reference)

    print("\n🗓️ Slate / lineups", flush=True)
    timed("update_today", update_today)
    # No MLB games in the offseason: do not load millions of Statcast
    # pitches or rebuild season metrics on every daily update. This is
    # independent of the other three sports and keeps the unified job alive.
    import json
    from pathlib import Path
    slate_path = Path("data/raw/mlb/todays_slate.json")
    if slate_path.exists():
        with slate_path.open(encoding="utf-8") as handle:
            slate = json.load(handle)
        if isinstance(slate, list) and not slate:
            print("⚾ No MLB games on today's slate; skipping expensive MLB "
                  "Statcast and metrics rebuild. Existing historical data is preserved.",
                  flush=True)
            return
    timed("build_team_context_file", build_team_context_file)

    print("\n🏥 Injury report", flush=True)
    timed("build_injury_report", build_injury_report)

    print("\n📊 Statcast", flush=True)
    print("\n📊 Pulling Last 30 Days Statcast...", flush=True)
    timed("get_statcast_batter_events", get_statcast_batter_events)
    print("\n📊 Pulling Current Season Statcast...", flush=True)
    timed("get_statcast_season_events", get_statcast_season_events)
    print("\n📊 Pulling Long-Term Statcast...", flush=True)
    timed("get_statcast_longterm_events", get_statcast_longterm_events)

    print("\n🌤️ Weather", flush=True)
    timed("build_weather_file", build_weather_file)

    print("\n⚾ Metrics (sequential hitter/pitcher groups; reduced peak RAM)", flush=True)
    import subprocess
    import sys

    # Run each expensive metric in its own process. The previous hitter worker
    # retained the entire season-sized DataFrame after writing its CSV, then
    # started another metric without releasing the worker's peak memory.
    metric_groups = {
        "hitter": ("build_hitter_metrics", "build_hitter_pitch_type_metrics",
                   "build_team_offense_metrics"),
        "pitcher": ("build_pitcher_metrics", "build_pitch_mix",
                    "build_pitch_arsenal_metrics", "build_zone_allowed_metrics",
                    "build_bullpen_metrics"),
    }
    for group, metrics in metric_groups.items():
        for name in metrics:
            print(f"▶️ Starting MLB {name} isolated worker", flush=True)
            result = subprocess.run(
                [sys.executable, "-u", "-m", "pipeline.full_update",
                 "--metric", name],
                check=False,
            )
            if result.returncode:
                raise RuntimeError(f"MLB {name} failed (exit={result.returncode})")
            print(f"✅ MLB {name} completed", flush=True)

    print("\n🔗 Attachments", flush=True)
    timed("attach_weather_to_games", attach_weather_to_games)
    timed("attach_team_context", attach_team_context)
    timed("attach_bullpen_context", attach_bullpen_context)
    timed("attach_team_standings", attach_team_standings)
    timed("attach_game_times", attach_game_times)
    timed("attach_hitter_metrics_to_games", attach_hitter_metrics_to_games)
    timed("attach_pitch_type_matchups", attach_pitch_type_matchups)
    timed("attach_pitcher_metrics_to_games", attach_pitcher_metrics_to_games)
    timed("enrich_players_in_games", enrich_players_in_games)

    print("\n🏗️ Building combined game data", flush=True)
    timed("build_all_games", build_all_games)

    print("\n💰 Market Lines", flush=True)
    timed("build_market_lines", build_market_lines)

    print("\n🏆 Outputs", flush=True)
    timed("build_rankings", build_rankings)
    timed("export_game_projections", export_game_projections)
    timed("export_hr_graphic_data", export_hr_graphic_data)
    timed("create_graphic", create_graphic)
    timed("create_weather_graphic", create_weather_graphic)

    print("\n🔎 Validation", flush=True)
    timed("validate_pipeline", validate_pipeline)
    timed("validate_model_features", validate_model_features)

    print("\n🌐 Publishing web data", flush=True)
    timed("publish_to_web", publish_to_web)

    print("\n🌙 Tomorrow's Slate", flush=True)
    timed("run_tomorrow_update", run_tomorrow_update)

    print("\n📄 Google Sheets", flush=True)
    timed("update_full_slate_sheets", update_full_slate_sheets)

    print("\n🗄️ Saving history", flush=True)
    timed("save_daily_history", save_daily_history)


def run_mlb_metric_group(group):
    """Run independent MLB metric families without retaining giant CSV frames.

    Each metric reads its own input and releases it on completion. Avoid
    keeping a cached 786k-row DataFrame plus deep copies alive in each
    concurrent worker, which can multiply peak memory usage.
    """
    import resource

    def metric(name, function):
        timed(name, function)
        # Linux ru_maxrss is KiB; this is the worker's peak resident memory.
        peak_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        print(f"📊 MLB {group} worker peak RSS after {name}: {peak_mib:.0f} MiB", flush=True)

    if group == "hitter":
        metric("build_hitter_metrics", build_hitter_metrics)
        metric("build_hitter_pitch_type_metrics", build_hitter_pitch_type_metrics)
        metric("build_team_offense_metrics", build_team_offense_metrics)
    elif group == "pitcher":
        metric("build_pitcher_metrics", build_pitcher_metrics)
        metric("build_pitch_mix", build_pitch_mix)
        metric("build_pitch_arsenal_metrics", build_pitch_arsenal_metrics)
        metric("build_zone_allowed_metrics", build_zone_allowed_metrics)
        metric("build_bullpen_metrics", build_bullpen_metrics)
    else:
        raise ValueError(f"Unknown MLB metric group: {group}")


def run_nfl_update():
    #NFL
    print("\n🏈 NFL Data", flush=True)
    timed("build_all_nfl_data", build_all_nfl_data)

    print("\n🏆 NFL Team Rankings", flush=True)
    timed("build_nfl_team_rankings", build_nfl_team_rankings)

    print("\n🏥 NFL Injuries", flush=True)
    timed("build_nfl_injuries", build_nfl_injuries)

    print("\n📊 NFL Team Metrics", flush=True)
    timed("build_team_metrics", build_team_metrics)

    print("\n👤 NFL Player Metrics", flush=True)
    timed("build_nfl_player_metrics", build_nfl_player_metrics)

    print("\n⚔️ NFL Matchup History", flush=True)
    timed("build_nfl_matchups", build_nfl_matchups)

    print("\n🧠 NFL Matchup Metrics", flush=True)
    timed("build_nfl_matchup_metrics", build_nfl_matchup_metrics)

    print("\n🏥 NFL Injury Context", flush=True)
    timed("build_nfl_injury_context", build_nfl_injury_context)

    print("\n🌦️ NFL Weather", flush=True)
    timed("build_nfl_weather", build_nfl_weather)

    print("\n🎯 NFL Game Projections", flush=True)
    timed("build_nfl_game_projections", build_nfl_game_projections)

    print("\\n🏈 NFL Quarter/Half Projections", flush=True)
    try:
        timed("build_nfl_period_projections", build_nfl_period_projections)
    except Exception as exc:
        print(f"⚠️ NFL period projections unavailable: {exc}", flush=True)

    print("\n🏃 NFL Player Projections", flush=True)
    timed("build_nfl_player_projections", build_nfl_player_projections)

    print("\n🏈 NFL Touchdown Projections", flush=True)
    timed("build_touchdown_projections", build_touchdown_projections)

    print("\n📡 Live NFL Odds", flush=True)
    timed("build_nfl_odds", build_nfl_odds)

    print("\\n🏈 NFL Quarter/Half Sportsbook Markets", flush=True)
    try:
        timed("build_nfl_period_markets", build_nfl_period_markets)
    except Exception as exc:
        print(f"⚠️ NFL period sportsbook markets unavailable: {exc}", flush=True)

    print("\n💰 NFL Market", flush=True)
    timed("build_nfl_market", build_nfl_market)

    print("\n📈 NFL Edges & Confidence", flush=True)
    timed("build_nfl_edges", build_nfl_edges)

    print("\n🏷️ NFL Player Props", flush=True)
    timed("build_nfl_player_props", build_nfl_player_props)

    print("\n🎯 NFL Player Prop Edges", flush=True)
    timed("build_nfl_player_prop_edges", build_nfl_player_prop_edges)

    print("\n🏆 NFL Rankings / Best Bets", flush=True)
    timed("build_nfl_rankings", build_nfl_rankings)


def run_nba_update():
    # NBA
    print("\nNBA Data", flush=True)
    timed("build_nba_data", build_nba_data)

    print("\nNBA Players", flush=True)
    timed("build_nba_players", build_nba_players)

    print("\nNBA Player Stats", flush=True)
    timed("build_nba_player_stats", build_nba_player_stats)

    print("\nNBA Team Rankings", flush=True)
    timed("build_nba_team_rankings", build_nba_team_rankings)

    print("\nNBA Markets", flush=True)
    timed("build_nba_markets", build_nba_markets)

    print("\nNBA Team Stats", flush=True)
    timed("build_nba_team_stats", build_nba_team_stats)

    print("\nNBA Player Matchups", flush=True)
    timed("build_nba_player_matchups", build_nba_player_matchups)

    print("\n🏥 NBA Injuries", flush=True)
    try:
        timed("build_nba_injuries", build_nba_injuries)
    except Exception as exc:
        # An upstream injury-feed outage must not prevent projections and all
        # sports from publishing. Never replace the verified injury JSON with
        # an empty or inferred report; the injury builder writes only on success.
        print(
            f"⚠️ NBA injury provider unavailable; preserving last verified injury data: {exc}",
            flush=True,
        )

    print("\nNBA Betting Projections", flush=True)
    timed("build_nba_betting_projections", build_nba_betting_projections)

    print("\nNBA Period Projections", flush=True)

    try:
        timed(
            "build_nba_period_projections",
            build_nba_period_projections,
        )
    except Exception as exc:
        print(
            f"⚠️ NBA Period Projections failed: {exc}", flush=True,
        )
        print(
            "⚠️ Continuing with NBA Live Markets and Future Slate.", flush=True,
        )

    print("\n📡 NBA Live Markets", flush=True)
    timed("build_nba_live_markets", build_nba_live_markets)



    print("\n🔮 NBA Future Slate", flush=True)
    timed("build_nba_future_pipeline", build_nba_future_pipeline)

    # Optional evidence-based first-basket projections. Do not fail the
    # existing NBA/NFL/MLB daily update if ESPN is unavailable.
    try:
        timed("build_first_basket", build_first_basket)
    except Exception as exc:
        print(f"⚠️ NBA first basket unavailable: {exc}", flush=True)


def run_nhl_update():
    print("\n🏒 NHL Data / Anytime Goals / Matchup History", flush=True)
    try:
        timed("build_nhl", build_nhl)
        timed("build_nhl_live_markets", build_nhl_live_markets)
    except Exception as exc:
        # NHL is new; never interrupt established sports on provider errors.
        print(f"⚠️ NHL update unavailable: {exc}", flush=True)
        # Independent CI jobs must expose failure instead of publishing partial feeds.
        import os
        if os.getenv("ALPHA_WAGERZ_STRICT_SPORT") == "1":
            raise


def run_ufc_update():
    from providers.ufc.update import run
    try:
        timed("UFC data and projections", run)
    except Exception as exc:
        print(f"⚠️ UFC update unavailable: {exc}", flush=True)
        # Independent CI jobs must expose failure instead of publishing partial feeds.
        import os
        if os.getenv("ALPHA_WAGERZ_STRICT_SPORT") == "1":
            raise


def run_wnba_update():
    from providers.wnba.update import run
    timed("WNBA data and projections", run)


def run_full_update():
    """Run each sport in an isolated subprocess within ONE daily workflow.

    Sequential execution prevents four simultaneous sport workers from
    exhausting the GitHub-hosted runner while MLB processes large Statcast
    files. Each subprocess releases memory before the next sport starts.
    """
    import os
    import subprocess
    import sys

    pipeline_start = perf_counter()
    print("🐺 Starting memory-safe sequential Alpha Wagerz full update...", flush=True)
    sports = ("nba", "nfl", "nhl", "mlb", "ufc", "wnba")
    if os.environ.get("ALPHA_WAGERZ_SKIP_MLB") == "1":
        sports = tuple(sport for sport in sports if sport != "mlb")
        print("WARNING: MLB skipped because Statcast restore failed; "
              "existing MLB data is preserved. Other sports continue.", flush=True)
    results = []
    for sport in sports:
        started = perf_counter()
        print(f"▶️ Starting {sport.upper()} pipeline", flush=True)
        try:
            completed = subprocess.run(
                [sys.executable, "-u", "-m", "pipeline.full_update", "--sport", sport],
                check=False,
                timeout=360 if sport in ("nhl", "wnba") else 150 if sport == "ufc" else None,
            )
            code = completed.returncode
        except subprocess.TimeoutExpired:
            print(f"⚠️ {sport.upper()} exceeded its time budget; other sports continue.", flush=True)
            code = 0 if sport in ("nhl", "ufc") else 1
        print(
            f"⏱️ {sport.upper()} pipeline: "
            f"{format_duration(perf_counter() - started)} "
            f"(exit={code})",
            flush=True,
        )
        results.append((sport, code))

    if any(sport == "wnba" and code != 0 for sport, code in results):
        print("WARNING: WNBA update failed; other sports continue. WNBA feed not refreshed.", flush=True)
    failures = [sport for sport, code in results if code != 0 and sport != "wnba"]
    if failures:
        raise RuntimeError(f"Sport pipelines failed: {', '.join(failures)}")

    print("\n✅ Alpha Wagerz full update complete.", flush=True)
    print(
        f"⏱️ TOTAL FULL UPDATE: "
        f"{format_duration(perf_counter() - pipeline_start)}",
        flush=True,
    )


if __name__ == "__main__":
    import sys

    if len(sys.argv) == 3 and sys.argv[1] == "--metric":
        metric_functions = {
            "build_hitter_metrics": build_hitter_metrics,
            "build_hitter_pitch_type_metrics": build_hitter_pitch_type_metrics,
            "build_team_offense_metrics": build_team_offense_metrics,
            "build_pitcher_metrics": build_pitcher_metrics,
            "build_pitch_mix": build_pitch_mix,
            "build_pitch_arsenal_metrics": build_pitch_arsenal_metrics,
            "build_zone_allowed_metrics": build_zone_allowed_metrics,
            "build_bullpen_metrics": build_bullpen_metrics,
        }
        metric_name = sys.argv[2]
        if metric_name not in metric_functions:
            raise SystemExit(f"Unknown MLB metric: {metric_name}")
        timed(metric_name, metric_functions[metric_name])
    elif len(sys.argv) == 3 and sys.argv[1] == "--metric-group":
        run_mlb_metric_group(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--sport":
        sport = sys.argv[2].lower()
        runners = {
            "mlb": run_mlb_update,
            "nfl": run_nfl_update,
            "nba": run_nba_update,
            "nhl": run_nhl_update,
            "ufc": run_ufc_update,
            "wnba": run_wnba_update,
        }
        if sport not in runners:
            raise SystemExit(f"Unknown sport: {sport}")
        runners[sport]()
    elif len(sys.argv) == 1:
        run_full_update()
    else:
        raise SystemExit("Usage: python -m pipeline.full_update [--sport mlb|nfl|nba|nhl|ufc|wnba]")
