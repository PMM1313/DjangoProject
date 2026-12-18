from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP, ROUND_UP, ROUND_CEILING
from typing import Optional

import requests, traceback
from django.contrib.contenttypes.models import ContentType
from django.db import transaction, IntegrityError
from datetime import datetime, timedelta, date
from django.core.exceptions import ObjectDoesNotExist

from django.db.models import F, Min, Max, Sum, DecimalField, QuerySet
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from django.utils import timezone

from django.conf import settings

from .mapping import create_mapping
from .country import CountryService
from .league import LeagueService
from .team import TeamService
from .stats import TrackingValues
from .bet import calculate_required_bet
from .. import services
from ..models import Team, Fixture, Country, League, Settings, ArchivedFixture, ExternalMapping, TeamLeagueHistory, \
    TrackingValue
from .for_recover import use_plus_for_recovery
from constance import config


class FixtureService:
    API_URL = getattr(settings, 'API_URL')
    API_KEY = getattr(settings, 'API_KEY')
    TIMEZONE = getattr(settings, 'TIMEZONE')

    # ---------- FETCH ----------

    @staticmethod
    def fetch_from_api(date_to_fetch: str):
        params = {"date": date_to_fetch, "timezone": FixtureService.TIMEZONE}
        headers = {
            'x-apisports-key': FixtureService.API_KEY,
        }

        response = requests.get(FixtureService.API_URL, headers=headers, params=params)
        if response.status_code != 200:
            raise Exception(f"API request failed: {response.status_code} {response.text}")

        data = response.json()

        # Check for API-specific errors (like "Plan restricted")
        if data.get("errors"):
            # The errors field can be a list or a dict, we extract the messages
            error_msgs = data["errors"]
            if isinstance(error_msgs, dict):
                messages = [f"{v}" for v in data["errors"].values()]
                error_msg = " | ".join(messages)
            else:
                error_msg = str(data["errors"])

            # This will be caught by the 'except' block in your view
            raise Exception(f"API Error: {error_msg}")

        return data["response"]

    @staticmethod  # used in the import tab to fetch all teams for a country and import to mapping table
    def fetch_teams_for_a_country_view(country_id):

        country = get_object_or_404(Country, id=country_id)

        # Задаваме името на държавата спрямо това, което API-то очаква (напр. "Czech-Republic")
        # Можеш да имаш поле в Country за API име или да го мапваш директно
        api_country_name = country.name.replace(" ", "-")

        url = f"https://v3.football.api-sports.io/teams?country={api_country_name}"
        headers = {
            'x-apisports-key': getattr(settings, 'API_KEY'),
        }

        try:
            response = requests.get(url, headers=headers)
            if response.status_code != 200:
                raise Exception("API request failed")

            data = response.json()
            teams_list = data.get("response", [])

        except Exception as e:
            raise Exception(f"Error connecting to API: {str(e)}")

        # Връщаме HTML шаблон с отборите, за да ги избере потребителят
        context = {
            'country': country,
            'api_teams': teams_list,
        }
        return context

    # ---------- PROCESS AND SAVE BULK ----------

    def fetch_and_save_fixtures(self, date_from, date_to):
        print(f"Fetch and save method called.")
        start_date = datetime.strptime(date_from, '%Y-%m-%d').date()
        end_date = datetime.strptime(date_to, '%Y-%m-%d').date()
        current_day = start_date

        fixtures_data = []

        while current_day <= end_date:
            # Reusing existing single-day fetcher
            fixtures = FixtureService.fetch_from_api(current_day.isoformat())
            fixtures_data.extend(fixtures)
            current_day += timedelta(days=1)

        print(f"From: {start_date}, To: {end_date}, Fixtures:{len(fixtures_data)}")

        # 1. Get all tracked IDs once to avoid hitting the DB in every loop iteration
        # existing_country_ids = set(Country.objects.values_list("id", flat=True))
        country_cache = {
            c.name: c for c in Country.objects.all()
        }
        # Own DB mappings and current mappings during this execution
        country_mappings = ExternalMapping.get_country_mappings()
        league_mappings = ExternalMapping.get_league_mappings()

        tracked_team_ids = set(Team.objects.filter(is_active=True).values_list('id', flat=True))
        used_league_ids = set(League.objects.filter(is_used=True).values_list("id", flat=True))
        existing_fixtures = set(Fixture.objects.values_list("home_id", "away_id", "league_id"))
        processed_league_logos = set()
        processed_team_logos = set()
        processed_country_flags = set()

        results = {
            'created': 0,
            'updated': 0,
            'errors': []
        }

        print(f"Tracked leagues: {used_league_ids}")

        for item in fixtures_data:
            h_id = item["teams"]["home"]["id"]
            a_id = item["teams"]["away"]["id"]
            h_name = item["teams"]["home"]["name"]
            a_name = item["teams"]["away"]["name"]
            league_id = item['league']['id']
            season = item["league"]["season"]

            # year_as_int = int(item['fixture']['date'][:4])

            # 2. Check if at least one team is tracked
            is_h_tracked = h_id in tracked_team_ids
            is_a_tracked = a_id in tracked_team_ids
            is_league_tracked = league_id in used_league_ids

            # 4. Parse Date
            # If your model is DateField (not DateTimeField), use .date()
            fixture_date_and_start_time = datetime.fromisoformat(item["fixture"]["date"])

            # COUNTRY take care of the country for each fixture
            # 1 ADD TO DB
            # Lookup during fixture loop
            raw_country_name = item['league'].get("country")

            if raw_country_name is None:
                print(f'league {item["league"]} doesnt have country ! Country: {raw_country_name}')

            if raw_country_name:

                if raw_country_name in country_cache:
                    country_obj = country_cache[raw_country_name]
                    # Full model access:
                    # print(country_obj.id)  # Country ID
                    # print(country_obj.name)  # Country Name
                    # print(country_obj.flag)  # Flag path/file
                else:
                    country_obj = CountryService.get_or_create_country(name=raw_country_name)
                    country_cache[raw_country_name] = country_obj
                    print(f"Country created in DB {country_obj}")

                # Save country_obj on the league dictionary
                item["country_db_object"] = country_obj

            # 2 ADD TO MAPPING - Country and League  (all of them)
            # --- STEP 2: Create country Mapping (Only if not already mapped) ---
            if raw_country_name not in country_mappings:
                mapping = create_mapping(
                    external_name=raw_country_name,
                    model_class=Country,
                    object_id=country_obj.id
                )
                # Mark as mapped so subsequent loop iterations don't re-run DB update
                country_mappings[raw_country_name] = country_obj.id
                print(f"Country created in Mappings {raw_country_name}")

            # MAP LEAGUE IF NOT MAPPED
            external_league_name = item['league'].get("name")
            if (external_league_name, country_obj.id) not in league_mappings:
                league_mappings[(external_league_name, country_obj.id)] = None

                create_mapping(
                    external_name= external_league_name,
                    model_class=League,
                    country_id=country_obj.id,
                )

                print(f'League: {external_league_name}, Country: {country_obj.name} added to Mappings table !')

            # 3 CHECK FOR FLAG
            # check for country flag if not download it
            # Check if the flag field is empty (no file path in DB)
            if country_obj and country_obj.id not in processed_country_flags:
                if not country_obj.flag:
                    flag_url = item['league'].get('flag')
                    if flag_url:
                        # using league method to download the flag, same as league logo
                        LeagueService.download_image_to_field(flag_url, country_obj.flag)
                        country_obj.save()  # Commit the new flag path to DB

                        country_cache[raw_country_name] = country_obj
                        print(f"Country flag downloaded for {country_obj}")

                # Mark it as processed so we skip it for subsequent fixtures of the same country
                processed_country_flags.add(country_obj.id)

            # print(f"step 1")
            # Skip current fixture if neither team is in our "Main" tracked table, and leagues is not used too
            if not is_h_tracked and not is_a_tracked and not is_league_tracked:
                # print(f"step 1-2")

                # Clean up of fixtures that won`t be played (home/away league not tracked)
                # 1. Check the local memory set FIRST
                if (h_id, a_id, league_id) in existing_fixtures:
                    # Delete fixture in db if teams and league are not tracked
                    Fixture.objects.filter(home_id=h_id, away_id=a_id, league_id=league_id).delete()
                    existing_fixtures.discard((h_id, a_id, league_id))
                    # print(f"step 1-3")

                continue

            # print(f"step 1-4")

            league_obj = League.objects.filter(id=item["league"]["id"]).select_related('country').first()
            item["league"]["db_object"] = league_obj

            # print(f"step 1-5")
            # in case some of the 2 teams are tracked but league not in DB
            if not league_obj:
                league_obj = LeagueService.update_or_create_league(item["league"])
                item["league"]["db_object"] = league_obj
                print(f"League: {league_obj.name}, Country: {league_obj.country} added to DB")
                # check for logo and download it if not


            # If league object is created in DB, map to object in mapping table
            league_mappings[(external_league_name, country_obj.id)] = league_id

            mapping = ExternalMapping.objects.filter(
                external_name=external_league_name,
                country=country_obj,
                object_id__isnull=True
            ).first()

            if mapping and league_obj:
                mapping.internal_object = league_obj
                mapping.save(update_fields=["content_type", "object_id"])

            print(f"External League mapping mapped to internal DB object: "
                  f"{external_league_name} to internal DB object: {league_obj}")

            # print(f"step 1-6")
            # check for league logo already processed/downloaded, if not download it
            if league_obj.id not in processed_league_logos:
                if not league_obj.logo:
                    logo_url = item['league'].get('logo')
                    if logo_url:
                        LeagueService.download_image_to_field(logo_url, league_obj.logo)
                        league_obj.save()  # Commits to the instance/staged transaction

                # Mark it as processed so subsequent iterations skip the DB lookups/downloads
                processed_league_logos.add(league_obj.id)



            # print(f"step 2-1")

            # League tracked → auto-import teams for new team that are not in DB, but league is tracked
            # and check if the round is regular season round, so not add teams that play in Promotion (not working)
            # for upper league and are actually in lower league, but API provides upper league ID     (not working)
            # this is removed because in South America they have different names for the rounds
            # and item['league']['round'].startswith("Regular Season"):
            # upper row was for Promotion matches logic, now teams in promotion will be added to DB
            if is_league_tracked:
                # Define a list of team data to check
                teams_to_check = [
                    (h_id, h_name, is_h_tracked),
                    (a_id, a_name, is_a_tracked)
                ]

                for team_id, team_name, is_tracked in teams_to_check:
                    if not is_tracked:  # if team not in DB add it, because league is tracked

                        TeamService.create_team_in_db({
                            "id": team_id,
                            "name": team_name,
                            "league": league_obj,
                            "country": country_obj,
                            "is_active": True
                        })
                        tracked_team_ids.add(team_id)

                # check for team logo

            # print(f"step 2-2")
            # 3. Check for existing fixture using IDs. can be updated here if new date, match status...
            if (h_id, a_id, league_id) in existing_fixtures:
                Fixture.objects.filter(home_id=h_id, away_id=a_id).update(
                    home_score=item["score"]["fulltime"]["home"],
                    away_score=item["score"]["fulltime"]["away"],
                    status=item["fixture"]["status"]["long"],
                    date=fixture_date_and_start_time,
                )

                continue  # fixture updated, continue to next fixture

            # print(f"step 2-3")

            # 1. Try to fetch the home and away team objects from your database
            home_team_internal = Team.objects.filter(id=item["teams"]["home"]["id"]).first()
            away_team_internal = Team.objects.filter(id=item["teams"]["away"]["id"]).first()

            # 2. Set names: Use internal name if object exists, else fallback to API-Sports name
            # if internal team name exist cast it to the fixture to use internal team names, if not use
            # provided names rom API

            item["teams"]["home"]["name"] = home_team_internal.name if home_team_internal else h_name
            item["teams"]["away"]["name"] = away_team_internal.name if away_team_internal else a_name

            # for team in [home_team_internal, away_team_internal]:
            #     if team:
            #         # use league obj because i will need it if team has new league to set foreign key
            #         # this check mean that team in DB has different league id than in fixture, so i check for
            #         # regular season, that means the league is actual league, not a CUP
            #         # 2. Check all 3 conditions:
            #         #    a) Team is in a different league
            #         #    b) Target league is flagged as a regular league (not a cup/tournament)
            #         #    c) The match is part of the regular season (case-insensitive check)
            #         round_str = str(item.get('league', {}).get('round', ''))
            #         is_different_league = team.league_id != league_obj.id
            #         is_regular_league = league_obj.regular_league
            #         is_regular_season_match = round_str.lower().startswith("regular season")
            #
            #         if is_different_league and is_regular_league and is_regular_season_match:
            #             # Trigger your league transition / tracking logic here
            #
            #             # Store reference to old league object
            #             old_league_obj = team.league  # Current league before changing
            #
            #             # Determine status using league id comparison less is bigger league
            #             if league_obj.id < old_league_obj.id:
            #                 movement_status = TeamLeagueHistory.StatusChoices.PROMOTION
            #             else:
            #                 movement_status = TeamLeagueHistory.StatusChoices.RELEGATION
            #
            #             with transaction.atomic():
            #                 # A. Create the history record
            #                 TeamLeagueHistory.objects.create(
            #                     team=team,
            #                     old_league=old_league_obj,
            #                     new_league=league_obj,
            #                     status=movement_status,
            #                     showed_ui=0
            #                 )
            #
            #                 # B. Update team's current league and flag
            #                 team.league = league_obj
            #                 team.has_league_changes = True
            #                 team.save(update_fields=['league', 'has_league_changes'])

            # update or create the fixture
            # print(f"step 2-4")
            try:
                # Writhing fixture to DB
                # Wrap ONLY the individual DB write in an atomic transaction
                with transaction.atomic():
                    fixture_obj = self.create_or_update_fixture_in_db(item, source_name="Api-Sports")
                    results['created'] += 1

                    # check for league change for each team
                    LeagueService.check_for_league_change(fixture_obj, home_team_internal, away_team_internal)

                    # print(f"step 2-5")
                    existing_fixtures.add((h_id, a_id, league_id))

            except Exception as e:
                print(f"❌ Failed to save fixture {item['teams']['home']['name']} "
                      f"vs {item['teams']['away']['name']}: {e}")
                print(traceback.format_exc())
                results['errors'].append({
                    'fixture': f"{item['teams']['home']['name']} vs {item['teams']['away']['name']}",
                    'api_id': item['fixture']['id'],
                    'error': str(e)
                })
                continue  # Safe to continue! The broken transaction rolled back cleanly.

            # print(f"step 2-6")
            # check for team logos
            # At the bottom of the loop:
            for side in ['home', 'away']:
                team_id = item['teams'][side]['id']

                if team_id not in processed_team_logos:
                    team_obj = Team.objects.filter(id=team_id).first()
                    if team_obj and not team_obj.logo:
                        team_logo_url = item['teams'][side].get('logo')
                        if team_logo_url:
                            LeagueService.download_image_to_field(team_logo_url, team_obj.logo)
                            team_obj.save()

                    # Mark as processed so we don't query or download for this team again
                    processed_team_logos.add(team_id)
            # print(f"step 2-7")
            # The corrected, more accurate version:
            league_status = f"League: {league_obj} Used:{is_league_tracked}"
            status = f"{item['teams']['home']['name']}: {is_h_tracked}, " \
                     f"{item['teams']['away']['name']}: {is_a_tracked}"

            # print(f"step 2-8")
            print(f"Created: {item['teams']['home']['name']} vs {item['teams']['away']['name']} "
                  f"(Tracked: {status}) ({league_status})")

        return results

    def create_or_update_fixture_in_db(self, fixture, source_name="Unknown"):

        # 1. Safely handle date (check if it's already a datetime object or a string)
        raw_date = fixture["fixture"]["date"]
        if isinstance(raw_date, str):
            fixture_date = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
            fixture["fixture"]["date"] = fixture_date
        else:
            fixture_date = raw_date

        fixture_id = self.generate_fixture_id(
            fixture_date,
            fixture["teams"]["home"]["id"],
            fixture["teams"]["away"]["id"],
            fixture_date.year
        )

        current_timestamp = timezone.now().isoformat()

        # 2. Safely resolve League and Country objects
        league_obj = fixture["league"].get("db_object")
        country_obj = (
            league_obj.country if (league_obj and league_obj.country)
            else fixture.get("country_db_object")
        )

        # 3. Update or Create
        fixture_in_db = Fixture.objects.filter(fixture_id=fixture_id).first()

        if fixture_in_db:
            if not fixture_in_db.sources:
                fixture_in_db.sources = {}

            fixture_in_db.sources[source_name] = current_timestamp

            if fixture_in_db.date != fixture_date:
                fixture_in_db.date = fixture_date

            fixture_in_db.save()
            return fixture_in_db
        else:
            sources = {source_name: current_timestamp}

            fixture_in_db = Fixture.objects.create(
                api_sport_id=fixture["fixture"]['id'],
                fixture_id=fixture_id,
                home_id=fixture["teams"]["home"]["id"],
                away_id=fixture["teams"]["away"]["id"],
                home_team_name=fixture["teams"]["home"]["name"],
                away_team_name=fixture["teams"]["away"]["name"],
                league=league_obj,
                league_round=fixture['league'].get('round', ''),
                country=country_obj,  # Safely handles None
                date=fixture_date,
                home_score=fixture["score"]["fulltime"]["home"],
                away_score=fixture["score"]["fulltime"]["away"],
                status=fixture["fixture"]["status"]["long"],
                season=fixture["league"]["season"],
                sources=sources,
            )
            return fixture_in_db

    @staticmethod
    def prepare_scraped_data_to_db_fixture_format(raw_fixture):

        league_id = raw_fixture.get('league_id')
        home_id = raw_fixture.get('home_team_id')
        away_id = raw_fixture.get('away_team_id')

        if not all([league_id, home_id, away_id]):
            return

        try:
            league_db_obj = League.objects.select_related('country').get(id=league_id)

            # Build the exact dictionary required by create_or_update_fixture_in_db
            formatted_fixture = {
                "fixture": {
                    "id": None,  # Manual scraping won't have the API-Sport provider ID
                    "date": raw_fixture.get('date'),  # Must be a clean ISO format string
                    "status": {
                        "long": "Not Started"
                    }
                },
                "league": {
                    "db_object": league_db_obj,
                    "round": "Regular Season",
                    "season": league_db_obj.season_year  # FIX: This matches fixture["league"]["season"]
                },
                "teams": {
                    "home": {
                        "id": home_id,
                        "name": raw_fixture.get('home_team_internal_name')
                    },
                    "away": {
                        "id": away_id,
                        "name": raw_fixture.get('away_team_internal_name')
                    }
                }
            }

            return formatted_fixture

        except League.DoesNotExist:
            print(f"❌ League ID {league_id} not found.")
            raise
        except Exception as fixture_error:
            print(f"❌ Error: {str(fixture_error)}")
            raise fixture_error

    @staticmethod
    def get_grouped_fixtures():
        """
        Fetches all fixtures grouped by Country and League,
        ordered by Country, League, and chronological Date/Time.
        Used for gathering all fixtures for the Fixtures tab
        """
        fixtures = list(
            Fixture.objects
                .select_related('country', 'league')
                .order_by('country__name', 'league__name', 'date')
        )

        # 1. Gather all unique team IDs
        team_ids = set()
        for f in fixtures:
            if f.home_id:
                team_ids.add(f.home_id)
            if f.away_id:
                team_ids.add(f.away_id)

        # 2. Get teams that have league changes flag = True
        changed_team_ids = set(
            Team.objects.filter(id__in=team_ids, has_league_changes=True)
                .values_list('id', flat=True)
        )

        # 3. Fetch the most recent history entry for each of these teams
        #    Iterating over ordered history entries ensures we keep only the latest per team.
        team_history_map = {}
        if changed_team_ids:
            histories = (
                TeamLeagueHistory.objects
                    .filter(team_id__in=changed_team_ids)
                    .select_related('old_league', 'new_league')
                    .order_by('team_id', '-created_at')
            )
            for h in histories:
                if h.team_id not in team_history_map:
                    team_history_map[h.team_id] = h  # First entry encountered is the latest

        # 4. Attach status and showed_ui data to fixture instances
        for f in fixtures:
            f.home_league_change = team_history_map.get(f.home_id)
            f.away_league_change = team_history_map.get(f.away_id)

        # 5. Group using defaultdict
        grouped = defaultdict(lambda: defaultdict(list))
        for fixture in fixtures:
            grouped[fixture.country][fixture.league].append(fixture)

        # 6. Convert to plain dict for Django Template compatibility
        return {
            country: dict(leagues)
            for country, leagues in sorted(grouped.items(), key=lambda x: x[0].name)
        }

    @staticmethod
    def play_match(fixture_id, coefficient):
        with transaction.atomic():
            # 1. Fetch the fixture
            fixture = get_object_or_404(Fixture, fixture_id=fixture_id)
            fixture.coefficient = Decimal(str(coefficient))
            coef = fixture.coefficient
            total_bets = Decimal('0.00')  # sum both teams current bet for DB

            # Find Team objects
            home_team = Team.objects.filter(id=fixture.home_id).first()
            away_team = Team.objects.filter(id=fixture.away_id).first()

            # 2. Process Home and Away Teams
            for side, team in [('home', home_team), ('away', away_team)]:

                bet, profit, plus = Decimal('0.00'), Decimal('0.00'), Decimal('0.00')
                n_play = 0

                if team:
                    all_bets = Decimal(str(team.all_bets or 0))
                    today = timezone.localdate()

                    # 1. Calculate the rounded-up bet
                    bet = calculate_required_bet(all_bets, coef)
                    total_bets += bet  # sum both team bets

                    # 2. Total money in and out
                    total_return = bet * coef
                    total_cost = all_bets + bet

                    # 3. Calculate EXACT 10% Profit (Target Markup)
                    # We round this to nearest to keep the ledger clean
                    profit = (total_cost * Decimal('0.10')).quantize(Decimal('0.01'), rounding=ROUND_UP)

                    # 4. Calculate PLUS (The actual surplus)
                    # Total Return - (Original Debt + Current Bet + 10% Profit)
                    plus = total_return - (total_cost + profit)
                    plus = max(Decimal('0'), plus).quantize(Decimal('0.01'), rounding=ROUND_UP)

                    n_play = team.no_draw + 1

                    # save the last played date in the team and mark as played
                    Team.objects.filter(pk=team.id).update(last_played_date=today, is_played=True)

                # 5. Save to fixture
                setattr(fixture, f"{side}_team_bet", bet)
                setattr(fixture, f"{side}_team_profit", profit)
                setattr(fixture, f"{side}_team_plus", plus)

                setattr(fixture, f"{side}_n_play", n_play)

            # 6. Saving total bets to DB
            TrackingValues.add_entry(total_bets, "BET", entry_date=fixture.date)

            # Check if always plus is active

            if config.ALLWAYS_PLUS:
                fixture = FixtureService.calculate_always_plus(fixture)

            # case when ALLWAYS PLUS is not active but there are gp_all_bets
            # to recover for teams with this value greater than 0
            elif not config.ALLWAYS_PLUS:
                gp_all_bets_away = fixture.away_team.gp_all_bets if fixture.away_team else Decimal('0.00')
                gp_all_bets_home = fixture.home_team.gp_all_bets if fixture.home_team else Decimal('0.00')
                total_gp_bets = gp_all_bets_home + gp_all_bets_away
                if total_gp_bets > Decimal('0.00'): # option is OFF but there is gp_all_bets to recover
                    fixture = FixtureService.calculate_always_plus(fixture)

            # 3. Finalize Fixture
            fixture.is_played = True
            fixture.save()

            return fixture

    @staticmethod
    @transaction.atomic
    def resolve_fixture(fixture_id: int):
        try:
            # 1. LOCK the fixture row so no other process can resolve it simultaneously
            fixture: Fixture = Fixture.objects.select_for_update().get(fixture_id=fixture_id)

            is_draw = None

            home_team_id = fixture.home_id
            away_team_id = fixture.away_id

            home_team = Team.objects.filter(id=home_team_id).first()
            away_team = Team.objects.filter(id=away_team_id).first()

            # for the weekly correction snapshot, because if its draw, these values are reseted to 0
            home_team_all_bets = (home_team.all_bets or Decimal('0.00')) if home_team else Decimal('0.00')
            away_team_all_bets = (away_team.all_bets or Decimal('0.00')) if away_team else Decimal('0.00')

            if fixture.is_draw and fixture.is_played and fixture.status == 'Match Finished':
                is_draw = True
                # check if use_plus_for_recover is True and use it for recover
                settings = Settings.load()
                use_plus_for_recover = settings.use_plus_for_recover

                Team.objects.filter(id__in=[home_team_id, away_team_id]).update(
                    all_bets=Decimal('0.00'),
                    extra_bets=Decimal('0.00'),
                    gp_all_bets=Decimal('0.00'),
                    no_draw=0,
                    is_played=False
                )

                # 3. TRACKING: Record the success for the day
                # Sum them here to minimize DB hits
                profit = fixture.home_team_profit + fixture.away_team_profit
                all_plus = fixture.home_team_plus + fixture.away_team_plus

                TrackingValues.add_entry(profit, "PROFIT", entry_date=fixture.date)

                if all_plus > Decimal('0.00'):

                    if use_plus_for_recover:
                        plus_used = use_plus_for_recovery(fixture)
                        all_plus = fixture.home_team_plus + fixture.away_team_plus

                    # this has to be last, so if plus is used for recovery to be writen in DB
                    # if all plus is used by use_plus_for_recovery(fixture), all_plus will be Decimal 0
                    TrackingValues.add_entry(all_plus, "PLUS_EARNED", entry_date=fixture.date)


            # logic for Fixture not draw, but played and match finished
            elif not fixture.is_draw and fixture.is_played and fixture.status == 'Match Finished':
                is_draw = False
                # 4. ATOMIC INCREMENT: Add 1 to the current DB value
                # Coalesce ensures that if no_draw is NULL, it starts at 0
                # За домакина
                Team.objects.filter(id=home_team_id).update(
                    all_bets=Coalesce(F('all_bets'), Decimal('0.00')) + fixture.home_team_bet,
                    gp_all_bets=F('gp_all_bets') + fixture.home_team_gp_bet,
                    no_draw=Coalesce(F('no_draw'), 0) + 1,
                    is_played=False
                )

                # За госта
                Team.objects.filter(id=away_team_id).update(
                    all_bets=Coalesce(F('all_bets'), Decimal('0.00')) + fixture.away_team_bet,
                    gp_all_bets=F('gp_all_bets') + fixture.away_team_gp_bet,
                    no_draw=Coalesce(F('no_draw'), 0) + 1,
                    is_played=False
                )


            # Logic that cheks the need for weeks snapshot correction
            # Checking the need to adjust past sunday and next monday week snapshots
            # if fixture is not resolving in its week
            # Compute Bulgarian local calendar dates
            local_fixture_date = timezone.localtime(fixture.date).date()
            current_local_date = timezone.localtime(timezone.now()).date()

            # Calculate week-ending Sundays (weekday 6)
            fixture_sunday = local_fixture_date + timedelta(days=(6 - local_fixture_date.weekday()))
            current_sunday = current_local_date + timedelta(days=(6 - current_local_date.weekday()))

            is_past_week = fixture_sunday < current_sunday

            if is_past_week:
                current_date = timezone.localdate()

                this_monday = current_date - timedelta(days=current_date.weekday())

                total_correction_amount = Decimal('0.00')
                is_addition = False  # Flag to track whether we are adding or subtracting

                if fixture.is_draw and fixture.is_played and fixture.status == 'Match Finished':
                    # 1. Fetch the Team instances safely using the ID fields for a draw

                    total_correction_amount = home_team_all_bets + away_team_all_bets
                    is_addition = False  # Subtract for draws

                    ### for the ND brackets monday snapshot ###
                    teams_with_bets = [
                        (home_team, home_team_all_bets),
                        (away_team, away_team_all_bets),
                    ]

                    TrackingValues.update_no_draw_brackets(
                        teams_with_bets=teams_with_bets,
                        is_draw=is_draw,
                        snapshot_date=this_monday,
                    )
                    ### END for the ND brackets monday snapshot ###


                elif not fixture.is_draw and fixture.is_played and fixture.status == 'Match Finished':
                    # 2. Use current fixture bets only for non-draws
                    home_bet = fixture.home_team_bet or Decimal('0.00')
                    away_bet = fixture.away_team_bet or Decimal('0.00')

                    total_correction_amount = home_bet + away_bet
                    is_addition = True  # Add for non-draws

                    ### for the ND brackets monday snapshot ###
                    teams_with_bets = [(home_team, home_bet), (away_team, away_bet),]

                    TrackingValues.update_no_draw_brackets(
                        teams_with_bets=teams_with_bets,
                        is_draw=is_draw,
                        snapshot_date=this_monday,
                    )
                    ### END for the ND brackets monday snapshot ###

                # All bets snapshot correction
                if total_correction_amount > Decimal('0.00'):
                    next_monday = fixture_sunday + timedelta(days=1)

                    # Determine the F() expression based on whether we are adding or subtracting
                    sunday_expr = F('amount') + total_correction_amount if is_addition else F(
                        'amount') - total_correction_amount
                    monday_expr = F('amount') + total_correction_amount if is_addition else F(
                        'amount') - total_correction_amount

                    # A. Update target Sunday (ALL_BETS_SNAPSHOT_END)
                    sunday_snapshot, _ = TrackingValue.objects.get_or_create(
                        date=fixture_sunday,
                        category='ALL_BETS_SNAPSHOT_END',
                        defaults={'amount': Decimal('0.00')}
                    )
                    TrackingValue.objects.filter(pk=sunday_snapshot.pk).update(amount=sunday_expr)

                    # B. Update following Monday (ALL_BETS_SNAPSHOT_START)
                    monday_snapshot, _ = TrackingValue.objects.get_or_create(
                        date=next_monday,
                        category='ALL_BETS_SNAPSHOT_START',
                        defaults={'amount': Decimal('0.00')}
                    )
                    TrackingValue.objects.filter(pk=monday_snapshot.pk).update(amount=monday_expr)

            # 5. ARCHIVE & CLEANUP
            # Create the permanent history record before deleting the active fixture
            FixtureService._create_archive_entry(fixture)
            fixture.delete()

            # =========================================================
            # 🔍 POST-CONDITION VALIDATION (The Verification Phase)
            # =========================================================

            # Check A: Verify the active fixture was ACTUALLY deleted from DB
            if Fixture.objects.filter(fixture_id=fixture_id).exists():
                raise ValueError(f"Post-check failed: Fixture {fixture_id} still exists in active table!")

            # Check B: Verify the archive record was ACTUALLY created
            if not ArchivedFixture.objects.filter(fixture_id=fixture_id).exists():
                raise ValueError(f"Post-check failed: Archive record for {fixture_id} was not created!")

            # Check C: Verify team stats updated as expected (e.g., for draw, no_draw must be 0)
            if fixture.is_draw:
                # Query only the teams that actually exist in your database
                teams_to_check = Team.objects.filter(id__in=[home_team_id, away_team_id])

                # If any existing team fails to have no_draw == 0, raise an error
                if teams_to_check.exists() and teams_to_check.exclude(no_draw=0).exists():
                    raise ValueError(f"Post-check failed: Team stats were not reset to 0 for fixture {fixture_id}!")

            print(f"✅ Successfully resolved and verified fixture {fixture_id}.")

        except ObjectDoesNotExist:
            print(f"Resolve failed: Fixture {fixture_id} does not exist in DB.")
            raise ValueError(f"Fixture {fixture_id} not found.")

        except Exception as e:
            print(f"Error resolving fixture {fixture_id}: {e}")
            # Re-raise so @transaction.atomic automatically rolls back all DB changes
            raise

    @staticmethod
    @transaction.atomic
    def resolve_fixtures_in_bulk():
        """Resolves all resolvable fixtures
        1. Checks for Match status == 'Match Finished'"""

        # take all fixtures with match status 'Match Finished'
        finished_fixtures: QuerySet[Fixture] = Fixture.objects.filter(status="Match Finished")

        # iterate tru every one and solve them
        for fixture in finished_fixtures:

            if fixture.can_be_resolved:

                FixtureService.resolve_fixture(fixture.fixture_id)





    @staticmethod
    def resolve_fixture_canceled(fixture_id):
        pass

    @staticmethod
    def _create_archive_entry(fixture):
        """
        Internal helper to map and create the archive record.
        """
        return ArchivedFixture.objects.create(
            fixture_id=fixture.fixture_id,
            api_sport_id=fixture.api_sport_id,
            home_id=fixture.home_id,
            away_id=fixture.away_id,
            home_team_name=fixture.home_team_name,
            away_team_name=fixture.away_team_name,
            home_team_bet=fixture.home_team_bet or 0,
            away_team_bet=fixture.away_team_bet or 0,

            # guaranteed plus bet
            home_team_gp_bet=fixture.home_team_gp_bet or Decimal('0.00'),
            away_team_gp_bet=fixture.away_team_gp_bet or Decimal('0.00'),

            home_team_money_to_recover=fixture.home_team_money_to_recover or 0,
            away_team_money_to_recover=fixture.away_team_money_to_recover or 0,
            home_team_entry_for_recovery_with_bet=fixture.home_team_entry_for_recovery_with_bet or 0,
            away_team_entry_for_recovery_with_bet=fixture.away_team_entry_for_recovery_with_bet or 0,
            home_team_plus_used_for_recovery=fixture.home_team_plus_used_for_recovery or False,
            away_team_plus_used_for_recovery=fixture.away_team_plus_used_for_recovery or False,
            # home_team_plus_used_to_recover=fixture.home_team_plus_used_to_recover,
            # away_team_plus_used_to_recover=fixture.away_team_plus_used_to_recover,
            # home_team_entry_for_recovery_with_plus=fixture.home_team_entry_for_recovery_with_plus,
            # away_team_entry_for_recovery_with_plus=fixture.away_team_entry_for_recovery_with_plus,
            home_team_profit=fixture.home_team_profit or 0,
            away_team_profit=fixture.away_team_profit or 0,
            home_team_plus=fixture.home_team_plus or 0,
            away_team_plus=fixture.away_team_plus or 0,

            # guaranteed plus
            home_team_gp_plus=fixture.home_team_gp_plus or Decimal('0.000'),
            away_team_gp_plus=fixture.away_team_gp_plus or Decimal('0.000'),

            coefficient=fixture.coefficient or 0,
            home_score=fixture.home_score,
            away_score=fixture.away_score,
            is_draw=fixture.is_draw,
            date=fixture.date,
            status=fixture.status,
            league_name=fixture.league.name,
            league=fixture.league,
            league_round=fixture.league_round,
            country=fixture.country,
            season=fixture.season,
            is_played=fixture.is_played,
            home_n_play=fixture.home_n_play,
            away_n_play = fixture.away_n_play,
            sources=fixture.sources
        )

    @staticmethod
    def fetch_scores_and_statuses():

        # Get the earliest and latest fixture dates from the DB
        bounds = Fixture.objects.aggregate(
            first_date=Min('date'),
            last_date=Max('date')
        )

        # 2. Extract Date objects with fallback
        # If first_date is 2024-05-01 15:30:00, .date() makes it 2024-05-01
        start_date = bounds['first_date'].date() if bounds['first_date'] else date.today()
        db_end = bounds['last_date'].date() if bounds['last_date'] else date.today()

        # This ensures we don't waste API calls on future dates
        end_date = min(db_end, date.today())

        # 3. Initialize loop variables
        current_day = start_date
        fixtures_data = []
        updated_fixtures = []

        # Tracking for Toast Summary
        success_dates = []
        error_dates = []

        # 4. The Fetching Loop
        while current_day <= end_date:
            day_str = current_day.isoformat()
            try:
                # Attempt to fetch for the specific day
                fixtures = FixtureService.fetch_from_api(day_str)
                fixtures_data.extend(fixtures)
                success_dates.append(day_str)
                print(f"✅ Successfully fetched {len(fixtures)} fixtures for {current_day}")
            except Exception as e:
                error_dates.append(day_str)
                # If API plan limits hit, we just skip this day and continue
                print(f"⚠️ Error !!! .... skipping {current_day}: {str(e)}")

            current_day += timedelta(days=1)

        # loop finished
        existing_fixtures = set(Fixture.objects.values_list("home_id", "away_id"))
        fixtures_updated = 0

        for item in fixtures_data:
            h_id = item["teams"]["home"]["id"]
            a_id = item["teams"]["away"]["id"]

            if (h_id, a_id) in existing_fixtures:
                # 1. Fetch the specific instance
                obj = Fixture.objects.filter(home_id=h_id, away_id=a_id).first()

                if obj:
                    # 2. Update the attributes
                    obj.home_score = item["score"]["fulltime"]["home"]
                    obj.away_score = item["score"]["fulltime"]["away"]
                    obj.status = item["fixture"]["status"]["long"]
                    obj.date = datetime.fromisoformat(item["fixture"]["date"])

                    # 3. Save it (this triggers signals and model logic)
                    obj.save()

                    fixtures_updated += 1
                    updated_fixtures.append(item)  # Use .append() not .extend() for a single item
                    continue

        print(f"Scores and Statuses updated ! Fixtures updated: {fixtures_updated}")
        print(f"Sync complete. Total days fetched: {(end_date - start_date).days + 1}")

        return {
            "updated_count": fixtures_updated,
            "success_dates": success_dates,
            "error_dates": error_dates
        }

    @staticmethod
    def generate_fixture_id(date_obj, home_id: int, away_id: int, year: Optional[int]) -> int:
        # season (4) + month (2) + day (2) + league (4) + home (5) + away (5)

        year_str = '0000'

        if year is None:
            my_date = date.today()

            # Option A: Using .year and str()
            year_str = my_date.strftime('%Y')

        elif year:
            year_str = str(year)

        # Option B: Using .strftime() (Cleanest for formatting)

        month_str = str(date_obj.month).zfill(2)
        day_str = str(date_obj.day).zfill(2)
        # league_str = str(league_id).zfill(4)
        home_str = str(home_id).zfill(5)
        away_str = str(away_id).zfill(5)

        fixture_id_str = f"{year_str}{month_str}{day_str}{home_str}{away_str}"
        return int(fixture_id_str)

    @staticmethod
    def calculate_always_plus(fixture):
        """
        Checks home and away teams. If a team has a bet > 0 and its current plus
        is lower than config.ALLWAYS_PLUS_AMOUNT, calculates the required gp_bet
        to recover past bets and hit the target plus amount.
        """

        target_plus = config.ALLWAYS_PLUS_AMOUNT
        coefficient = fixture.coefficient
        denominator = coefficient - Decimal('1.00')

        def compute_bet_and_plus(gp_all_bets, current_plus):
            numerator = gp_all_bets + target_plus - current_plus
            raw_bet = numerator / denominator

            # 1. Round UP to 2 decimal places for the stake
            gp_bet = raw_bet.quantize(Decimal('0.01'), rounding=ROUND_CEILING)

            # 2. Calculate exact net win (gp_plus) to 3 decimal places
            total_invested = gp_all_bets + gp_bet
            payout = (gp_bet * coefficient).quantize(Decimal('0.001'), rounding=ROUND_HALF_UP)
            gp_plus = (payout - total_invested).quantize(Decimal('0.001'), rounding=ROUND_HALF_UP)

            return gp_bet, gp_plus

        # --- 1. Check Home Team ---
        if fixture.home_team_bet and fixture.home_team_bet > Decimal('0'):
            current_plus = fixture.home_team_plus if fixture.home_team_plus is not None else Decimal('0.00')
            if current_plus < target_plus:
                try:
                    team = Team.objects.get(id=fixture.home_id)
                    gp_all_bets = team.gp_all_bets or Decimal('0.00')
                    gp_bet, gp_plus = compute_bet_and_plus(gp_all_bets, current_plus)

                    fixture.home_team_gp_bet = gp_bet
                    fixture.home_team_gp_plus = gp_plus

                except Team.DoesNotExist:
                    pass

        # --- 2. Check Away Team ---
        if fixture.away_team_bet and fixture.away_team_bet > Decimal('0'):
            current_plus = fixture.away_team_plus if fixture.away_team_plus is not None else Decimal('0.00')
            if current_plus < target_plus:
                try:
                    team = Team.objects.get(id=fixture.away_id)
                    gp_all_bets = team.gp_all_bets or Decimal('0.00')
                    gp_bet, gp_plus = compute_bet_and_plus(gp_all_bets, current_plus)

                    fixture.away_team_gp_bet = gp_bet
                    fixture.away_team_gp_plus = gp_plus

                except Team.DoesNotExist:
                    pass

        return fixture

    @staticmethod
    def prepare_fixture_for_ui(fixture):
        """
        Prepare a fixture with all additional data required by the UI.
        - league change for a team
        """
        FixtureService._attach_league_changes([fixture])

        # Add other UI-specific preparation here when needed.

        return fixture

    @staticmethod
    def _attach_league_changes(fixtures):
        """
        Adds additional data to fixture object to be used in UI
        Attach the latest league-change history to one or more fixtures.
        Accepts a single Fixture or an iterable of fixtures.
        """
        if isinstance(fixtures, Fixture):
            fixtures = [fixtures]
        else:
            fixtures = list(fixtures)

        team_ids = {
            team_id
            for f in fixtures
            for team_id in (f.home_id, f.away_id)
            if team_id
        }

        changed_team_ids = set(
            Team.objects.filter(
                id__in=team_ids,
                has_league_changes=True,
            ).values_list("id", flat=True)
        )

        team_history_map = {}

        if changed_team_ids:
            histories = (
                TeamLeagueHistory.objects
                .filter(team_id__in=changed_team_ids)
                .select_related("old_league", "new_league")
                .order_by("team_id", "-created_at")
            )

            for history in histories:
                if history.team_id not in team_history_map:
                    team_history_map[history.team_id] = history

        for f in fixtures:
            f.home_league_change = team_history_map.get(f.home_id)
            f.away_league_change = team_history_map.get(f.away_id)

        return fixtures

    @staticmethod
    def get_total_gp_plus_for_draws():
        """
        Сумира home_team_gp_plus и away_team_gp_plus за завършени (is_played=True),
        приключили (status='Match Finished') мачове, които са завършили наравно (is_draw=True).
        Забележка: Тъй като is_draw е property в модела, филтрираме по home_score == away_score.
        """
        result = Fixture.objects.filter(
            is_played=True,
            status='Match Finished',
            home_score__isnull=False,
            away_score__isnull=False,
            home_score=F('away_score')  # Еквивалент на is_draw при базата данни
        ).aggregate(
            total_home_gp=Coalesce(Sum('home_team_gp_plus'), Decimal('0.000'), output_field=DecimalField()),
            total_away_gp=Coalesce(Sum('away_team_gp_plus'), Decimal('0.000'), output_field=DecimalField())
        )

        return result['total_home_gp'] + result['total_away_gp']

    @staticmethod
    def get_total_gp_plus_for_draws_from_arh():
        """
        Сумира home_team_gp_plus и away_team_gp_plus от архива за завършени наравно мачове.
        """
        result = ArchivedFixture.objects.filter(
            is_played=True,
            status='Match Finished',
            is_draw=True
        ).aggregate(
            total_home_gp=Coalesce(Sum('home_team_gp_plus'), Decimal('0.000'), output_field=DecimalField()),
            total_away_gp=Coalesce(Sum('away_team_gp_plus'), Decimal('0.000'), output_field=DecimalField())
        )

        return result['total_home_gp'] + result['total_away_gp']

