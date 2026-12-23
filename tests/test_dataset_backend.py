"""Synthetic coverage for legacy and explicitly staged dataset selection."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from database import DatabaseConnection, dataset_schema
from routes import main


class DatasetBackendTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__, static_folder=str(Path(__file__).resolve().parents[1] / 'app' / 'static'), static_url_path='')
        self.app.config.update(POSTGRES_HOST='host', POSTGRES_USER='user', POSTGRES_PASSWORD='password',
                               POSTGRES_PORT='5432', DB_NAME_ROOT_ALL_DATA='ppp_data_all',
                               HEADERS_ALL_DATA=['borrowername', 'loanamount'],
                               HEADERS_UNDER_150K=['borrowername'], NUMERIC_HEADERS=['loanamount'])
        self.app.register_blueprint(main)
        self.context = self.app.app_context()
        self.context.push()
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.connect = patch('database.psycopg2.connect')
        self.connection = self.connect.start().return_value
        self.cursor = self.connection.cursor.return_value

    def tearDown(self):
        self.connect.stop()
        self.environment.stop()
        self.context.pop()

    def test_legacy_source_wraps_all_queries_only(self):
        db = DatabaseConnection('db', 'ppp_data_all_ak', all_data=True)
        args = {'page': 'all-data', 'filter': json.dumps({'state': 'AK', 'drawtype': 'Unverified legacy'}),
                'sort': 'fundingyear', 'order': 'asc'}
        db.fetch_total_count()
        db.fetch_filtered_count(args, ['filter'])
        db.fetch_summary_data(args, ['filter'])
        db.run_sql_query(args, ['filter', 'sort'], 'data')
        db.get_column_options('drawtype')
        db.get_all_column_options(['fundingyear'])
        for call in self.cursor.execute.call_args_list:
            statement = repr(call.args[0])
            self.assertIn('Unverified legacy', statement)
            self.assertIn('fundingyear', statement)
            self.assertIn('ppp_data_all_ak', statement)
        self.assertIn('drawtype', repr(self.cursor.execute.call_args_list[1].args[0]))
        self.assertIn('ORDER BY', repr(self.cursor.execute.call_args_list[3].args[0]))
        older = DatabaseConnection('db', 'under_ak')
        self.assertNotIn('Unverified legacy', repr(older.table_source()))

    def test_staged_source_and_search_metadata(self):
        os.environ['PPP_DATASET_SCHEMA'] = 'staged_2021'
        db = DatabaseConnection('db', 'ppp_data_all_ak', all_data=True)
        source = repr(db.table_source())
        self.assertIn('staged_2021', source)
        self.assertIn("Identifier('staged_2021', 'loans')", source)
        self.assertIn("Literal('AK')", source)
        self.assertNotIn('Unverified legacy', source)
        search = repr(db.sql_field_search('all-data', '2021'))
        self.assertIn('drawtype', search)
        self.assertIn('fundingyear', search)
        self.assertNotIn('drawtype', repr(db.sql_field_search('data-under-150k', '2021')))
        self.assertEqual(self.app.config['HEADERS_ALL_DATA'], ['borrowername', 'loanamount'])

    def test_rejects_invalid_schema_before_connect(self):
        for value in ('', 'public; DROP TABLE loans', 'a.b', 'x' * 64):
            os.environ['PPP_DATASET_SCHEMA'] = value
            with self.assertRaises(ValueError):
                DatabaseConnection('db', 'ppp_data_all_ak', all_data=True)
        self.assertFalse(self.connection.cursor.called)

    def test_unknown_staged_state_uses_scoped_loans_without_a_view(self):
        os.environ['PPP_DATASET_SCHEMA'] = 'staged_2021'
        db = DatabaseConnection('db', 'ppp_data_all_zz', all_data=True)
        source = repr(db.table_source())
        self.assertIn("Identifier('staged_2021', 'loans')", source)
        self.assertIn("WHERE state =", source)
        self.assertIn("Literal('ZZ')", source)
        self.assertNotIn('ppp_data_all_zz', source)

    def test_staged_global_draw_filter_does_not_require_missing_state(self):
        os.environ['PPP_DATASET_SCHEMA'] = 'staged_2021'
        db = DatabaseConnection('db', 'ppp_data_all_unstated', all_data=True)
        query = repr(db.get_query_body({'filter': json.dumps({'drawtype': 'Second draw'})}, ['filter'])['query'])
        self.assertIn('drawtype', query)
        self.assertNotIn("Identifier('state')", query)

    def test_draw_lookup_keeps_view_scope_and_uses_staged_totals(self):
        os.environ['PPP_DATASET_SCHEMA'] = 'staged_2021'
        db = DatabaseConnection('db', 'ppp_data_all_ny', all_data=True)
        totals = {'total': 6, 'totalNotFiltered': 10, 'loanamountsum': 120, 'jobsreportedsum': None}
        self.cursor.fetchone.side_effect = [('staged_2021.lookup_stats',), (totals,)]
        args = {'page': 'all-data', 'filter': json.dumps({'state': 'NY', 'drawtype': 'Second draw',
                                                        'fundingyear': '2021'})}
        self.assertEqual(db.fetch_lookup_totals(args), totals)
        statement = repr(self.cursor.execute.call_args.args[0])
        self.assertIn("Identifier('staged_2021', 'lookup_stats')", statement)
        self.assertIn("Literal('NY')", statement)
        self.assertIn("Identifier('drawtype')", statement)
        self.assertNotIn('ppp_data_all_ny', statement)

    def test_keyword_lookup_aggregates_matching_loans_once(self):
        os.environ['PPP_DATASET_SCHEMA'] = 'staged_2021'
        db = DatabaseConnection('db', 'ppp_data_all_unstated', all_data=True)
        self.cursor.fetchone.side_effect = [(False,), ('staged_2021.lookup_stats',), (10,),
                                           ({'total': 0, 'loanamountsum': None, 'jobsreportedsum': None},)]
        totals = db.fetch_lookup_totals({'page': 'all-data', 'search': 'no matches'})
        self.assertEqual(totals, {'total': 0, 'totalNotFiltered': 10,
                                  'loanamountsum': None, 'jobsreportedsum': None})
        scans = [repr(call.args[0]) for call in self.cursor.execute.call_args_list
                 if 'ppp_data_all_unstated' in repr(call.args[0])]
        self.assertEqual(len(scans), 1)
        self.assertIn('COUNT(*)', scans[0])
        self.assertIn('SUM(loanamount)', scans[0])

    def test_indexed_search_keeps_exact_fields_and_numeric_matches(self):
        from loan_search import TEXT_FIELDS

        self.app.config['HEADERS_ALL_DATA'] = [*TEXT_FIELDS, 'loanamount']
        os.environ['PPP_DATASET_SCHEMA'] = 'staged_2021'
        db = DatabaseConnection('db', 'ppp_data_all_unstated', all_data=True)
        self.cursor.fetchone.return_value = (True,)
        self.assertFalse(db.use_keyword_index('CA'))
        self.assertTrue(db.use_keyword_index('10000.hospital'))
        self.assertTrue(db.use_keyword_index('medical'))
        self.assertTrue(db.use_keyword_index('10000'))
        number = repr(db.sql_field_search('all-data', '10000', indexed=True))
        self.assertIn('COALESCE(LOWER("businessname")', number)
        self.assertIn("Identifier('loanamount')", number)
        self.cursor.execute.assert_called_once()
        statement = repr(db.sql_field_search('all-data', '10000.hospital', indexed=True))
        self.assertIn('COALESCE(LOWER("businessname")', statement)
        self.assertIn("Identifier('businessname')", statement)
        self.assertIn("Identifier('loanamount')", statement)
        self.assertIn("Literal('10000')", statement)

    def test_indexed_single_word_and_cross_field_patterns(self):
        from loan_search import TEXT_FIELDS
        self.app.config['HEADERS_ALL_DATA'] = list(TEXT_FIELDS)
        for term in ('medical', 'medical center', 'medical%', 'medical_center'):
            statement = repr(DatabaseConnection.sql_field_search('all-data', term, indexed=True))
            self.assertIn('COALESCE(LOWER("businessname")', statement)
            self.assertEqual("Identifier('businessname')" in statement, term != 'medical')

    def test_keyword_totals_reused_across_pages_only_for_same_scope(self):
        from database import _keyword_totals
        self.addCleanup(_keyword_totals.clear)
        os.environ['PPP_DATASET_SCHEMA'] = 'snapshot_test'
        db = DatabaseConnection('db', 'ppp_data_all_unstated', all_data=True)
        self.cursor.fetchone.side_effect = [(True,), ('stats',), (42,), ({'total': 8},),
                                            ('stats',), (42,), ({'total': 3},)]
        args = {'page': 'all-data', 'search': 'medical'}
        self.assertEqual(db.fetch_lookup_totals(args)['total'], 8)
        self.assertEqual(db.fetch_lookup_totals(dict(args, offset='10'))['total'], 8)
        restricted = dict(args, filter=json.dumps({'state': 'NY'}))
        self.assertEqual(db.fetch_lookup_totals(restricted)['total'], 3)

    def test_draw_filters_and_missing_state(self):
        os.environ['PPP_DATASET_SCHEMA'] = 'staged_2021'
        db = DatabaseConnection('db', 'ppp_data_all_unstated', all_data=True)
        for term, expected in [('second', 'Second draw'), ('Fir', 'First draw'),
                               ('draw', 'draw'), ('s%', 's%')]:
            args = {'filter': json.dumps({'drawtype': term, 'state': None})}
            query = repr(db.get_query_body(args, ['filter'])['query'])
            self.assertIn('%%' + expected + '%%', query)
            self.assertIn('state IS NULL', query)

    def test_numeric_page_ids_are_internal_ordered_and_bounded(self):
        from database import _keyword_totals
        self.addCleanup(_keyword_totals.clear)
        os.environ['PPP_DATASET_SCHEMA'] = 'snapshot_test'
        db = DatabaseConnection('db', 'ppp_data_all_ca', all_data=True)
        args = dict(page='all-data', search='10000', sort='loanamount', order='desc',
                    limit='2', offset='1')
        self.cursor.fetchone.side_effect = [(True,), ('stats',), (42,),
                                           ({'total': 3, 'page_ids': ['z', 'b', 'a']},)]
        self.assertEqual(db.fetch_lookup_totals(args), {'total': 3, 'totalNotFiltered': 42})
        db.run_sql_query(args, ['search', 'sort', 'offset', 'limit'], 'data')
        self.assertEqual(self.cursor.execute.call_args.args[1], (['b', 'a'],))
        for change in (dict(offset='99'), dict(order='asc'), dict(sort='city')):
            db.fetch_lookup_totals(dict(args, **change))
            self.assertIsNone(db._numeric_page)

    def test_rejects_sql_in_sort_order(self):
        with self.assertRaises(ValueError):
            DatabaseConnection.sql_field_sort('loanamount', 'desc; DROP TABLE loans')

    def test_legacy_summary_uses_existing_static_file(self):
        response = self.app.test_client().get('/data/summary_data.json')
        self.assertEqual(response.status_code, 200)
        with open(Path(self.app.static_folder) / 'data' / 'summary_data.json') as file:
            self.assertEqual(response.get_json(), json.load(file))
        self.assertFalse(self.connection.cursor.called)

    def test_staged_summary_and_failure_do_not_fall_back(self):
        os.environ['PPP_DATASET_SCHEMA'] = 'staged_2021'
        self.cursor.fetchall.return_value = [({'state': 'AK', 'loancount': '1'},)]
        response = self.app.test_client().get('/data/summary_data.json')
        self.assertEqual(response.get_json(), [{'state': 'AK', 'loancount': '1'}])
        self.assertIn('staged_2021', repr(self.cursor.execute.call_args.args[0]))
        self.assertIn('summary_stats', repr(self.cursor.execute.call_args.args[0]))
        self.cursor.close.assert_called()
        self.connection.close.assert_called()
        self.cursor.execute.side_effect = RuntimeError('missing staged table')
        self.app.config['TESTING'] = True
        with self.assertRaisesRegex(RuntimeError, 'missing staged table'):
            self.app.test_client().get('/data/summary_data.json')

    def test_staged_options_keep_known_labels_and_new_values(self):
        os.environ['PPP_DATASET_SCHEMA'] = 'staged_2021'
        self.cursor.fetchone.return_value = ({'state': ['AK'], 'naicscode': ['111110', '999999']},)
        with patch.object(DatabaseConnection, 'get_all_column_options', side_effect=AssertionError('scanned loans')):
            response = self.app.test_client().get('/data/column_options.json')
        options = response.get_json()
        self.assertEqual(options['naicscode']['111110'], '111110: Soybean Farming')
        self.assertEqual(options['naicscode']['999999'], '999999')
        self.assertEqual(options['state'], {'AK': 'AK'})
        self.assertIn('dataset_metadata', repr(self.cursor.execute.call_args.args[0]))
        self.cursor.close.assert_called()
        self.connection.close.assert_called()

    def test_missing_staged_options_fails_and_closes_connection(self):
        os.environ['PPP_DATASET_SCHEMA'] = 'staged_2021'
        self.cursor.fetchone.return_value = None
        self.app.config['TESTING'] = True
        with self.assertRaisesRegex(ValueError, 'metadata is missing'):
            self.app.test_client().get('/data/column_options.json')
        self.cursor.close.assert_called_once()
        self.connection.close.assert_called_once()

    def test_reconciliation_public_redirect_is_allowlisted_and_staged_only(self):
        base = 'https://storage.googleapis.com/example-bucket/release-1/'
        os.environ['PPP_RECONCILIATION_PUBLIC_BASE'] = base
        self.app.config['TESTING'] = True
        client = self.app.test_client()
        with patch('routes.render_template', return_value='not found'):
            self.assertEqual(client.get('/data-notes/reconciliation/audit.jsonl.gz').status_code, 404)
            os.environ['PPP_DATASET_SCHEMA'] = 'staged_2021'
            self.assertEqual(client.get('/data-notes/reconciliation/backup.sql').status_code, 404)
            response = client.get('/data-notes/reconciliation/audit.jsonl.gz')
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.headers['Location'], base + 'audit.jsonl.gz')
            for invalid in ('https://storage.googleapis.com/example-bucket/',
                            'https://storage.googleapis.com@example.org/bucket/release/',
                            base + '?x=1', 'http://storage.googleapis.com/bucket/release/'):
                os.environ['PPP_RECONCILIATION_PUBLIC_BASE'] = invalid
                with self.assertRaisesRegex(ValueError, 'Invalid reconciliation public base'):
                    client.get('/data-notes/reconciliation/audit.jsonl.gz')


if __name__ == '__main__':
    unittest.main()
