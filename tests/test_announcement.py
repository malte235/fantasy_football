import csv
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from google.genai._gaos.lib import compat_errors
from google.genai.interactions import Interaction

from fantasy_football import announcement
from fantasy_football.config import ChallengeName
from fantasy_football.results import CSV_COLUMNS, CSVRow


def _gemini_api_error(status_code: int) -> Exception:
    request = compat_errors.httpx.Request("POST", "https://example.test")
    response = compat_errors.httpx.Response(status_code, request=request)
    return compat_errors.InternalServerError(
        "Gemini server error",
        response=response,
        body={},
    )


def _write_data(result_path: Path, description_path: Path) -> None:
    def result_row(
        week: int,
        challenge: str,
        status: str,
        team: str,
        place: int,
        payout_dkk: str,
        value: str,
        player: str | None = None,
    ) -> CSVRow:
        value_label = (
            "best eligible starter points"
            if challenge == "Blackjack"
            else "team points"
        )
        return {
            "season": 2026,
            "week": week,
            "challenge": challenge,
            "status": status,
            "team": team,
            "opponent_team": "",
            "eligible": "true",
            "value_1_label": value_label,
            "value_1": value,
            "value_2_label": "baseline",
            "value_2": "0.0",
            "operation": "subtract",
            "difference": value,
            "rank_order": "descending",
            "place": place,
            "players": json.dumps(
                []
                if player is None
                else [
                    {
                        "name": player,
                        "value": float(value),
                        "value_label": value_label,
                    }
                ]
            ),
            "details": "",
            "payout_dkk": payout_dkk,
            "note": "",
        }

    result_path.mkdir(parents=True)
    with (result_path / "challenge_rankings_weekly_2026.csv").open(
        "w", newline="", encoding="utf-8"
    ) as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(
            [
                result_row(1, "Top Scorer", "final", "Team Alpha", 1, "16.67", "155"),
                result_row(1, "Top Scorer", "final", "Team Beta", 1, "16.67", "155"),
                result_row(1, "Top Scorer", "final", "Team Gamma", 1, "16.66", "155"),
                result_row(
                    2,
                    "Blackjack",
                    "final",
                    "Current Winner",
                    1,
                    "50.00",
                    "20.8",
                    "Jahmyr Gibbs",
                ),
                result_row(
                    2,
                    "Blackjack",
                    "final",
                    "Team Loser",
                    2,
                    "0.00",
                    "20.6",
                    "Amon-Ra St. Brown",
                ),
                result_row(
                    3, "Show me your TDs", "final", "Future Winner", 1, "50.00", "3"
                ),
                result_row(
                    1,
                    "Unfinished Challenge",
                    "provisional",
                    "Provisional Leader",
                    1,
                    "50.00",
                    "100",
                ),
            ]
        )
    description_path.write_text(
        "Week,Name,Explanation,Exclusions\n"
        "1,Top Scorer,\"Highest scoring team\",\n"
        '2,Blackjack,"Team with a starter closest to 21 points",DST\n'
        '3,Show me your TDs,"Team with the most touchdowns",\n',
        encoding="utf-8",
    )


def test_announcement_uses_current_week_full_results_and_next_challenge(
    tmp_path, monkeypatch
):
    result_path = tmp_path / "results"
    description_path = tmp_path / "challenge_descriptions.csv"
    _write_data(result_path, description_path)
    calls = {}

    class FakeClient:
        def __init__(self, *, api_key):
            calls["api_key"] = api_key
            self.interactions = SimpleNamespace(create=self._create)

        def _create(self, *, model, input):
            calls["model"] = model
            calls["input"] = input
            return Interaction.model_construct(
                status="completed", output_text="League message"
            )

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(announcement.genai, "Client", FakeClient)

    message = announcement.generate_league_announcement(
        models=("gemini-test-model",),
        announcement_prompt=(
            "Announce the current week's winner(s) and the next challenge. "
            "Do not recap older weeks."
        ),
        season=2026,
        current_week=2,
        challenges={
            1: ChallengeName.HIGHEST_SCORING_TEAM,
            2: ChallengeName.BLACKJACK,
            3: ChallengeName.SHOW_ME_YOUR_TDS,
        },
        result_path=result_path,
        description_path=description_path,
        week_context={
            "game_scores": [
                {
                    "home_team": "Current Winner",
                    "home_score": 110.5,
                    "home_projected": 105.0,
                    "away_team": "Team Loser",
                    "away_score": 98.2,
                    "away_projected": 101.0,
                }
            ],
            "standings": [
                {
                    "rank": 1,
                    "team": "Team Alpha",
                    "wins": 2,
                    "losses": 0,
                    "ties": 0,
                    "points_for": 220.5,
                    "points_against": 190.0,
                }
            ],
            "matchup_summaries": [
                {
                    "winner": "Current Winner",
                    "margin": 12.3,
                    "projected_winner": "Current Winner",
                    "upset": False,
                    "home_over_projection": 5.5,
                    "away_over_projection": -2.8,
                }
            ],
            "standings_before": [
                {
                    "rank": 2,
                    "team": "Team Alpha",
                    "wins": 1,
                    "losses": 0,
                    "ties": 0,
                    "points_for": 110.0,
                    "points_against": 95.0,
                }
            ],
            "rank_changes": [
                {
                    "team": "Team Alpha",
                    "before_rank": 2,
                    "after_rank": 1,
                    "change": 1,
                }
            ],
            "streaks": [
                {"team": "Team Alpha", "type": "WIN", "length": 2}
            ],
            "playoff_status": [
                {"team": "Team Alpha", "rank": 1, "status": "playoff_position"}
            ],
            "league_format": {
                "playoff_team_count": 6,
                "regular_season_length": 14,
                "playoff_season_length": 17,
                "challenge_season_length": 17,
                "overall_season_length": 17,
                "tie_breaker": "points_for",
                "participation_rule": "Challenges continue through the playoffs.",
            },
        },
    )

    assert message == "League message"
    assert calls["api_key"] == "test-key"
    assert calls["model"] == "gemini-test-model"
    assert calls["input"].startswith(
        "Announce the current week's winner(s) and the next challenge. "
        "Do not recap older weeks.\n\n"
    )
    assert "Show me your TDs" in calls["input"]
    assert "most touchdowns" in calls["input"]
    assert "Future Winner" not in calls["input"]
    assert "Provisional Leader" not in calls["input"]
    assert "Current run week: 2" in calls["input"]
    assert '"name": "Blackjack"' in calls["input"]
    assert '"explanation": "Team with a starter closest to 21 points"' in calls["input"]
    assert '"home_team": "Current Winner"' in calls["input"]
    assert '"away_team": "Team Loser"' in calls["input"]
    assert '"rank": 1' in calls["input"]
    assert "Matchup summaries:" in calls["input"]
    assert '"upset": false' in calls["input"]
    assert "League standings before this week" in calls["input"]
    assert "League standings after this week" in calls["input"]
    assert "Challenge standings context" in calls["input"]
    assert "Team streaks:" in calls["input"]
    assert "Playoff status:" in calls["input"]
    assert "League format:" in calls["input"]
    current_result_text = (
        calls["input"]
        .split("Current week full results: ", 1)[1]
        .split("\nScores of games this week:", 1)[0]
    )
    current_result = json.loads(current_result_text)
    assert current_result["week"] == 2
    assert current_result["challenge"] == "Blackjack"
    assert current_result["status"] == "final"
    assert current_result["first_place_teams"] == ["Current Winner"]
    assert len(current_result["results"]) == 2
    assert set(current_result["results"][0]) == set(CSV_COLUMNS)
    assert current_result["results"][0]["team"] == "Current Winner"
    assert current_result["results"][0]["players"] == [
        {
            "name": "Jahmyr Gibbs",
            "value": 20.8,
            "value_label": "best eligible starter points",
        }
    ]
    assert current_result["results"][1]["team"] == "Team Loser"
    assert current_result["results"][1]["value_1"] == "20.6"
    assert current_result["results"][1]["players"][0]["name"] == "Amon-Ra St. Brown"
    assert current_result["results"][0]["payout_dkk"] == "50.00"
    assert current_result["results"][1]["payout_dkk"] == "0.00"
    history_text = (
        calls["input"]
        .split("Challenge standings context ", 1)[1]
        .split(": ", 1)[1]
        .split("\nNext challenge:", 1)[0]
    )
    history = json.loads(history_text)
    assert history == {
        "completed_challenges": [{"week": 1, "challenge": "Top Scorer"}],
        "wins": [
            {"team": "Team Alpha", "wins": "0.33"},
            {"team": "Team Beta", "wins": "0.33"},
            {"team": "Team Gamma", "wins": "0.33"},
        ],
        "completed_challenges_before_current_week": 1,
        "completed_challenges_including_current_week": 2,
        "current_week_status": "final",
    }


def test_announcement_falls_back_to_flash_on_service_unavailable(
    tmp_path, monkeypatch, caplog
):
    caplog.set_level(logging.INFO, logger=announcement.__name__)
    result_path = tmp_path / "results"
    description_path = tmp_path / "challenge_descriptions.csv"
    _write_data(result_path, description_path)
    requested_models = []

    class FakeClient:
        def __init__(self, *, api_key):
            self.interactions = SimpleNamespace(create=self._create)

        def _create(self, *, model, input):
            requested_models.append(model)
            if model == "gemini-test-model":
                raise _gemini_api_error(503)
            return Interaction.model_construct(
                status="completed", output_text="Fallback announcement"
            )

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(announcement.genai, "Client", FakeClient)

    message = announcement.generate_league_announcement(
        models=(
            "gemini-test-model",
            "gemini-3.8-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash-lite",
        ),
        announcement_prompt="Announce the next challenge.",
        season=2026,
        current_week=2,
        challenges={
            1: ChallengeName.HIGHEST_SCORING_TEAM,
            2: ChallengeName.BLACKJACK,
            3: ChallengeName.SHOW_ME_YOUR_TDS,
        },
        result_path=result_path,
        description_path=description_path,
    )

    assert message == "Fallback announcement"
    assert requested_models == ["gemini-test-model", "gemini-3.8-flash"]
    assert [
        record.message
        for record in caplog.records
        if record.message.startswith("Calling Gemini model ")
    ] == [
        "Calling Gemini model gemini-test-model for league announcement.",
        "Calling Gemini model gemini-3.8-flash for league announcement.",
    ]


def test_announcement_tries_fallback_models_in_order(tmp_path, monkeypatch):
    result_path = tmp_path / "results"
    description_path = tmp_path / "challenge_descriptions.csv"
    _write_data(result_path, description_path)
    requested_models = []

    class FakeClient:
        def __init__(self, *, api_key):
            self.interactions = SimpleNamespace(create=self._create)

        def _create(self, *, model, input):
            requested_models.append(model)
            if model != "gemini-3.5-flash-lite":
                raise _gemini_api_error(503)
            return Interaction.model_construct(
                status="completed", output_text="Fallback announcement"
            )

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(announcement.genai, "Client", FakeClient)

    message = announcement.generate_league_announcement(
        models=(
            "gemini-test-model",
            "gemini-3.6-flash",
            "gemini-3.8-flash",
            "gemini-3.5-flash-lite",
        ),
        announcement_prompt="Announce the next challenge.",
        season=2026,
        current_week=2,
        challenges={
            1: ChallengeName.HIGHEST_SCORING_TEAM,
            2: ChallengeName.BLACKJACK,
            3: ChallengeName.SHOW_ME_YOUR_TDS,
        },
        result_path=result_path,
        description_path=description_path,
    )

    assert message == "Fallback announcement"
    assert requested_models == [
        "gemini-test-model",
        "gemini-3.6-flash",
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
    ]


def test_announcement_tries_remaining_models_and_raises_last_error(
    tmp_path, monkeypatch
):
    result_path = tmp_path / "results"
    description_path = tmp_path / "challenge_descriptions.csv"
    _write_data(result_path, description_path)
    requested_models = []
    failures = [
        ValueError("primary model failed"),
        _gemini_api_error(502),
        RuntimeError("second fallback failed"),
        LookupError("last fallback failed"),
    ]

    class FakeClient:
        def __init__(self, *, api_key):
            self.interactions = SimpleNamespace(create=self._create)

        def _create(self, *, model, input):
            requested_models.append(model)
            raise failures[len(requested_models) - 1]

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(announcement.genai, "Client", FakeClient)

    with pytest.raises(LookupError) as error:
        announcement.generate_league_announcement(
            models=(
                "gemini-test-model",
                "gemini-3.8-flash",
                "gemini-3.6-flash",
                "gemini-3.5-flash-lite",
            ),
            announcement_prompt="Announce the next challenge.",
            season=2026,
            current_week=2,
            challenges={
                1: ChallengeName.HIGHEST_SCORING_TEAM,
                2: ChallengeName.BLACKJACK,
                3: ChallengeName.SHOW_ME_YOUR_TDS,
            },
            result_path=result_path,
            description_path=description_path,
        )

    assert error.value is failures[-1]
    assert requested_models == [
        "gemini-test-model",
        "gemini-3.8-flash",
        "gemini-3.6-flash",
        "gemini-3.5-flash-lite",
    ]


def test_announcement_skips_when_there_is_no_next_configured_challenge(
    tmp_path,
):
    assert (
        announcement.generate_league_announcement(
            models=("gemini-test-model",),
            announcement_prompt="Announce the next challenge.",
            season=2026,
            current_week=17,
            challenges={17: ChallengeName.HAIL_MARY},
            result_path=tmp_path,
        )
        is None
    )


def test_announcement_requires_api_key_when_a_next_challenge_exists(
    tmp_path, monkeypatch
):
    description_path = tmp_path / "challenge_descriptions.csv"
    description_path.write_text(
        "Week,Name,Explanation,Exclusions\n2,Blackjack,Closest to 21,\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GOOGLE_API_KEY", "unused-fallback")

    with pytest.raises(RuntimeError, match="Set GEMINI_API_KEY"):
        announcement.generate_league_announcement(
            models=("gemini-test-model",),
            announcement_prompt="Announce the next challenge.",
            season=2026,
            current_week=1,
            challenges={2: ChallengeName.BLACKJACK},
            result_path=tmp_path,
            description_path=description_path,
        )


def test_announcement_is_saved_under_results_and_replaced_on_rerun(tmp_path):
    result_path = tmp_path / "results"

    output_file = announcement.write_league_announcement(
        "First message", season=2026, week=10, result_path=result_path
    )

    assert output_file == (
        result_path / "announcements" / "league_announcement_2026_week_10.txt"
    )
    assert output_file.read_text(encoding="utf-8") == "First message\n"

    announcement.write_league_announcement(
        "Updated message", season=2026, week=10, result_path=result_path
    )

    assert output_file.read_text(encoding="utf-8") == "Updated message\n"
