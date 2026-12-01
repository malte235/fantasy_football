import re
import unicodedata
from collections.abc import Iterable
from typing import Any

import nflreadpy as nfl
import polars as pl


def load_regular_season_week(season: int, week: int) -> Any:
    """Load PBP rows for one regular-season week."""
    pbp = nfl.load_pbp(seasons=season)
    return pbp.filter(
        (pl.col("season") == season)
        & (pl.col("season_type") == "REG")
        & (pl.col("week") == week)
    )


def _normalized_name(name: Any) -> str:
    text = unicodedata.normalize("NFKD", str(name or ""))
    return "".join(
        character
        for character in text.lower()
        if character.isalpha() or character.isdigit()
    )


def _normalized_name_parts(name: Any) -> list[str]:
    words = re.findall(r"[A-Za-z]+", str(name or ""))
    suffixes = {"jr", "sr", "ii", "iii", "iv", "v"}
    while words and words[-1].lower() in suffixes:
        words.pop()
    return [word.lower() for word in words]


def pbp_name_matches(player_name: Any, pbp_name: Any) -> bool:
    """Match a full ESPN name to PBP forms such as P.Mayer or Ch.Mayer."""
    full_name = _normalized_name(player_name)
    pbp_parts = str(pbp_name or "").strip().lower().split(".", 1)
    if len(pbp_parts) != 2:
        return full_name == _normalized_name(pbp_name)

    prefix = "".join(character for character in pbp_parts[0] if character.isalpha())
    surname = "".join(character for character in pbp_parts[1] if character.isalpha())
    name_parts = _normalized_name_parts(player_name)
    if not prefix or not surname or not name_parts:
        return False

    first_name = name_parts[0]
    return first_name.startswith(prefix) and (
        full_name.endswith(surname) or surname in full_name
    )


def _records(pbp: Any) -> Iterable[dict[str, Any]]:
    if hasattr(pbp, "iter_rows"):
        yield from (
            dict(row)
            for row in pbp.iter_rows(named=True)
        )
        return
    if hasattr(pbp, "to_dict"):
        yield from (
            dict(row)
            for row in pbp.to_dict(orient="records")
        )
        return
    for row in pbp:
        yield dict(row)


def longest_passing_touchdown(pbp: Any, player_name: str) -> float | None:
    """Return a player's longest passing touchdown in yards."""
    distances = [
        float(row["passing_yards"])
        for row in _records(pbp)
        if float(row.get("pass_touchdown", 0) or 0) == 1
        and row.get("passing_yards") is not None
        and pbp_name_matches(
            player_name,
            row.get("passer_player_name") or row.get("passer"),
        )
    ]
    return max(distances) if distances else None


def longest_made_field_goal(pbp: Any, player_name: str) -> float | None:
    """Return a player's longest made field goal in yards."""
    distances = [
        float(row["kick_distance"])
        for row in _records(pbp)
        if float(row.get("field_goal_attempt", 0) or 0) == 1
        and str(row.get("field_goal_result", "")).lower() == "made"
        and row.get("kick_distance") is not None
        and pbp_name_matches(player_name, row.get("kicker_player_name"))
    ]
    return max(distances) if distances else None


def longest_passing_touchdowns(pbp: Any) -> Any:
    """Group passing touchdowns by PBP player name."""
    return (
        pbp.filter(pl.col("pass_touchdown") == 1)
        .group_by("passer_player_name")
        .agg(pl.col("passing_yards").max().alias("longest_passing_td"))
        .sort("longest_passing_td", descending=True)
        .drop_nulls("passer_player_name")
    )


def longest_made_field_goals(pbp: Any) -> Any:
    """Group made field goals by PBP kicker name."""
    return (
        pbp.filter(
            (pl.col("field_goal_attempt") == 1)
            & (pl.col("field_goal_result") == "made")
        )
        .group_by("kicker_player_name")
        .agg(pl.col("kick_distance").max().alias("longest_field_goal"))
        .sort("longest_field_goal", descending=True)
        .drop_nulls("kicker_player_name")
    )
