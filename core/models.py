from decimal import Decimal
from typing import Dict, Tuple, Optional
from django.db import models
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType

from django.db.models import Sum, Q, DecimalField
from django.db.models.functions import Coalesce

from Server.settings import CONSTANCE_CONFIG


class Country(models.Model):
    name = models.CharField(max_length=30, unique=True)
    flag = models.FileField(upload_to='countries/flags/', null=True, blank=True)

    def __str__(self):
        return self.name


class League(models.Model):
    # If you try to delete a Country, PROTECT stops you if Leagues still exist
    id = models.PositiveIntegerField(primary_key=True)  # custom PK
    country = models.ForeignKey(Country, on_delete=models.PROTECT)
    name = models.CharField(max_length=50)
    regular_league = models.BooleanField(default=False)
    in_season = models.BooleanField(default=False)
    season_start = models.DateField(null=True, blank=True, default=None)
    season_end = models.DateField(null=True, blank=True, default=None)
    season_year = models.PositiveIntegerField(null=True, blank=True, default=None)
    is_used = models.BooleanField(default=False)
    last_updated_date = models.DateField(null=True, blank=True, default=None)
    logo = models.ImageField(upload_to='leagues/logos/', null=True, blank=True)
    hierarchy = models.PositiveIntegerField(null=True, blank=True)  # hierarchy of leagues in the country

    def __str__(self):
        return f"{self.name} ({self.country.name})"


class Team(models.Model):
    id = models.IntegerField(primary_key=True)  # from API
    name = models.CharField(max_length=50)
    is_active = models.BooleanField(default=True)  # if the team is active in the league
    is_played = models.BooleanField(default=False)  # if the team have played fixture (not solved fixture)
    # PROTECT ensures you can't delete a League/Country that has active teams
    country = models.ForeignKey(Country, on_delete=models.PROTECT, null=True, blank=True)
    league = models.ForeignKey(League, on_delete=models.PROTECT, null=True, blank=True)
    has_league_changes = models.BooleanField(default=False)

    all_bets = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, default=0)

    # guaranteed plus
    gp_all_bets = models.DecimalField(max_digits=10, decimal_places=2, default='0.00')

    extra_bets = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, default=0)
    last_played_date = models.DateField(null=True, blank=True, default=None)
    no_draw = models.IntegerField(null=True, blank=True, default=0)
    logo = models.ImageField(upload_to='teams/logos/', null=True, blank=True)

    # Add these lines to tell your editor about the related names
    home_fixtures: models.Manager['Fixture']
    away_fixtures: models.Manager['Fixture']

    def __str__(self):
        return self.name

    def get_fixtures(self):
        return {
            'current': Fixture.objects.filter(
                Q(home_id=self.id) | Q(away_id=self.id)
            ).order_by('-date'),

            'archived': ArchivedFixture.objects.filter(
                Q(home_id=self.id) | Q(away_id=self.id)
            ).order_by('-date')
        }

    @classmethod
    def get_total_all_bets(cls, field_name='all_bets'):
        """Calculates the sum of all_bets for every team in the table."""
        result = cls.objects.aggregate(
            total=Coalesce(
                Sum(field_name),
                0,
                output_field=DecimalField()
            )
        )
        return result['total']

    @property
    def recent_league_change(self):
        """Returns the single most recent TeamLeagueHistory instance, or None."""
        return self.league_histories.first()


class Fixture(models.Model):
    api_sport_id = models.IntegerField(db_index=True, default=0)  # api sport fixture id
    fixture_id = models.BigIntegerField(unique=True, db_index=True, default=0)  # I generate this

    home_id = models.IntegerField()
    away_id = models.IntegerField()

    home_team_name = models.CharField(max_length=50)
    away_team_name = models.CharField(max_length=50)
    home_team_bet = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    away_team_bet = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)

    # guaranteed plus bet
    home_team_gp_bet = models.DecimalField(max_digits=7, decimal_places=2, default='0.00')
    away_team_gp_bet = models.DecimalField(max_digits=7, decimal_places=2, default='0.00')

    home_team_money_to_recover = models.DecimalField(max_digits=7, decimal_places=2, default='0.00')
    away_team_money_to_recover = models.DecimalField(max_digits=7, decimal_places=2, default='0.00')
    home_team_entry_for_recovery_with_bet = models.IntegerField(default=0)  # the entry in forrecover table
    away_team_entry_for_recovery_with_bet = models.IntegerField(default=0)  # the entry in forrecover table

    home_team_profit = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    away_team_profit = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    home_team_plus = models.DecimalField(max_digits=5, decimal_places=2, default='0.00')
    away_team_plus = models.DecimalField(max_digits=5, decimal_places=2, default='0.00')

    # guaranteed plus win
    home_team_gp_plus = models.DecimalField(max_digits=5, decimal_places=3, default='0.000')
    away_team_gp_plus = models.DecimalField(max_digits=5, decimal_places=3, default='0.000')

    home_team_plus_used_for_recovery = models.BooleanField(default=False)
    away_team_plus_used_for_recovery = models.BooleanField(default=False)

    league = models.ForeignKey(League, on_delete=models.PROTECT)
    league_round = models.CharField(max_length=50, null=True, blank=True)
    country = models.ForeignKey(Country, on_delete=models.PROTECT)
    coefficient = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    is_played = models.BooleanField(default=False)
    status = models.CharField(max_length=20, default="Not Started")
    date = models.DateTimeField()
    home_score = models.IntegerField(null=True, blank=True)
    away_score = models.IntegerField(null=True, blank=True)

    home_n_play = models.IntegerField(default=0)
    away_n_play = models.IntegerField(default=0)

    season = models.PositiveIntegerField()

    sources = models.JSONField(default=dict, blank=True)



    class Meta:
        # This ensures that whenever you query Fixtures,
        # they are automatically sorted by date and time.
        ordering = ['date']

    @property
    def is_draw(self) -> bool:

        home: int | None = self.home_score
        away: int | None = self.away_score

        if home is None or away is None:
            return False

        return home == away

    @property
    def total_fixture_bet(self):
        # Use 'or 0' to handle cases where the match hasn't been played yet
        h_bet = self.home_team_bet or Decimal('0.00')
        a_bet = self.away_team_bet or Decimal('0.00')

        h_gp_bet = self.home_team_gp_bet or Decimal('0.00')
        a_gp_bet = self.away_team_gp_bet or Decimal('0.00')

        total_bet = h_bet + a_bet + h_gp_bet + a_gp_bet

        return total_bet

    @property
    def can_be_resolved(self):
        """return True if all are True:
        self.is_played and
        self.status == 'Match Finished' and
        self.home_score is not None and
        self.away_score is not None"""

        # 1. Check if the match is played
        # 2. Check the status string
        # 3. Ensure scores are not None (NULL in DB)
        return (
                self.is_played and
                self.status == 'Match Finished' and
                self.home_score is not None and
                self.away_score is not None
        )

    @property
    def does_teams_have_played_fixtures(self):
        not_settled_fixtures = Fixture.objects.filter(
            Q(home_id=self.home_id) | Q(away_id=self.home_id) |
            Q(home_id=self.away_id) | Q(away_id=self.away_id),
            is_played=True
        ).exclude(id=self.pk).order_by('-date')

        # teams doesnt have other not settled fixtures
        if not not_settled_fixtures:
            return None

        messages = []
        for fixture in not_settled_fixtures:
            # Determine which team is the culprit
            if fixture.home_id == self.home_id or fixture.away_id == self.home_id:
                team_name = self.home_team_name
            else:
                team_name = self.away_team_name

            # Format the date (e.g., "Jan 27")
            date_str = fixture.date.strftime("%b %d")
            messages.append(f"{team_name} played on {date_str}")

        # Join multiple conflicts with a comma or separator
        return "Already played: " + ", ".join(set(messages))

    @classmethod
    def get_total_live_bets(cls):
        """
        Calculates the sum of all home_team_bet and away_team_bet
        across the entire database.
        """
        totals = cls.objects.aggregate(
            all_home_bets=Coalesce(
                Sum('home_team_bet'),
                0,
                output_field=DecimalField()
            ),
            all_away_bets=Coalesce(
                Sum('away_team_bet'),
                0,
                output_field=DecimalField()
            )
        )
        # Sum the two results together
        return totals['all_home_bets'] + totals['all_away_bets']

    @property
    def home_team(self):
        """Връща обекта Team за домакина по home_id."""
        try:
            return Team.objects.get(id=self.home_id)
        except Team.DoesNotExist:
            return None

    @property
    def away_team(self):
        """Връща обекта Team за госта по away_id."""
        try:
            return Team.objects.get(id=self.away_id)
        except Team.DoesNotExist:
            return None

    def __str__(self):
        home_name = self.home_team_name if self.home_team_name else "Unknown"
        away_name = self.away_team_name if self.away_team_name else "Unknown"
        return f"{home_name} vs {away_name} ({self.date})"


class ArchivedFixture(models.Model):
    api_sport_id = models.IntegerField(db_index=True, default=0)  # api sport fixture id
    fixture_id = models.BigIntegerField(db_index=True, null=True, blank=True)  # I generate this
    # Keep the core data
    home_team_name = models.CharField(max_length=50)
    away_team_name = models.CharField(max_length=50)

    # Financial results
    home_id = models.IntegerField(db_index=True)
    away_id = models.IntegerField(db_index=True)
    home_team_bet = models.DecimalField(max_digits=7, decimal_places=2)
    away_team_bet = models.DecimalField(max_digits=7, decimal_places=2)

    home_team_gp_bet = models.DecimalField(max_digits=7, decimal_places=2, default='0.00')
    away_team_gp_bet = models.DecimalField(max_digits=7, decimal_places=2, default='0.00')

    home_team_profit = models.DecimalField(max_digits=7, decimal_places=2)
    away_team_profit = models.DecimalField(max_digits=7, decimal_places=2)
    home_team_plus = models.DecimalField(max_digits=5, decimal_places=2)
    away_team_plus = models.DecimalField(max_digits=5, decimal_places=2)

    # guaranteed plus win
    home_team_gp_plus = models.DecimalField(max_digits=5, decimal_places=3, default='0.000')
    away_team_gp_plus = models.DecimalField(max_digits=5, decimal_places=3, default='0.000')

    home_team_money_to_recover = models.DecimalField(max_digits=7, decimal_places=2, default='0.00')
    away_team_money_to_recover = models.DecimalField(max_digits=7, decimal_places=2, default='0.00')
    home_team_entry_for_recovery_with_bet = models.IntegerField(default=0)
    away_team_entry_for_recovery_with_bet = models.IntegerField(default=0)

    # home_team_plus_used_to_recover = models.DecimalField(max_digits=7, decimal_places=2, default='0.00')
    # away_team_plus_used_to_recover = models.DecimalField(max_digits=7, decimal_places=2, default='0.00')
    # home_team_entry_for_recovery_with_plus = models.IntegerField(default=0)  # the entry in forrecover table
    # away_team_entry_for_recovery_with_plus = models.IntegerField(default=0)  # the entry in forrecover table
    home_team_plus_used_for_recovery = models.BooleanField(default=False)
    away_team_plus_used_for_recovery = models.BooleanField(default=False)

    # Match Details
    coefficient = models.DecimalField(max_digits=5, decimal_places=2)
    home_score = models.IntegerField()
    away_score = models.IntegerField()
    is_draw = models.BooleanField()
    date = models.DateTimeField()
    league_name = models.CharField(max_length=100)  # Store name as string for archive
    league = models.ForeignKey(League, on_delete=models.PROTECT, null=True, blank=True)
    league_round = models.CharField(max_length=50, null=True, blank=True)
    country = models.ForeignKey(Country, on_delete=models.PROTECT, null=True, blank=True)
    season = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=20, null=True, blank=True)
    is_played = models.BooleanField(null=True, blank=True)
    sources = models.JSONField(default=dict, blank=True)
    archived_at = models.DateTimeField(auto_now_add=True)
    home_n_play = models.IntegerField(default=0)
    away_n_play = models.IntegerField(default=0)

    class Meta:
        ordering = ['date']

    @staticmethod
    def get_team_history(team_id):
        # This finds all matches where the team was either Home or Away
        history = ArchivedFixture.objects.filter(
            Q(home_id=team_id) | Q(away_id=team_id)
        ).order_by('date')  # Sort by newest date first

        return history


class Settings(models.Model):
    # Your single stats
    min_bet = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, help_text="Minimum bet")
    avg_coefficient = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True,
                                          help_text="Average coefficient")
    avg_perc_draw = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True,
                                        help_text="Average percentage draw per round")
    rounds_for_earning_back = models.IntegerField(default=0, help_text="Round to earn back")
    use_plus_for_recover = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Settings"
        verbose_name_plural = "Settings"

    def save(self, *args, **kwargs):
        """
        Forces the primary key to 1. No matter how many times
        'save' is called, it will only ever update the first row.
        """
        self.pk = 1
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        """
        Optional: Prevents deleting the settings row
        to ensure the app always has data.
        """
        pass

    @classmethod
    def load(cls):
        """
        The key helper method.
        Ensures the row exists and returns it in one go.
        """
        obj, created = cls.objects.get_or_create(pk=1)
        return obj


class TrackingValue(models.Model):
    # We define the three types here
    TYPE_CHOICES = [
        ('PROFIT', 'Profit'),
        ('BET', 'Bet'),
        ('PLUS_EARNED', 'Plus earned'),
        ('PLUS_USED', 'Plus used'),
        ('ALL_BETS_SNAPSHOT_START', 'All bets start of week'), # all bets for all teams start of week "Monday"
        ('ALL_BETS_SNAPSHOT_END', 'All bets end of week'), # all bets for all teams end of week "Sunday"
    ]

    date = models.DateField(db_index=True)
    category = models.CharField(max_length=30, db_index=True)
    amount = models.DecimalField(max_digits=15, decimal_places=2, default=0)

    class Meta:
        # This ensures we only have ONE row per date PER category
        unique_together = ('date', 'category')
        ordering = ['-date']

    @classmethod
    def get_total_available_plus(cls):
        totals = cls.objects.aggregate(
            earned=Coalesce(
                Sum('amount', filter=Q(category='PLUS_EARNED')),
                0,
                output_field=DecimalField()  # <--- Add this
            ),
            used=Coalesce(
                Sum('amount', filter=Q(category='PLUS_USED')),
                0,
                output_field=DecimalField()  # <--- Add this
            )
        )
        return totals['earned'] - totals['used']


class ForRecover(models.Model):
    id = models.AutoField(primary_key=True)
    team = models.ForeignKey(
        Team,
        on_delete=models.PROTECT,
        null=True,  # 👈 IMPORTANT
        blank=True
    )
    date_added_to_recover = models.DateTimeField(auto_now_add=True)
    # team_id = models.IntegerField(db_index=True)  # from API
    team_name = models.CharField(max_length=50)
    bets_writen_off = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    gp_bets_writen_off = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    gp_bets_recovered = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    bets_recovered = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    plus_used_to_recover = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    plus_used_manual = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    fixtures_played = models.IntegerField(default=0)  # fixtures played to recover the sum
    fixtures_recovered = models.IntegerField(default=0)  # draw fixtures contributed for recovery
    # total_bets_to_recover = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    date_recovered = models.DateTimeField(null=True, blank=True, default=None)
    is_recovered = models.BooleanField(default=False)

    @property
    def bets_to_recover(self):
        bets_to_recover = ((self.bets_writen_off + self.gp_bets_writen_off) -
                                                (self.bets_recovered
                                                  + self.plus_used_to_recover
                                                  + self.gp_bets_recovered
                                                  + self.plus_used_manual))
        if bets_to_recover <= Decimal('0.00'):
            bets_to_recover = Decimal('0.00')
        return bets_to_recover

    @staticmethod
    def get_all_recovery_data():
        recoveries = ForRecover.objects.all().order_by('date_added_to_recover')

        return recoveries


class RecoverFixture(models.Model):
    for_recover = models.ForeignKey(
        ForRecover,
        on_delete=models.CASCADE,
        related_name="fixtures_for_recover"
    )

    fixture_id = models.BigIntegerField(db_index=True, null=True, blank=True)

    team = models.ForeignKey(Team, on_delete=models.SET_NULL, null=True, blank=True)
    value = models.DecimalField(max_digits=10, decimal_places=2)
    date = models.DateTimeField(auto_now_add=True, db_index=True)

    VALUE_TYPES = (
        ("bet", "Bet"),
        ("plus", "Plus"),
        ("manual_plus", "Manual Plus"),
        ("gp_bets", "GP bets"),
    )

    value_type = models.CharField(max_length=12, choices=VALUE_TYPES)

    class Meta:
        indexes = [
            models.Index(fields=["fixture_id"]),
            models.Index(fields=["for_recover"]),
        ]

    @property
    def fixture_data(self):
        # First look in active Fixtures
        fixture = Fixture.objects.filter(fixture_id=self.fixture_id).first()
        if fixture:
            return fixture
        # If not found, look in Archived
        return ArchivedFixture.objects.filter(fixture_id=self.fixture_id).first()


class ExternalMapping(models.Model):
    # 1. The External Data
    provider = models.CharField(
        max_length=50,
        help_text="Bookmaker or API name",
        default="api-sports"
    )

    external_name = models.CharField(
        max_length=100,
        help_text="The name exactly as it comes from the API"
    )

    country = models.ForeignKey(
        'Country',  # string representation of the model is legit
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text="Specify if this external name is country-specific (e.g., Premier League)"
    )

    # 2. The Generic Link to your internal models
    # This allows this row to point to a Team, a League, OR a Country
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)

    object_id = models.PositiveIntegerField(null=True, blank=True)   # blank so later object can be hooked

    # this returns None if 'content_type', 'object_id' are null (object don't exist in internal DB)
    internal_object = GenericForeignKey('content_type', 'object_id')

    # bookmaker name for the object
    bet365_name = models.CharField(max_length=100, default='not set')

    # 3. Metadata
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # Prevents duplicate mappings for the same external name within the same model type
        constraints = [
            models.UniqueConstraint(
                fields=[
                    'provider',
                    'external_name',
                    'content_type',
                    'country'
                ],
                name='unique_external_mapping'
            )
        ]

        indexes = [
            models.Index(
                fields=['provider', 'content_type', 'external_name', 'country'],
                name='mapping_lookup_idx'
            ),
            models.Index(
                fields=['content_type', 'object_id'],
                name='mapping_object_idx'
            )
        ]


    def __str__(self):
        country_str = f" ({self.country.name})" if self.country else "Unknown"
        return f"{self.external_name}{country_str} -> {self.internal_object}"

    @staticmethod
    def get_country_mappings() -> dict:
        return dict(
            ExternalMapping.objects.filter(
                content_type=ContentType.objects.get_for_model(Country)
            ).values_list('external_name', 'object_id')
        )

    @staticmethod
    def get_league_mappings() -> Dict[Tuple[str, Optional[int]], Optional[int]]:
        queryset = ExternalMapping.objects.filter(
            content_type=ContentType.objects.get_for_model(League)
        ).values_list('external_name', 'country_id', 'object_id')

        return {(name, country_id): obj_id for name, country_id, obj_id in queryset}


class PendingImport(models.Model):
    # Helpful to know where/when it came from
    source = models.CharField(max_length=50, default="Chrome Extension")
    scraped_from = models.CharField(max_length=30, default='Not provided')
    created_at = models.DateTimeField(auto_now_add=True)

    # Store the entire raw JSON payload here
    data = models.JSONField()

    # Use this to keep track of processed batches
    is_processed = models.BooleanField(default=False)
    are_fixtures_imported = models.BooleanField(default=False)

    def __str__(self):
        return f"""Import from {self.source} at {self.created_at}. 
                Processed: {self.is_processed}
                Fixtures imported: {self.are_fixtures_imported}"""


class TeamLeagueHistory(models.Model):
    class StatusChoices(models.TextChoices):
        PROMOTION = 'Promotion', 'Promotion'
        RELEGATION = 'Relegation', 'Relegation'

    # Primary key (Django auto-creates 'id' as AutoField if omitted,
    # but defined explicitly here per your requirement)
    id = models.BigAutoField(primary_key=True)

    team = models.ForeignKey(
        'Team',
        on_delete=models.CASCADE,
        related_name='league_histories'
    )
    old_league = models.ForeignKey(
        League,
        on_delete=models.PROTECT,
        related_name='teams_promoted_relegated_from',
        null=True,
        blank=True
    )
    new_league = models.ForeignKey(
        League,
        on_delete=models.PROTECT,
        related_name='teams_promoted_relegated_to'
    )
    status = models.CharField(
        max_length=20,
        choices=StatusChoices.choices
    )
    showed_ui = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.team.name}: {self.old_league} -> {self.new_league} ({self.status})"


class ConstanceAuditLog(models.Model):

    CONSTANCE_CHOICES = [(key, key) for key in CONSTANCE_CONFIG.keys()]

    key = models.CharField(
        max_length=255,
        choices=CONSTANCE_CHOICES,  # Това прави полето dropdown в админ панела
        default='',
        verbose_name="Име на настройка"
    )

    old_value = models.TextField(blank=True, null=True, verbose_name="Стара стойност")
    new_value = models.TextField(blank=True, null=True, verbose_name="Нова стойност")
    changed_at = models.DateTimeField(auto_now_add=True, verbose_name="Дата и час на промяна")

    class Meta:
        verbose_name = "История промени на залози"
        verbose_name_plural = "История промени на залози"
        ordering = ['-changed_at']  # Най-новите отгоре

    def __str__(self):
        return f"{self.key} променена на {self.changed_at.strftime('%Y-%m-%d %H:%M:%S')}"