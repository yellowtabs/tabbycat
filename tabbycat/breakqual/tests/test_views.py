import json
import logging

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.test import TestCase

from actionlog.models import ActionLogEntry
from breakqual.models import BreakingTeam
from draw.models import Debate
from results.models import BallotSubmission, TeamScore
from utils.tests import CompletedTournamentTestMixin, ConditionalTableViewTestsMixin, suppress_logs


class BreakingTeamsViewTestMixin(ConditionalTableViewTestsMixin):
    view_name = 'breakqual-public-teams'
    view_toggle_preference = 'public_features__public_breaking_teams'

    def get_view_reverse_kwargs(self):
        kwargs = super().get_view_reverse_kwargs()
        kwargs['category'] = self.break_category_slug
        return kwargs

    def expected_row_counts(self):
        category = self.tournament.breakcategory_set.get(slug=self.break_category_slug)
        return [category.breaking_teams.count()]

    def test_view_enabled(self):
        # Suppress standings queryset info logging
        with suppress_logs('standings.metrics', logging.INFO):
            super().test_view_enabled()


class PublicOpenBreakingTeamsViewTest(BreakingTeamsViewTestMixin, TestCase):
    break_category_slug = 'open'


class PublicESLBreakingTeamsViewTest(BreakingTeamsViewTestMixin, TestCase):
    break_category_slug = 'esl'


class PublicNoviceBreakingTeamsViewTest(BreakingTeamsViewTestMixin, TestCase):
    break_category_slug = 'novice'


class AdminBreakingTeamsViewTest(CompletedTournamentTestMixin, TestCase):

    def setUp(self):
        super().setUp()
        self.admin = get_user_model().objects.create(username='break_admin', is_superuser=True)
        self.client.force_login(self.admin)

    def test_missing_or_conflicting_update_action_leaves_remarks_unchanged(self):
        category = self.tournament.breakcategory_set.get(slug='open')
        team = category.breakingteam_set.get(break_rank=1)
        url = self.reverse_url('breakqual-teams', category=category.slug)
        for action in ({}, {'save_update_one': '', 'save_update_all': ''}):
            with self.subTest(action=action):
                response = self.client.post(url, {f'remark_{team.team_id}': BreakingTeam.Remark.WITHDRAWN, **action})
                self.assertRedirects(response, url, fetch_redirect_response=False)
                self.assertTrue(any('No remarks were saved' in str(message) for message in get_messages(response.wsgi_request)))
                team.refresh_from_db()
                self.assertIsNone(team.remark)
                self.assertEqual(team.break_rank, 1)
        self.assertFalse(ActionLogEntry.objects.filter(user=self.admin).exists())

    def test_withdrawal_recalculates_the_selected_break(self):
        category = self.tournament.breakcategory_set.get(slug='open')
        team = category.breakingteam_set.get(break_rank=1)
        url = self.reverse_url('breakqual-teams', category=category.slug)

        response = self.client.post(url, {'save_update_one': '', f'remark_{team.team_id}': BreakingTeam.Remark.WITHDRAWN})

        self.assertRedirects(response, url, fetch_redirect_response=False)
        team.refresh_from_db()
        self.assertEqual(team.remark, BreakingTeam.Remark.WITHDRAWN)
        self.assertIsNone(team.break_rank)
        self.assertEqual(category.breakingteam_set.filter(break_rank__isnull=False).count(), category.break_size)
        self.assertTrue(ActionLogEntry.objects.filter(user=self.admin, type=ActionLogEntry.ActionType.BREAK_UPDATE_ONE).exists())

    def test_failed_update_rolls_back_withdrawal(self):
        category = self.tournament.breakcategory_set.get(slug='open')
        category.break_size = self.tournament.team_set.count()
        category.save(update_fields=['break_size'])
        team = category.breakingteam_set.get(break_rank=1)
        url = self.reverse_url('breakqual-teams', category=category.slug)

        response = self.client.post(url, {'save_update_one': '', f'remark_{team.team_id}': BreakingTeam.Remark.WITHDRAWN})

        self.assertRedirects(response, url, fetch_redirect_response=False)
        self.assertTrue(any('too few teams eligible' in str(message) for message in get_messages(response.wsgi_request)))
        team.refresh_from_db()
        self.assertIsNone(team.remark)
        self.assertEqual(team.break_rank, 1)
        self.assertFalse(ActionLogEntry.objects.filter(user=self.admin).exists())

    def test_failed_regeneration_preserves_existing_breaks(self):
        category = self.tournament.breakcategory_set.get(slug='open')
        category.break_size = self.tournament.team_set.count() + 1
        category.save(update_fields=['break_size'])
        records = BreakingTeam.objects.filter(break_category__tournament=self.tournament).order_by('pk')
        original = list(records.values('pk', 'break_rank', 'remark'))

        response = self.client.post(self.reverse_url('breakqual-generate-all', category=category.slug))

        self.assertRedirects(response, self.reverse_url('breakqual-teams', category=category.slug), fetch_redirect_response=False)
        self.assertTrue(any('too few teams eligible' in str(message) for message in get_messages(response.wsgi_request)))
        self.assertEqual(list(records.values('pk', 'break_rank', 'remark')), original)

    def test_remark_column_uses_form_select_cells(self):
        category = self.tournament.breakcategory_set.get(slug='open')
        breaking_team = category.breakingteam_set.first()
        breaking_team.remark = BreakingTeam.Remark.CAPPED
        breaking_team.save()
        response = self.client.get(self.reverse_url('breakqual-teams', category=category.slug))
        self.assertResponseOK(response)

        table = json.loads(response.context['tables_data'])[0]
        remark_index = [header['key'] for header in table['head']].index('edit-remark')
        cells = [row[remark_index] for row in table['data']]

        self.assertTrue(cells)
        self.assertTrue(all(cell['component'] == 'ajax-select-cell' for cell in cells))
        self.assertTrue(all(cell['noSave'] for cell in cells))
        self.assertTrue(all(cell['name'].startswith('remark_') for cell in cells))
        self.assertTrue(all('text' not in cell for cell in cells))
        selected_cell = next(cell for cell in cells if cell['name'] == f'remark_{breaking_team.team_id}')
        self.assertEqual(selected_cell['value'], BreakingTeam.Remark.CAPPED)


class PublicBreakingAdjudicatorsViewTest(ConditionalTableViewTestsMixin, TestCase):
    view_name = 'breakqual-public-adjs'
    view_toggle_preference = 'public_features__public_breaking_adjs'

    def expected_row_counts(self):
        return [self.tournament.adjudicator_set.filter(breaking=True).count()]


class PublicEliminationBracketViewTest(CompletedTournamentTestMixin, TestCase):
    fixtures = ['before_oqf_ssf.json']

    def setUp(self):
        super().setUp()
        self.tournament.preferences['public_features__public_results'] = True
        self.tournament.preferences['public_features__public_breaking_teams'] = True

        self.round = self.tournament.round_set.get(abbreviation='OQF')
        self.debate = self.round.debate_set.order_by('room_rank').first()
        self.debate.result_status = Debate.STATUS_CONFIRMED
        self.debate.save()

        ballot = BallotSubmission.objects.create(debate=self.debate, confirmed=True)
        for index, debate_team in enumerate(self.debate.debateteam_set.order_by('side')):
            TeamScore.objects.create(
                ballot_submission=ballot,
                debate_team=debate_team,
                win=index == 0,
            )

    def get_bracket_data(self):
        response = self.get_response('breakqual-public-bracket', category='open')
        self.assertResponseOK(response)
        return json.loads(response.context['bracket_data'])

    def get_oqf_data(self):
        return next(round_data for round_data in self.get_bracket_data()['rounds'] if round_data['seq'] == self.round.seq)

    def test_unreleased_silent_round_is_hidden(self):
        self.assertIsNone(self.get_oqf_data()['pairings'])

    def test_all_results_released_shows_teams_and_results(self):
        self.tournament.preferences['tab_release__all_results_released'] = True

        round_data = self.get_oqf_data()
        pairing = next(pairing for pairing in round_data['pairings'] if pairing['room_rank'] == self.debate.room_rank)

        self.assertEqual(len(pairing['teams']), self.debate.debateteam_set.count())
        self.assertEqual([team['advancing'] for team in pairing['teams']], [True, False])
