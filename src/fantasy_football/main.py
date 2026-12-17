import argparse
import logging
import os
from pathlib import Path
from typing import Any, cast

from espn_api.football import League  # type: ignore[import-not-found]

from fantasy_football.announcement import (
    generate_league_announcement,
    write_league_announcement,
)
from fantasy_football.challenges.challenges import Challenges
from fantasy_football.config import ConfigError, load_config
from fantasy_football.presentation import write_weekly_challenge_image
from fantasy_football.results import write_weekly_results

logger = logging.getLogger(__name__)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    default_config = Path(__file__).resolve().parents[2] / "config" / "config.yaml"
    parser = argparse.ArgumentParser(description="Run a fantasy football challenge.")
    parser.add_argument(
        "--config",
        type=Path,
        default=default_config,
        help=f"Path to YAML config (default: {default_config})",
    )
    week_group = parser.add_mutually_exclusive_group()
    week_group.add_argument(
        "--week",
        type=int,
        help="Scoring week to run instead of ESPN's current scoring week.",
    )
    week_group.add_argument(
        "--previous-week",
        action="store_true",
        help="Run the scoring week immediately before ESPN's current scoring week.",
    )
    week_group.add_argument(
        "--weeks",
        nargs="+",
        type=int,
        help="Run multiple configured scoring weeks (for example: --weeks 1 2 3).",
    )
    args = parser.parse_args()
    logger.info("Starting weekly fantasy challenge run.")
    logger.info("Loading application config from %s.", args.config)
    try:
        config = load_config(args.config)
    except ConfigError as error:
        logger.error("Configuration loading failed: %s", error)
        parser.error(str(error))
    if args.weeks is not None:
        if len(set(args.weeks)) != len(args.weeks):
            parser.error("--weeks cannot contain duplicate weeks.")
        missing_weeks = sorted(set(args.weeks) - config.challenges.keys())
        if missing_weeks:
            parser.error(
                f"No challenge is configured for weeks {missing_weeks}. "
                f"Configured weeks: {sorted(config.challenges)}."
            )
    logger.info(
        "Creating ESPN league client for league %s, season %s.",
        config.league.id,
        config.league.season,
    )
    league = League(
        config.league.id,
        config.league.season,
        espn_s2=os.environ.get("FANTASY_ESPN_S2") or None,
        swid=os.environ.get("FANTASY_SWID") or None,
    )
    logger.info("ESPN league client initialized.")
    week_override = args.week
    if args.previous_week:
        current_week = int(cast(Any, league).current_week)
        if current_week <= 1:
            parser.error(
                f"Cannot determine a previous scoring week from ESPN week "
                f"{current_week}."
            )
        week_override = current_week - 1
        logger.info(
            "Using previous scoring week %s based on ESPN current week %s.",
            week_override,
            current_week,
        )
    week_overrides = args.weeks if args.weeks is not None else [week_override]
    challenges = Challenges(league)
    weekly_results = [
        challenges.execute(
            config.challenges,
            config.payout.amount_dkk,
            week_override,
        )
        for week_override in week_overrides
    ]
    for week, result in weekly_results:
        output_file = write_weekly_results(
            result,
            config.league.season,
            week,
            config.data.result_path,
        )
        logger.info("Updated weekly challenge CSV at %s.", output_file)
        image_file = write_weekly_challenge_image(
            result,
            config.league.season,
            week,
            config.data.result_path,
        )
        print(output_file)
        print(image_file)
    announcement = generate_league_announcement(
        models=config.gemini.models,
        announcement_prompt=config.gemini.announcement_prompt,
        season=config.league.season,
        current_week=max(week for week, _ in weekly_results),
        challenges=config.challenges,
        result_path=config.data.result_path,
        week_context=challenges.get_week_context(
            max(week for week, _ in weekly_results),
            challenge_season_length=max(config.challenges),
        ),
    )
    if announcement is not None:
        announcement_file = write_league_announcement(
            announcement,
            config.league.season,
            max(week for week, _ in weekly_results),
            config.data.result_path,
        )
        logger.info("Saved league announcement to %s.", announcement_file)
        print(announcement_file)
        print("Message to send to the league:")
        print(announcement)
    logger.info("Weekly fantasy challenge run completed.")


if __name__ == "__main__":
    main()
