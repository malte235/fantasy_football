import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal, cast

from espn_api.football import League  # type: ignore[import-not-found]
from espn_api.football.player import Player
from espn_api.football.transaction import Transaction

from fantasy_football.play_by_play import (
    load_regular_season_week,
    longest_made_field_goal,
    longest_passing_touchdown,
)

Operation = Literal["subtract", "absolute_difference"]
RankOrder = Literal["ascending", "descending"]
Side = tuple[str, float, float, list[Any]]
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ChallengeCandidate:
    """A team's eligibility and the two values used by a challenge."""

    team: str
    value_1: float | None
    value_2: float | None = 0.0
    players: tuple[str, ...] = ()
    details: str | None = None
    player_values: tuple[float | None, ...] | None = None
    player_value_indices: tuple[int, ...] | None = None
    opponent_team: str | None = None
    eligible: bool = True
    rank_value: float | None = None


@dataclass(frozen=True, slots=True)
class ChallengePlacement:
    """One team's eligibility, calculation inputs, and ranked result."""

    place: int | None
    team: str
    eligible: bool
    value_1: float | None
    value_2: float | None
    difference: float | None
    players: tuple[str, ...] = ()
    details: str | None = None
    payout_dkk: float = 0.0
    player_values: tuple[float | None, ...] | None = None
    player_value_indices: tuple[int, ...] | None = None
    opponent_team: str | None = None
    rank_value: float | None = None

    @property
    def value(self) -> float | None:
        """Compatibility alias for the challenge's calculated difference."""
        return self.difference


@dataclass(frozen=True, slots=True)
class ChallengeResult:
    """Challenge calculation metadata and ranked team results."""

    challenge: str
    value_1_label: str
    value_2_label: str
    operation: Operation
    rank_order: RankOrder
    placements: tuple[ChallengePlacement, ...]
    is_final: bool = True
    needs_additional_data: bool = False
    note: str | None = None


class Challenges:
    """Container for fantasy football challenge logic."""

    def __init__(self, league_data: League):
        self.league_data = league_data
        self._box_scores_cache: dict[int, list[Any]] = {}
        self._player_team_cache: dict[int, int] = {}
        self._transactions_cache: dict[tuple[int, frozenset[str]], list[Any]] = {}
        self._standings_cache: dict[int, list[Any]] = {}

    def execute(
        self,
        challenges_by_week: Mapping[int, str],
        payout_amount_dkk: int,
        week_override: int | None = None,
    ) -> tuple[int, ChallengeResult]:
        """Run the configured weekly challenge and apply its payout."""
        if week_override is None:
            week = int(cast(Any, self.league_data).current_week)
            logger.info("ESPN reports current scoring week %s.", week)
        else:
            week = week_override
            logger.info("Using requested scoring week %s.", week)

        challenge_name = challenges_by_week.get(week)
        if challenge_name is None:
            configured_weeks = sorted(challenges_by_week)
            logger.error(
                "No challenge configured for week %s; configured weeks are %s.",
                week,
                configured_weeks,
            )
            raise ValueError(
                f"ESPN reported scoring week {week}, but no challenge is configured "
                f"for it. Configured weeks: {configured_weeks}."
            )

        logger.info("Selected challenge %s for week %s.", challenge_name, week)
        runner = getattr(self, challenge_name)
        logger.info("Running challenge %s for week %s.", challenge_name, week)
        result = self._apply_payout(runner(week), payout_amount_dkk)
        logger.info(
            "Challenge %s completed for week %s (final=%s, needs_additional_data=%s).",
            challenge_name,
            week,
            result.is_final,
            result.needs_additional_data,
        )
        return week, result

    @staticmethod
    def _apply_payout(result: ChallengeResult, amount_dkk: int) -> ChallengeResult:
        """Split the payout evenly between every first-place team."""
        first_place_count = sum(
            placement.eligible
            and placement.place == 1
            and placement.difference is not None
            for placement in result.placements
        )
        per_winner_payout = (
            (Decimal(amount_dkk) / first_place_count).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            if first_place_count
            else Decimal("0.00")
        )
        placements = tuple(
            replace(
                placement,
                payout_dkk=float(
                    per_winner_payout
                    if (
                        placement.eligible
                        and placement.place == 1
                        and placement.difference is not None
                    )
                    else Decimal("0.00")
                ),
            )
            for placement in result.placements
        )
        logger.info(
            "Payout is %s DKK per first-place team (%s first-place teams).",
            per_winner_payout,
            first_place_count,
        )
        return replace(result, placements=placements)

    def _box_scores(self, week: int) -> list[Any]:
        if week not in self._box_scores_cache:
            box_scores = cast(Any, self.league_data).box_scores(
                week, player_team_cache=self._player_team_cache
            )
            self._box_scores_cache[week] = cast(list[Any], box_scores)
        return self._box_scores_cache[week]

    def _standings(self, week: int) -> list[Any]:
        if week not in self._standings_cache:
            standings = cast(Any, self.league_data).standings_weekly(week)
            self._standings_cache[week] = cast(list[Any], standings)
        return self._standings_cache[week]

    @staticmethod
    def _first_present(obj: Any, names: tuple[str, ...], default: Any) -> Any:
        for name in names:
            value = getattr(obj, name, None)
            if value is not None:
                return value
        return default

    def get_week_context(
        self,
        week: int,
        *,
        challenge_season_length: int | None = None,
    ) -> dict[str, object]:
        """Return derived league context for a league announcement."""
        scores: list[dict[str, object]] = []
        matchup_summaries: list[dict[str, object]] = []
        for box_score in self._box_scores(week):
            home_team = getattr(box_score, "home_team", None)
            away_team = getattr(box_score, "away_team", None)
            if home_team is None or away_team is None:
                continue
            home_name = str(getattr(home_team, "team_name", home_team))
            away_name = str(getattr(away_team, "team_name", away_team))
            home_score = float(getattr(box_score, "home_score", 0))
            away_score = float(getattr(box_score, "away_score", 0))
            home_projected = float(getattr(box_score, "home_projected", 0))
            away_projected = float(getattr(box_score, "away_projected", 0))
            scores.append(
                {
                    "home_team": home_name,
                    "home_score": home_score,
                    "home_projected": home_projected,
                    "away_team": away_name,
                    "away_score": away_score,
                    "away_projected": away_projected,
                }
            )
            if home_score == away_score:
                winner = "tie"
            elif home_score > away_score:
                winner = home_name
            else:
                winner = away_name
            if home_projected == away_projected:
                projected_winner = "tie"
            elif home_projected > away_projected:
                projected_winner = home_name
            else:
                projected_winner = away_name
            matchup_summaries.append(
                {
                    "winner": winner,
                    "margin": round(abs(home_score - away_score), 2),
                    "projected_winner": projected_winner,
                    "upset": winner != "tie"
                    and projected_winner != "tie"
                    and winner != projected_winner,
                    "home_over_projection": round(
                        home_score - home_projected, 2
                    ),
                    "away_over_projection": round(
                        away_score - away_projected, 2
                    ),
                }
            )

        standings_method = getattr(
            cast(Any, self.league_data), "standings_weekly", None
        )
        teams = (
            self._standings(week)
            if callable(standings_method)
            else []
        )
        standings: list[dict[str, object]] = []
        for rank, team in enumerate(teams, start=1):
            standings.append(
                {
                    "rank": rank,
                    "team": str(getattr(team, "team_name", team)),
                    "wins": int(getattr(team, "wins", 0)),
                    "losses": int(getattr(team, "losses", 0)),
                    "ties": int(getattr(team, "ties", 0)),
                    "points_for": float(getattr(team, "points_for", 0)),
                    "points_against": float(getattr(team, "points_against", 0)),
                }
            )

        if week > 1 and callable(standings_method):
            before_teams = self._standings(week - 1)
        else:
            before_teams = []
        standings_before: list[dict[str, object]] = []
        before_ranks: dict[str, int] = {}
        for rank, team in enumerate(before_teams, start=1):
            team_name = str(getattr(team, "team_name", team))
            before_ranks[team_name] = rank
            standings_before.append(
                {
                    "rank": rank,
                    "team": team_name,
                    "wins": int(getattr(team, "wins", 0)),
                    "losses": int(getattr(team, "losses", 0)),
                    "ties": int(getattr(team, "ties", 0)),
                    "points_for": float(getattr(team, "points_for", 0)),
                    "points_against": float(getattr(team, "points_against", 0)),
                }
            )

        streaks: list[dict[str, object]] = []
        rank_changes: list[dict[str, object]] = []
        playoff_status: list[dict[str, object]] = []
        league = cast(Any, self.league_data)
        settings = getattr(league, "settings", None)
        playoff_team_count = int(
            self._first_present(
                settings or league,
                (
                    "playoff_team_count",
                    "playoffTeamCount",
                    "playoff_team_limit",
                    "playoffTeamLimit",
                ),
                0,
            )
            or 0
        )
        regular_season_length = int(
            self._first_present(
                settings or league,
                (
                    "regular_season_length",
                    "regularSeasonLength",
                    "reg_season_count",
                ),
                0,
            )
            or 0
        )
        playoff_season_length = int(
            self._first_present(
                settings or league,
                (
                    "playoff_season_length",
                    "playoffSeasonLength",
                    "finalScoringPeriod",
                    "final_scoring_period",
                ),
                0,
            )
            or 0
        )
        if playoff_season_length:
            season_length = max(
                playoff_season_length,
                challenge_season_length or 0,
            )
        else:
            season_length = challenge_season_length or 0
        tie_breaker = self._first_present(
            settings or league,
            (
                "tie_breaker",
                "tieBreakers",
                "playoff_seed_tiebreak",
                "playoffSeedTiebreak",
            ),
            "ESPN standings tie-breakers",
        )

        for rank, team in enumerate(teams, start=1):
            team_name = str(getattr(team, "team_name", team))
            streak_type = str(
                getattr(team, "streak_type", getattr(team, "streakType", "")) or ""
            ).lower()
            streak_length = int(
                getattr(team, "streak_length", getattr(team, "streakLength", 0)) or 0
            )
            if streak_type and streak_length:
                streaks.append(
                    {
                        "team": team_name,
                        "type": streak_type,
                        "length": streak_length,
                    }
                )
            before_rank = before_ranks.get(team_name)
            if before_rank is not None and before_rank != rank:
                rank_changes.append(
                    {
                        "team": team_name,
                        "before_rank": before_rank,
                        "after_rank": rank,
                        "change": before_rank - rank,
                    }
                )
            if playoff_team_count:
                if rank <= playoff_team_count:
                    status = "playoff_position"
                else:
                    status = "outside_playoff_position"
                playoff_status.append({"team": team_name, "rank": rank, "status": status})

        league_format: dict[str, object] = {
            "playoff_team_count": playoff_team_count or None,
            "regular_season_length": regular_season_length or None,
            "playoff_season_length": playoff_season_length or None,
            "challenge_season_length": challenge_season_length or None,
            "overall_season_length": season_length or None,
            "tie_breaker": tie_breaker,
            "participation_rule": (
                "Weekly challenges continue through the configured challenge "
                "season, including playoff weeks; eliminated and non-playoff "
                "teams still participate unless the challenge-specific rules "
                "say otherwise."
            ),
        }
        divisions = getattr(settings or league, "divisions", None)
        if divisions:
            league_format["divisions"] = len(divisions)

        return {
            "game_scores": scores,
            "matchup_summaries": matchup_summaries,
            "standings": standings,
            "standings_before": standings_before,
            "rank_changes": rank_changes,
            "streaks": streaks,
            "playoff_status": playoff_status,
            "league_format": league_format,
        }

    @staticmethod
    def _sides(box_scores: list[Any]) -> list[Side]:
        sides: list[Side] = []
        for box_score in box_scores:
            for side in ("home", "away"):
                team = getattr(box_score, f"{side}_team", None)
                if team is None:
                    continue
                sides.append(
                    (
                        str(getattr(team, "team_name", team)),
                        float(getattr(box_score, f"{side}_score", 0)),
                        float(getattr(box_score, f"{side}_projected", 0)),
                        list(getattr(box_score, f"{side}_lineup", [])),
                    )
                )
        return sides

    @staticmethod
    def _team_id(team: Any) -> int | None:
        team_id = getattr(team, "team_id", None)
        return int(team_id) if team_id is not None else None

    def _league_team_names(self) -> list[str]:
        teams = cast(list[Any], getattr(cast(Any, self.league_data), "teams", []))
        return list(
            dict.fromkeys(str(getattr(team, "team_name", team)) for team in teams)
        )

    def _include_unavailable_league_teams(
        self, candidates: list[ChallengeCandidate]
    ) -> list[ChallengeCandidate]:
        candidate_teams = {candidate.team for candidate in candidates}
        candidates.extend(
            ChallengeCandidate(team, None, None)
            for team in self._league_team_names()
            if team not in candidate_teams
        )
        return candidates

    @staticmethod
    def _is_starter(player: Any) -> bool:
        return getattr(player, "slot_position", "FA") not in {"BE", "IR", "FA", ""}

    @staticmethod
    def _stat(player: Any, stat_name: str) -> float:
        return float(getattr(player, "breakdown", {}).get(stat_name, 0) or 0)

    def _rank(
        self,
        challenge: str,
        value_1_label: str,
        value_2_label: str,
        candidates: list[ChallengeCandidate],
        *,
        operation: Operation = "subtract",
        rank_order: RankOrder = "descending",
        is_final: bool = True,
        needs_additional_data: bool = False,
        note: str | None = None,
    ) -> ChallengeResult:
        team_names = self._league_team_names()
        for candidate in candidates:
            if candidate.team not in team_names:
                team_names.append(candidate.team)
        candidates_by_team = {candidate.team: candidate for candidate in candidates}
        opponents_by_team = {
            candidate.team: candidate.opponent_team
            for candidate in candidates
            if candidate.opponent_team is not None
        }
        opponents_by_team.update(
            {
                candidate.opponent_team: candidate.team
                for candidate in candidates
                if candidate.opponent_team is not None
            }
        )

        calculated: list[tuple[ChallengeCandidate, float, float]] = []
        for candidate in candidates:
            if (
                not candidate.eligible
                or candidate.value_1 is None
                or candidate.value_2 is None
            ):
                continue
            difference = candidate.value_1 - candidate.value_2
            if operation == "absolute_difference":
                difference = abs(difference)
            difference = round(difference, 2)
            rank_value = (
                difference
                if candidate.rank_value is None
                else round(candidate.rank_value, 2)
            )
            calculated.append((candidate, difference, rank_value))
        calculated.sort(
            key=lambda entry: entry[2],
            reverse=rank_order == "descending",
        )
        calculated.sort(key=lambda entry: not entry[0].eligible)

        placements: list[ChallengePlacement] = []
        ranked_teams: set[str] = set()
        previous_rank: tuple[bool, float] | None = None
        place = 0
        for index, (candidate, difference, rank_value) in enumerate(
            calculated, start=1
        ):
            rank = (candidate.eligible, rank_value)
            if rank != previous_rank:
                place = index
                previous_rank = rank
            placements.append(
                ChallengePlacement(
                    place,
                    candidate.team,
                    candidate.eligible,
                    candidate.value_1,
                    candidate.value_2,
                    difference,
                    candidate.players,
                    candidate.details,
                    player_values=self._player_values(candidate),
                    player_value_indices=self._player_value_indices(candidate),
                    opponent_team=candidate.opponent_team,
                    rank_value=rank_value,
                )
            )
            ranked_teams.add(candidate.team)

        for team in team_names:
            if team in ranked_teams:
                continue
            candidate = candidates_by_team.get(team)
            placements.append(
                ChallengePlacement(
                    place + 1 if calculated else 1,
                    team,
                    candidate.eligible if candidate else False,
                    candidate.value_1 if candidate else None,
                    candidate.value_2 if candidate else None,
                    None,
                    candidate.players if candidate else (),
                    candidate.details if candidate else None,
                    player_values=(self._player_values(candidate) if candidate else ()),
                    player_value_indices=(
                        self._player_value_indices(candidate) if candidate else ()
                    ),
                    opponent_team=opponents_by_team.get(team),
                )
            )

        return ChallengeResult(
            challenge,
            value_1_label,
            value_2_label,
            operation,
            rank_order,
            tuple(placements),
            is_final,
            needs_additional_data,
            note,
        )

    @staticmethod
    def _player_values(candidate: ChallengeCandidate) -> tuple[float | None, ...]:
        if candidate.player_values is None:
            return (candidate.value_1,) * len(candidate.players)
        if len(candidate.player_values) != len(candidate.players):
            raise ValueError(
                f"Challenge candidate {candidate.team!r} has "
                f"{len(candidate.players)} players but "
                f"{len(candidate.player_values)} player values."
            )
        return candidate.player_values

    @staticmethod
    def _player_value_indices(candidate: ChallengeCandidate) -> tuple[int, ...]:
        if candidate.player_value_indices is None:
            return (1,) * len(candidate.players)
        if len(candidate.player_value_indices) != len(candidate.players):
            raise ValueError(
                f"Challenge candidate {candidate.team!r} has "
                f"{len(candidate.players)} players but "
                f"{len(candidate.player_value_indices)} player value labels."
            )
        if any(index not in {1, 2} for index in candidate.player_value_indices):
            raise ValueError(
                f"Challenge candidate {candidate.team!r} has an invalid "
                "player value label index; expected 1 or 2."
            )
        return candidate.player_value_indices

    @staticmethod
    def _best_player_per_team(
        sides: list[Side],
        eligible: Callable[[Any], bool],
        score: Callable[[Any], float],
        *,
        descending: bool = True,
        reference_value: float = 0.0,
        closest_to: float | None = None,
    ) -> list[ChallengeCandidate]:
        candidates: list[ChallengeCandidate] = []
        for team, _, _, lineup in sides:
            performances = [
                (float(score(player)), str(getattr(player, "name", "Unknown")))
                for player in lineup
                if eligible(player)
            ]
            if not performances:
                continue
            if closest_to is None:
                best_value = (max if descending else min)(
                    value for value, _ in performances
                )
                best_values = {best_value}
            else:
                best_distance = min(
                    abs(value - closest_to) for value, _ in performances
                )
                best_values = {
                    value
                    for value, _ in performances
                    if abs(value - closest_to) == best_distance
                }
                best_value = next(
                    value for value, _ in performances if value in best_values
                )
            player_names = tuple(
                sorted(name for value, name in performances if value in best_values)
            )
            candidates.append(
                ChallengeCandidate(
                    team,
                    best_value,
                    reference_value,
                    player_names,
                )
            )
        return candidates

    def highest_scoring_team(self, week: int) -> ChallengeResult:
        """Rank all teams by their weekly score."""
        candidates = [
            ChallengeCandidate(team, score)
            for team, score, _, _ in self._sides(self._box_scores(week))
        ]
        candidates = self._include_unavailable_league_teams(candidates)
        return self._rank("Top Scorer", "team points", "baseline", candidates)

    def blackjack(self, week: int) -> ChallengeResult:
        """Rank teams by their best starter score at or below 21, excluding DST."""
        sides = self._sides(self._box_scores(week))
        candidates = self._best_player_per_team(
            sides,
            lambda player: (
                self._is_starter(player)
                and getattr(player, "position", "") != "D/ST"
                and getattr(player, "slot_position", "") != "D/ST"
                and float(getattr(player, "points", 0)) <= 21
            ),
            lambda player: float(getattr(player, "points", 0)),
        )
        return self._rank(
            "Blackjack",
            "best eligible starter points",
            "baseline",
            candidates,
        )

    def show_me_your_tds(self, week: int) -> ChallengeResult:
        """Rank teams by the sum of player touchdown stat categories."""
        touchdown_stats = (
            "passingTouchdowns",
            "rushingTouchdowns",
            "receivingTouchdowns",
            "fumbleRecoveredForTD",
            "defensiveTouchdowns",
            "defensiveBlockedKickForTouchdowns",
            "kickoffReturnTouchdowns",
            "puntReturnTouchdowns",
            "interceptionReturnTouchdowns",
            "fumbleReturnTouchdowns",
        )
        candidates: list[ChallengeCandidate] = []
        for team, _, _, lineup in self._sides(self._box_scores(week)):
            touchdown_total = sum(
                self._stat(player, stat_name)
                for player in lineup
                if self._is_starter(player)
                for stat_name in touchdown_stats
            )
            candidates.append(ChallengeCandidate(team, touchdown_total))
        candidates = self._include_unavailable_league_teams(candidates)
        return self._rank(
            "Show me your TDs",
            "starter touchdown total",
            "baseline",
            candidates,
        )

    def _transactions(self, periods: range, types: set[str]) -> list[Any]:
        transactions: list[Any] = []
        for scoring_period in periods:
            cache_key = (scoring_period, frozenset(types))
            if cache_key not in self._transactions_cache:
                try:
                    period_transactions = cast(Any, self.league_data).transactions(
                        scoring_period=scoring_period,
                        types=types,
                        fill_trade_items="TRADE_ACCEPT" in types,
                    )
                except KeyError as error:
                    if error.args != ("status",):
                        raise
                    logger.warning(
                        "ESPN returned a transaction without a status for scoring "
                        "period %s; retrying with status treated as optional.",
                        scoring_period,
                    )
                    league = cast(Any, self.league_data)
                    params = {
                        "view": "mTransactions2",
                        "scoringPeriodId": scoring_period,
                    }
                    headers = {
                        "x-fantasy-filter": json.dumps(
                            {"transactions": {"filterType": {"value": list(types)}}}
                        )
                    }
                    response = league.espn_request.league_get(
                        params=params,
                        headers=headers,
                    )
                    period_transactions = []
                    for transaction_data in response.get("transactions", []):
                        transaction_data = {
                            **transaction_data,
                            "status": transaction_data.get("status"),
                            "items": transaction_data.get("items") or [],
                        }
                        period_transactions.append(
                            Transaction(
                                transaction_data,
                                league.player_map,
                                league.get_team_data,
                            )
                        )
                    if "TRADE_ACCEPT" in types:
                        league._fill_trade_accept_from_player_cards(
                            period_transactions,
                            scoring_period,
                            types,
                            fill_trade_items=True,
                            player_class=Player,
                        )
                except Exception as error:
                    if str(error) != "No transactions found":
                        raise
                    period_transactions = []
                self._transactions_cache[cache_key] = cast(
                    list[Any], period_transactions
                )
            transactions.extend(self._transactions_cache[cache_key])
        return transactions

    def waiver_wizard(self, week: int) -> ChallengeResult:
        """Rank started free-agent/waiver additions acquired after week 3."""
        if week <= 3:
            return self._rank(
                "Waiver Wizard",
                "picked-up starter points",
                "baseline",
                [],
            )
        acquired: set[tuple[int, int]] = set()
        for transaction in self._transactions(
            range(4, week + 1), {"FREEAGENT", "WAIVER"}
        ):
            team_id = self._team_id(getattr(transaction, "team", None))
            if team_id is None:
                continue
            for item in getattr(transaction, "items", []):
                item_type = str(getattr(item, "type", "")).upper()
                if "DROP" in item_type:
                    continue
                player_id = getattr(item, "playerId", None)
                if player_id is not None:
                    acquired.add((team_id, int(player_id)))

        candidates: list[ChallengeCandidate] = []
        for box_score in self._box_scores(week):
            for side in ("home", "away"):
                team_object = getattr(box_score, f"{side}_team", None)
                if team_object is None:
                    continue
                team_id = self._team_id(team_object)
                if team_id is None:
                    continue
                team = str(getattr(team_object, "team_name", team_object))
                lineup = list(getattr(box_score, f"{side}_lineup", []))
                performances = [
                    (
                        float(getattr(player, "points", 0)),
                        str(getattr(player, "name", "Unknown")),
                    )
                    for player in lineup
                    if self._is_starter(player)
                    and (team_id, int(getattr(player, "playerId", -1))) in acquired
                ]
                if performances:
                    best_value = max(value for value, _ in performances)
                    names = tuple(
                        sorted(
                            name for value, name in performances if value == best_value
                        )
                    )
                    candidates.append(
                        ChallengeCandidate(team, best_value, players=names)
                    )
        return self._rank(
            "Waiver Wizard",
            "picked-up starter points",
            "baseline",
            candidates,
        )

    def largest_margin_winners(self, week: int) -> ChallengeResult:
        """Rank winning teams by the difference between their scores."""
        candidates: list[ChallengeCandidate] = []
        for box_score in self._box_scores(week):
            home_team = getattr(box_score, "home_team", None)
            away_team = getattr(box_score, "away_team", None)
            if home_team is None or away_team is None:
                continue
            home_score = float(box_score.home_score)
            away_score = float(box_score.away_score)
            candidates.append(
                ChallengeCandidate(
                    str(home_team.team_name),
                    home_score,
                    away_score,
                    opponent_team=str(away_team.team_name),
                    eligible=home_score != away_score,
                )
            )
            candidates.append(
                ChallengeCandidate(
                    str(away_team.team_name),
                    away_score,
                    home_score,
                    opponent_team=str(home_team.team_name),
                    eligible=home_score != away_score,
                )
            )
        return self._rank(
            "Blow Out",
            "team points",
            "opponent points",
            candidates,
        )

    def over_achiever(self, week: int) -> ChallengeResult:
        """Rank teams by points scored over projection."""
        candidates = [
            ChallengeCandidate(team, score, projected)
            for team, score, projected, _ in self._sides(self._box_scores(week))
        ]
        candidates = self._include_unavailable_league_teams(candidates)
        return self._rank(
            "Over Achiever",
            "team points",
            "projected team points",
            candidates,
        )

    def consolation_prize(self, week: int) -> ChallengeResult:
        """Rank teams by their largest positive bench-versus-starter score gap."""
        candidates: list[ChallengeCandidate] = []
        flex_slots = {"FLEX", "RB/WR", "WR/TE", "RB/WR/TE"}
        flex_positions = {"RB", "WR", "TE"}
        for team, _, _, lineup in self._sides(self._box_scores(week)):
            starters = [player for player in lineup if self._is_starter(player)]
            bench = [
                player
                for player in lineup
                if getattr(player, "slot_position", "") == "BE"
            ]
            regrets: list[tuple[float, float, float, str, tuple[str, ...]]] = []
            for bench_player in bench:
                position = str(getattr(bench_player, "position", ""))
                if not position:
                    continue
                comparable = [
                    player
                    for player in starters
                    if getattr(player, "slot_position", "") == position
                    or (
                        position in flex_positions
                        and getattr(player, "slot_position", "") in flex_slots
                    )
                ]
                if not comparable:
                    continue
                lowest_starter = min(
                    float(getattr(player, "points", 0)) for player in comparable
                )
                lowest_starter_names = tuple(
                    str(getattr(player, "name", "Unknown"))
                    for player in comparable
                    if float(getattr(player, "points", 0)) == lowest_starter
                )
                bench_points = float(getattr(bench_player, "points", 0))
                difference = round(bench_points - lowest_starter, 2)
                if difference > 0:
                    regrets.append(
                        (
                            difference,
                            bench_points,
                            lowest_starter,
                            str(getattr(bench_player, "name", "Unknown")),
                            lowest_starter_names,
                        )
                    )
            if regrets:
                worst_gap = max(regret[0] for regret in regrets)
                player_scores = sorted(
                    {
                        (regret[3], regret[1], 1)
                        for regret in regrets
                        if regret[0] == worst_gap
                    }
                    | {
                        (player_name, regret[2], 2)
                        for regret in regrets
                        if regret[0] == worst_gap
                        for player_name in regret[4]
                    }
                )
                candidates.append(
                    ChallengeCandidate(
                        team,
                        next(regret[1] for regret in regrets if regret[0] == worst_gap),
                        next(regret[2] for regret in regrets if regret[0] == worst_gap),
                        tuple(player_name for player_name, _, _ in player_scores),
                        player_values=tuple(value for _, value, _ in player_scores),
                        player_value_indices=tuple(
                            value_index for _, _, value_index in player_scores
                        ),
                    )
                )
        return self._rank(
            "Consolation Prize",
            "bench player points",
            "comparable starter points",
            candidates,
        )

    def defense_wins_championships(self, week: int) -> ChallengeResult:
        """Rank teams by their starting D/ST score."""
        candidates = self._best_player_per_team(
            self._sides(self._box_scores(week)),
            lambda player: getattr(player, "slot_position", "") == "D/ST",
            lambda player: float(getattr(player, "points", 0)),
        )
        return self._rank(
            "Defense Wins Championships",
            "starting D/ST points",
            "baseline",
            candidates,
        )

    def photo_finish(self, week: int) -> ChallengeResult:
        """Rank winning teams by their smallest winning-score difference."""
        candidates: list[ChallengeCandidate] = []
        for box_score in self._box_scores(week):
            home_team = getattr(box_score, "home_team", None)
            away_team = getattr(box_score, "away_team", None)
            if home_team is None or away_team is None:
                continue
            home_score = float(box_score.home_score)
            away_score = float(box_score.away_score)
            candidates.append(
                ChallengeCandidate(
                    str(home_team.team_name),
                    home_score,
                    away_score,
                    opponent_team=str(away_team.team_name),
                    eligible=home_score > away_score,
                )
            )
            candidates.append(
                ChallengeCandidate(
                    str(away_team.team_name),
                    away_score,
                    home_score,
                    opponent_team=str(home_team.team_name),
                    eligible=away_score > home_score,
                )
            )
        return self._rank(
            "Photo Finish",
            "team points",
            "opponent points",
            candidates,
            rank_order="ascending",
        )

    def lederhosen_bowl(self, week: int) -> ChallengeResult:
        """Rank starters from the Patriots-Lions game by fantasy points."""
        candidates = self._best_player_per_team(
            self._sides(self._box_scores(week)),
            lambda player: (
                self._is_starter(player)
                and (
                    (
                        getattr(player, "proTeam", "") == "NE"
                        and getattr(player, "pro_opponent", "") == "DET"
                    )
                    or (
                        getattr(player, "proTeam", "") == "DET"
                        and getattr(player, "pro_opponent", "") == "NE"
                    )
                )
            ),
            lambda player: float(getattr(player, "points", 0)),
        )
        return self._rank(
            "Lederhosen Bowl",
            "Munich-game starter points",
            "baseline",
            candidates,
        )

    def art_of_the_deal(self, week: int) -> ChallengeResult:
        """Rank traded starters still on the team that acquired them."""
        trade_types = {"TRADE_ACCEPT", "TRADE_UPHOLD"}
        acquired_players: set[tuple[int, int]] = set()
        transactions_without_legs: dict[int, set[int]] = {}
        for scoring_period in range(1, week + 1):
            for transaction in self._transactions(
                range(scoring_period, scoring_period + 1), trade_types
            ):
                trade_items = [
                    item
                    for item in getattr(transaction, "items", [])
                    if str(getattr(item, "type", "")).upper()
                    in {"TRADE", "TRADED"}
                ]
                missing_trade_legs = not trade_items
                for item in trade_items:
                    player_id = getattr(item, "playerId", None)
                    to_team_id = getattr(item, "to_team_id", None)
                    if player_id is None or to_team_id is None:
                        missing_trade_legs = True
                        continue
                    acquired_players.add((int(to_team_id), int(player_id)))

                team_id = self._team_id(getattr(transaction, "team", None))
                if missing_trade_legs and team_id is not None:
                    transactions_without_legs.setdefault(
                        scoring_period, set()
                    ).add(team_id)

        roster_cache: dict[int, dict[int, set[int]]] = {}

        def rosters_by_team(scoring_period: int) -> dict[int, set[int]]:
            if scoring_period not in roster_cache:
                rosters: dict[int, set[int]] = {}
                for box_score in self._box_scores(scoring_period):
                    for side in ("home", "away"):
                        team_id = self._team_id(
                            getattr(box_score, f"{side}_team", None)
                        )
                        if team_id is None:
                            continue
                        rosters.setdefault(team_id, set()).update(
                            int(player.playerId)
                            for player in getattr(box_score, f"{side}_lineup", [])
                            if getattr(player, "playerId", None) is not None
                        )
                roster_cache[scoring_period] = rosters
            return roster_cache[scoring_period]

        for scoring_period, team_ids in transactions_without_legs.items():
            if scoring_period <= 1:
                continue
            previous_rosters = rosters_by_team(scoring_period - 1)
            current_rosters = rosters_by_team(scoring_period)
            previous_owners: dict[int, set[int]] = {}
            for previous_team_id, player_ids in previous_rosters.items():
                for player_id in player_ids:
                    previous_owners.setdefault(player_id, set()).add(previous_team_id)

            non_trade_additions: set[tuple[int, int]] = set()
            for transaction in self._transactions(
                range(scoring_period, scoring_period + 1),
                {"FREEAGENT", "WAIVER"},
            ):
                if getattr(transaction, "status", None) not in (None, "EXECUTED"):
                    continue
                team_id = self._team_id(getattr(transaction, "team", None))
                if team_id is None:
                    continue
                for item in getattr(transaction, "items", []):
                    player_id = getattr(item, "playerId", None)
                    if (
                        str(getattr(item, "type", "")).upper() == "ADD"
                        and player_id is not None
                    ):
                        non_trade_additions.add((team_id, int(player_id)))

            for team_id in team_ids:
                new_players = current_rosters.get(team_id, set()) - previous_rosters.get(
                    team_id, set()
                )
                acquired_players.update(
                    (team_id, player_id)
                    for player_id in new_players
                    if any(
                        owner_id != team_id
                        for owner_id in previous_owners.get(player_id, set())
                    )
                    and (team_id, player_id) not in non_trade_additions
                )

        candidates: list[ChallengeCandidate] = []
        for box_score in self._box_scores(week):
            for side in ("home", "away"):
                team_object = getattr(box_score, f"{side}_team", None)
                team_id = self._team_id(team_object)
                if team_id is None:
                    continue
                team = str(getattr(team_object, "team_name", team_object))
                lineup = list(getattr(box_score, f"{side}_lineup", []))
                performances = [
                    (
                        float(getattr(player, "points", 0)),
                        str(getattr(player, "name", "Unknown")),
                    )
                    for player in lineup
                    if self._is_starter(player)
                    and (
                        team_id,
                        int(getattr(player, "playerId", -1)),
                    )
                    in acquired_players
                ]
                if performances:
                    best_value = max(value for value, _ in performances)
                    names = tuple(
                        sorted(
                            name
                            for value, name in performances
                            if value == best_value
                        )
                    )
                    candidates.append(
                        ChallengeCandidate(team, best_value, players=names)
                    )
        return self._rank(
            "Art of the Deal",
            "traded starter points",
            "baseline",
            candidates,
        )

    def biggest_loser(self, week: int) -> ChallengeResult:
        """Rank losing teams by their score."""
        candidates: list[ChallengeCandidate] = []
        for box_score in self._box_scores(week):
            home_team = getattr(box_score, "home_team", None)
            away_team = getattr(box_score, "away_team", None)
            if home_team is None or away_team is None:
                continue
            home_score = float(box_score.home_score)
            away_score = float(box_score.away_score)
            candidates.append(
                ChallengeCandidate(
                    str(home_team.team_name),
                    home_score,
                    away_score,
                    opponent_team=str(away_team.team_name),
                    eligible=home_score < away_score,
                    rank_value=home_score,
                )
            )
            candidates.append(
                ChallengeCandidate(
                    str(away_team.team_name),
                    away_score,
                    home_score,
                    opponent_team=str(home_team.team_name),
                    eligible=away_score < home_score,
                    rank_value=away_score,
                )
            )
        return self._rank(
            "Biggest Loser",
            "team points",
            "opponent points",
            candidates,
        )

    def bulls_eye(self, week: int) -> ChallengeResult:
        """Rank teams by absolute distance from their projected score."""
        candidates = [
            ChallengeCandidate(team, score, projected)
            for team, score, projected, _ in self._sides(self._box_scores(week))
        ]
        candidates = self._include_unavailable_league_teams(candidates)
        return self._rank(
            "Bulls-eye",
            "team points",
            "projected team points",
            candidates,
            operation="absolute_difference",
            rank_order="ascending",
        )

    def gone_but_not_forgotten(self, week: int = 14) -> ChallengeResult:
        """Rank teams seeded 7-12 after the requested week's standings."""
        standings = self._standings(week)
        eligible_teams: dict[int, str] = {}
        for place, team in enumerate(standings, start=1):
            team_id = self._team_id(team)
            if 7 <= place <= 12 and team_id is not None:
                eligible_teams[team_id] = str(getattr(team, "team_name", team))

        team_scores: dict[int, float] = {}
        for box_score in self._box_scores(week):
            for side in ("home", "away"):
                team = getattr(box_score, f"{side}_team", None)
                team_id = self._team_id(team)
                if team_id is not None:
                    team_scores[team_id] = float(getattr(box_score, f"{side}_score", 0))
        candidates = [
            ChallengeCandidate(
                team,
                team_scores.get(team_id),
            )
            for team_id, team in eligible_teams.items()
        ]
        return self._rank(
            "Gone but not forgotten",
            "team points",
            "baseline",
            candidates,
        )

    def legatron(self, week: int) -> ChallengeResult:
        """Rank teams by the longest made field goal in play-by-play data."""
        season = int(getattr(self.league_data, "season", 2026))
        try:
            pbp_week = load_regular_season_week(season, week)
        except Exception as error:
            logger.warning(
                "Could not load play-by-play data for season %s week %s: %s",
                season,
                week,
                error,
            )
            pbp_week = None

        pbp_has_rows = (
            pbp_week is not None
            and (
                int(getattr(pbp_week, "height", len(pbp_week)))
                > 0
            )
        )
        if pbp_has_rows:
            candidates: list[ChallengeCandidate] = []
            for team, _, _, lineup in self._sides(self._box_scores(week)):
                field_goals: list[tuple[float, str]] = []
                for player in lineup:
                    if not self._is_starter(player) or getattr(player, "position", "") != "K":
                        continue
                    player_name = str(getattr(player, "name", ""))
                    distance = longest_made_field_goal(pbp_week, player_name)
                    if distance is not None:
                        field_goals.append((distance, player_name))

                if field_goals:
                    best_distance = max(distance for distance, _ in field_goals)
                    names = tuple(
                        sorted(
                            name
                            for distance, name in field_goals
                            if distance == best_distance
                        )
                    )
                    candidates.append(
                        ChallengeCandidate(
                            team,
                            best_distance,
                            players=names,
                            details=f"{int(best_distance)}-yard field goal.",
                        )
                    )

            if candidates:
                candidates = self._include_unavailable_league_teams(candidates)
                return self._rank(
                    "Legatron",
                    "field-goal distance",
                    "baseline",
                    candidates,
                    rank_order="descending",
                )

        # ESPN's player stats only provide distance buckets, so retain the
        # provisional bucket result when play-by-play data cannot be loaded.
        thresholds = (
            ("madeFieldGoalsFrom60Plus", 60),
            ("madeFieldGoalsFrom50Plus", 50),
            ("madeFieldGoalsFrom40To49", 40),
            ("madeFieldGoalsFromUnder40", 0),
        )
        candidates: list[ChallengeCandidate] = []
        for team, _, _, lineup in self._sides(self._box_scores(week)):
            field_goals: list[tuple[float, str, int]] = []
            for player in lineup:
                if not self._is_starter(player):
                    continue
                for stat_name, threshold in thresholds:
                    if self._stat(player, stat_name) > 0:
                        field_goals.append(
                            (
                                float(threshold),
                                str(getattr(player, "name", "Unknown")),
                                threshold,
                            )
                        )
                        break
            if field_goals:
                best_threshold = max(value for value, _, _ in field_goals)
                names = tuple(
                    sorted(
                        name
                        for value, name, _ in field_goals
                        if value == best_threshold
                    )
                )
                candidates.append(
                    ChallengeCandidate(
                        team,
                        best_threshold,
                        players=names,
                        details=(
                            f"At least {int(best_threshold)} yards; exact kick "
                            "distance unavailable."
                        ),
                    )
                )
        return self._rank(
            "Legatron",
            "field-goal distance lower bound (yards)",
            "baseline",
            candidates,
            is_final=False,
            needs_additional_data=True,
            note="ESPN provides distance buckets, not the exact distance of each made kick.",
        )

    def sweet_sixteen(self, week: int) -> ChallengeResult:
        """Rank teams by their starter closest to 16 points, excluding DST."""
        candidates = self._best_player_per_team(
            self._sides(self._box_scores(week)),
            lambda player: (
                self._is_starter(player)
                and getattr(player, "position", "") != "D/ST"
                and getattr(player, "slot_position", "") != "D/ST"
            ),
            lambda player: float(getattr(player, "points", 0)),
            descending=False,
            reference_value=16.0,
            closest_to=16.0,
        )
        return self._rank(
            "Sweet 16",
            "starter points",
            "target points",
            candidates,
            operation="absolute_difference",
            rank_order="ascending",
        )

    def hail_mary(self, week: int) -> ChallengeResult:
        """Rank teams by their starting QB's longest passing touchdown."""
        season = int(getattr(self.league_data, "season", 2026))
        try:
            pbp_week = load_regular_season_week(season, week)
        except Exception as error:
            logger.warning(
                "Could not load play-by-play data for season %s week %s: %s",
                season,
                week,
                error,
            )
            pbp_week = None

        pbp_has_rows = (
            pbp_week is not None
            and (
                int(getattr(pbp_week, "height", len(pbp_week)))
                > 0
            )
        )
        if pbp_has_rows:
            candidates: list[ChallengeCandidate] = []
            for team, _, _, lineup in self._sides(self._box_scores(week)):
                touchdown_lengths: list[tuple[float, str]] = []
                for player in lineup:
                    if not self._is_starter(player) or getattr(player, "position", "") != "QB":
                        continue
                    player_name = str(getattr(player, "name", ""))
                    distance = longest_passing_touchdown(pbp_week, player_name)
                    if distance is not None:
                        touchdown_lengths.append((distance, player_name))

                if touchdown_lengths:
                    best_distance = max(distance for distance, _ in touchdown_lengths)
                    names = tuple(
                        sorted(
                            name
                            for distance, name in touchdown_lengths
                            if distance == best_distance
                        )
                    )
                    candidates.append(
                        ChallengeCandidate(
                            team,
                            best_distance,
                            players=names,
                            details=f"{int(best_distance)}-yard passing touchdown.",
                        )
                    )

            if candidates:
                candidates = self._include_unavailable_league_teams(candidates)
                return self._rank(
                    "Hail Mary",
                    "passing touchdown distance",
                    "baseline",
                    candidates,
                    rank_order="descending",
                )

        # ESPN's player stats do not include play-level touchdown distances.
        candidates: list[ChallengeCandidate] = []
        for team, _, _, lineup in self._sides(self._box_scores(week)):
            qbs = [
                player
                for player in lineup
                if self._is_starter(player)
                and getattr(player, "position", "") == "QB"
                and self._stat(player, "passingTouchdowns") > 0
            ]
            if qbs:
                candidates.append(
                    ChallengeCandidate(
                        team,
                        None,
                        None,
                        tuple(
                            sorted(
                                str(getattr(player, "name", "Unknown"))
                                for player in qbs
                            )
                        ),
                        "Starting QB threw a passing TD; TD distance is unavailable.",
                    )
                )
        return self._rank(
            "Hail Mary",
            "passing touchdown distance",
            "baseline",
            candidates,
            is_final=False,
            needs_additional_data=True,
            note="ESPN's player stats do not include play-level touchdown distances.",
        )
