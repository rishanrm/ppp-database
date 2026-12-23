#!/usr/bin/env python

from hashlib import sha256
from threading import Lock
import json
import os
import re

import psycopg2
from psycopg2 import sql
from psycopg2.sql import NULL
from flask import current_app
from collections import OrderedDict
from loan_search import KEYWORD_INDEX, SEARCH_DOCUMENT, TEXT_FIELDS

# Only aggregates and bounded ID lists from immutable snapshots. Pagination and
# ordering do not affect them. Never retain query text or individual loans.
_keyword_totals = OrderedDict()
_totals_lock = Lock()

"""Functionality for connecting to and storing data in a database"""
class DatabaseConnection():

    def __init__(self, database_name='postgres', table_name='postgres', all_data=False):

        self.dataset_schema = dataset_schema() if all_data else None
        self.all_data = all_data
        self._keyword_index_ready = None
        self._numeric_page = None

        host = current_app.config["POSTGRES_HOST"]
        user = current_app.config["POSTGRES_USER"]
        password = current_app.config["POSTGRES_PASSWORD"]
        port = current_app.config["POSTGRES_PORT"]

        try:
            self.my_connection = psycopg2.connect(
                host=host,
                database=database_name,
                user=user,
                password=password,
                port=port
            )

            self.my_cursor = self.my_connection.cursor()
            self.database_name = database_name
            self.table_name = table_name
            print("\nNew database connection active.")
            print(f"Database name:\n{database_name}")
        except (Exception, psycopg2.Error) as error:
            print("Error while fetching data from PostgreSQL", error)
            quit("Exiting program.")

    def table_source(self):
        if self.all_data and self.dataset_schema:
            # Staging creates views only for known jurisdictions. Keep unknown
            # two-letter filters scoped without referencing a nonexistent view.
            scope = self.table_name.rsplit("_", 1)[-1]
            if re.fullmatch(r"[a-z]{2}", scope):
                return sql.SQL("(SELECT * FROM {} WHERE state = {}) AS dataset").format(
                    sql.Identifier(self.dataset_schema, "loans"), sql.Literal(scope.upper()))
            return sql.Identifier(self.dataset_schema, self.table_name)
        table = sql.Identifier(self.table_name)
        if self.all_data:
            return sql.SQL("(SELECT *, 'Unverified legacy'::text AS drawtype, "
                           "'Unverified'::text AS fundingyear FROM {}) AS dataset").format(table)
        return table

    def fetch_dataset_summary(self):
        query = sql.SQL("SELECT row_to_json(t) FROM {} t ORDER BY replace(loancount, ',', '')::bigint DESC").format(
            sql.Identifier(self.dataset_schema, 'summary_stats'))
        self.my_cursor.execute(query)
        return [row[0] for row in self.my_cursor.fetchall()]

    def fetch_dataset_manifest(self):
        self.my_cursor.execute(sql.SQL("SELECT release_manifest FROM {} WHERE id = 1").format(
            sql.Identifier(self.dataset_schema, 'dataset_metadata')))
        row = self.my_cursor.fetchone()
        if row is None:
            raise ValueError("Staged dataset release metadata is missing")
        return row[0]

    def fetch_dataset_options(self):
        query = sql.SQL("SELECT options FROM {} WHERE id = 1").format(
            sql.Identifier(self.dataset_schema, 'dataset_metadata'))
        self.my_cursor.execute(query)
        row = self.my_cursor.fetchone()
        if row is None:
            raise ValueError('Staged dataset metadata is missing')
        return row[0]

    def close(self):
        try:
            self.my_cursor.close()
        finally:
            self.my_connection.close()


    def fetch_lookup_totals(self, args):
        """Use staged aggregates when the filters need only state, draw, or year."""
        self._numeric_page = None
        filters = json.loads(args.get("filter") or "{}")
        has_search = args.get("search") not in (None, "", "undefined")
        cache_key = None
        if has_search and self.dataset_schema and self.use_keyword_index(args["search"]):
            identity = (self.database_name, self.dataset_schema, self.table_name,
                        args.get("page"), args["search"], args.get("filter"))
            cache_key = sha256(json.dumps(identity).encode()).digest()
            with _totals_lock:
                if cache_key in _keyword_totals:
                    _keyword_totals.move_to_end(cache_key)
                    return self._lookup_result(args, _keyword_totals[cache_key].copy())

        predicate = self.get_query_body(args, ["search", "filter"])
        self.my_cursor.execute("SELECT to_regclass(%s)", (f'"{self.dataset_schema}".lookup_stats',))
        if self.my_cursor.fetchone()[0] is not None:
            scope = self.table_name.rsplit("_", 1)[-1]
            source_scope = sql.SQL(" WHERE state = {}").format(sql.Literal(scope.upper()))
            if scope in ("merged", "unstated"):
                source_scope = sql.SQL("")
            stats = sql.Identifier(self.dataset_schema, "lookup_stats")
            if not has_search and filters.keys() <= {"state", "drawtype", "fundingyear"}:
                query = sql.SQL("""
                    SELECT row_to_json(t) FROM (
                        SELECT COALESCE(SUM(loan_count), 0)::bigint AS "totalNotFiltered",
                               COALESCE(SUM(loan_count) FILTER (WHERE TRUE {filter}), 0)::bigint AS total,
                               SUM(loan_amount_sum) FILTER (WHERE TRUE {filter}) AS loanamountsum,
                               SUM(jobs_reported_sum) FILTER (WHERE TRUE {filter}) AS jobsreportedsum
                        FROM {stats}{scope}
                    ) t
                """).format(filter=predicate["query"], stats=stats, scope=source_scope)
                self.my_cursor.execute(query, predicate["data"])
                return self.my_cursor.fetchone()[0]
            self.my_cursor.execute(sql.SQL("SELECT COALESCE(SUM(loan_count), 0)::bigint FROM {}{}").format(
                stats, source_scope))
            unfiltered = self.my_cursor.fetchone()[0]
        else:
            unfiltered = self.fetch_total_count()[0][0]["totalNotFiltered"]

        query = sql.SQL("""
            SELECT row_to_json(t) FROM (
                SELECT COUNT(*) AS total, SUM(loanamount) AS loanamountsum, SUM(jobsreported) AS jobsreportedsum
                FROM {loans}
                WHERE TRUE {filter}
            ) t
        """).format(loans=self.table_source(), filter=predicate["query"])
        if cache_key and args["search"].isascii() and args["search"].isdigit():
            # Numeric terms can match both text and amounts. Keep a narrow
            # working set so the first pages need no second full predicate scan.
            query = sql.SQL("""
                WITH matches AS (
                    SELECT recordid, loanamount, jobsreported FROM {loans} WHERE TRUE {filter}
                )
                SELECT row_to_json(t) FROM (
                    SELECT COUNT(*) AS total, SUM(loanamount) AS loanamountsum,
                           SUM(jobsreported) AS jobsreportedsum,
                           ARRAY(SELECT recordid FROM matches
                                 ORDER BY loanamount DESC NULLS LAST LIMIT 100) AS page_ids
                    FROM matches
                ) t
            """).format(loans=self.table_source(), filter=predicate["query"])
        self.my_cursor.execute(query, predicate["data"])
        totals = dict(self.my_cursor.fetchone()[0], totalNotFiltered=unfiltered)
        if cache_key is not None:
            with _totals_lock:
                _keyword_totals[cache_key] = totals.copy()
                if len(_keyword_totals) > 256:
                    _keyword_totals.popitem(last=False)
        return self._lookup_result(args, totals)

    def _lookup_result(self, args, totals):
        ids = totals.pop("page_ids", None)
        if ids is not None and args.get("sort") == "loanamount" and args.get("order") == "desc":
            try:
                offset, limit = int(args.get("offset")), int(args.get("limit"))
            except (TypeError, ValueError):
                return totals
            if offset >= 0 and limit > 0 and offset + limit <= 100:
                self._numeric_page = (args, ids[offset:offset + limit])
        return totals

    def fetch_total_count(self):
        print(f"TABLE NAME IN TOTAL FETCH:\n{self.table_name}")
        stmt = sql.SQL("""            
            SELECT row_to_json(t)
            FROM (
                SELECT COUNT(*) as "totalNotFiltered"
                FROM {table_name}
            ) t;
        """).format(
            table_name = self.table_source()
        )

        self.my_cursor.execute(stmt)
        results = self.my_cursor.fetchall()
        print("TOTAL FETCH COUNT:")
        print(results)
        return results

    def fetch_filtered_count(self, args, query_features):

        query_start = sql.SQL("""            
            SELECT row_to_json(t)
            FROM (
                SELECT COUNT(*) as "total"
                FROM {table_name}
                WHERE ''=''
        """).format(
            table_name=self.table_source()
        )
        query_body = self.get_query_body(args, query_features)
        query_end = self.get_query_end()

        sql_query_data = {
            "query": query_start + query_body["query"] + query_end,
            "data": query_body["data"]
        }
        self.my_cursor.execute(sql_query_data["query"], sql_query_data["data"])
        results = self.my_cursor.fetchall()
        return results

    def fetch_summary_data(self, args, query_features):

        query_start = sql.SQL("""            
            SELECT row_to_json(t)
            FROM (
                SELECT SUM (loanamount) as "loanamountsum", SUM(jobsreported) as "jobsreportedsum"
                FROM {table_name}
                WHERE ''=''
        """).format(
            table_name=self.table_source()
        )
        query_body = self.get_query_body(args, query_features)
        query_end = self.get_query_end()

        sql_query_data = {
            "query": query_start + query_body["query"] + query_end,
            "data": query_body["data"]
        }
        self.my_cursor.execute(sql_query_data["query"], sql_query_data["data"])
        results = self.my_cursor.fetchall()
        return results

    def run_sql_query(self, args, query_features, return_type):
        if return_type == "data" and self._numeric_page and self._numeric_page[0] is args:
            query = sql.SQL("""
                SELECT array_agg(row_to_json(t) ORDER BY ids.n)
                FROM unnest(%s::text[]) WITH ORDINALITY AS ids(id, n)
                JOIN {} t ON t.recordid = ids.id
            """).format(sql.Identifier(self.dataset_schema, "loans"))
            return self.fetch_from_db({"query": query, "data": (self._numeric_page[1],)}, return_type)
        sql_query_data = self.build_query(args, query_features)
        print("\n\n\nQUERY DATA:")
        print(sql_query_data)
        return self.fetch_from_db(sql_query_data, return_type)

    def build_query(self, args, query_features):
        query_start = self.get_query_start()
        query_body = self.get_query_body(args, query_features)
        query_end = self.get_query_end()
        
        return {
            "query": query_start + query_body["query"] + query_end,
            "data": query_body["data"]
        }

    def get_query_start(self):
        return sql.SQL("""
        SELECT array_agg(row_to_json(t))
        FROM (
            SELECT *
            FROM {table_name}
            WHERE ''=''
        """).format(
            table_name = self.table_source()
        )

    def get_query_body(self, args, query_features):
        query_body = sql.SQL("")
        data = ()
        
        args_order = ["page", "search", "filter", "sort", "order", "offset", "limit"]
        args_dict = OrderedDict((arg, args.get(arg)) for arg in args_order)

        print("ARGS DICT:")
        print(args_dict)

        if(args_dict["filter"] == None):
            args_dict["filter"] = {} if self.dataset_schema else {"state": None}
        else:
            args_dict["filter"] = json.loads(args_dict["filter"])
            if "state" not in args_dict["filter"] and not self.dataset_schema:
                args_dict["filter"]["state"] = None

        if(args_dict["sort"] == ""):
            args_dict["sort"] = "loanamount"
            args_dict["order"] = "desc"

        for arg in args_dict:

            if args_dict[arg] != "" and args_dict[arg] != "undefined" and args_dict[arg] != None and arg in query_features:
                if arg == "search":
                    query_body += self.sql_field_search(
                        args_dict["page"], args_dict["search"], self.use_keyword_index(args_dict["search"]))
                if arg == "filter":
                    filters = args_dict["filter"]
                    if self.dataset_schema:
                        # The staged import has only these two draw labels. Expand
                        # unambiguous partial matches to use the partial index.
                        draw = filters.get("drawtype")
                        if isinstance(draw, str) and draw.isascii() and draw.isalpha():
                            matches = [label for label in ("First draw", "Second draw")
                                       if draw.lower() in label.lower()]
                            if len(matches) == 1:
                                filters = dict(filters, drawtype=matches[0])
                    query_body += self.sql_field_filter(filters)
                if arg == "sort":
                    query_body += self.sql_field_sort(args_dict["sort"], args_dict["order"])
                if arg == "offset":
                    offset_results = self.sql_field_offset(args_dict["offset"])
                    query_body += offset_results["sql"]
                    data += offset_results["data"]
                if arg == "limit":
                    limit_results = self.sql_field_limit(args_dict["limit"])
                    query_body += limit_results["sql"]
                    data += limit_results["data"]
        return {
            "query": query_body,
            "data": data
        }

    def use_keyword_index(self, term):
        if not self.dataset_schema or not re.search(r"[A-Za-z]{4}|[0-9]{4}", term):
            return False
        if self._keyword_index_ready is None:
            self.my_cursor.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass(%s) AND indisvalid)",
                (f'"{self.dataset_schema}".{KEYWORD_INDEX}',),
            )
            self._keyword_index_ready = self.my_cursor.fetchone()[0]
        return self._keyword_index_ready

    @staticmethod
    def sql_field_search(page, search_term, indexed=False):
        search_sql = sql.SQL('AND (')
        search_term_count = 0
        if page == "all-data" or page == "all-data-test":
            column_headers = list(current_app.config["HEADERS_ALL_DATA"])
            column_headers += [field for field in ("drawtype", "fundingyear") if field not in column_headers]
            print(f"HEADERS:\n{column_headers}")
        elif page == "data-150k-and-up":
            column_headers = current_app.config["HEADERS_150K_AND_UP"]
        elif page == "data-under-150k":
            column_headers = current_app.config["HEADERS_UNDER_150K"]
        numeric_headers = current_app.config["NUMERIC_HEADERS"]
        string_headers = [column for column in column_headers if column not in numeric_headers]

        indexed = indexed and set(string_headers) == set(TEXT_FIELDS)
        # Space-separated fields cannot produce a cross-field match for a
        # letters-only term. Keep the exact checks for patterns and numbers.
        if indexed and re.fullmatch(r"[a-zA-Z]+", search_term):
            return sql.SQL("AND ({}) LIKE LOWER({}) ").format(
                sql.SQL(SEARCH_DOCUMENT), sql.Literal('%%' + search_term + '%%'))
        if indexed:
            search_sql += sql.SQL("(({}) LIKE LOWER({}) AND (").format(
                sql.SQL(SEARCH_DOCUMENT), sql.Literal('%%' + search_term + '%%'))

        for header in string_headers:
            if search_term_count == 0:
                prefix=""
            else:
                prefix = "OR"
            search_sql += sql.SQL("{prefix} LOWER({search_column}) LIKE LOWER({search_term}) ").format(
                prefix = sql.SQL(prefix),
                search_column = sql.Identifier(header),
                search_term=sql.Literal('%%' + search_term + '%%')
            )
            search_term_count += 1

        # Space-separated fields cannot produce a cross-field match for a
        # letters-only term. Keep the exact checks for patterns and numbers.
        if indexed and re.fullmatch(r"[a-zA-Z]+", search_term):
            return sql.SQL("AND ({}) LIKE LOWER({}) ").format(
                sql.SQL(SEARCH_DOCUMENT), sql.Literal('%%' + search_term + '%%'))
        if indexed:
            search_sql += sql.SQL(")) ")

        for header in numeric_headers:
            if header in column_headers:
                #Loan Amount search
                search_term = search_term.strip("$").replace(',', '').split(".", 1)[0]
                if search_term.isdigit():
                    search_sql += sql.SQL("OR {search_column} = {search_term} ").format(
                        search_column = sql.Identifier(header),
                        search_term = sql.Literal(search_term)
                    )

        search_sql += sql.SQL(') ')
        print (search_sql)
        return search_sql

    @staticmethod
    def sql_field_filter(filter_data):
        print("FILTER DATA:")
        print(filter_data)
        filter_sql = sql.SQL("")
        numeric_headers = current_app.config["NUMERIC_HEADERS"]
        for filter in filter_data:
            if filter not in numeric_headers:
                if (filter == "address" or filter == "city") and (filter_data[filter].replace('/', '').lower() == "na" or filter_data[filter].replace('/', '').lower() == "unanswered"):
                    equality_type = "LIKE"
                    modifier_opening = "LOWER("
                    filter_term = sql.Literal("N/A")
                    modifier_closing = ")"
                elif filter == "state" and filter_data[filter] is None:
                    filter_sql += sql.SQL("AND state IS NULL ")
                    continue
                elif filter == "state":
                    equality_type = "="
                    modifier_opening = "LOWER("
                    filter_term = sql.Literal(filter_data[filter])
                    modifier_closing = ")"
                elif filter == "gender":
                    equality_type = "="
                    modifier_opening = ""
                    filter_term = sql.Literal(filter_data[filter].lower())
                    modifier_closing = ""
                elif filter == "veteran":
                    equality_type = "="
                    modifier_opening = ""
                    filter_term = sql.Literal(filter_data[filter].lower())
                    modifier_closing = ""
                elif (filter == "zip" or filter == "naicscode") and (filter_data[filter].replace('/', '').lower() == "na" or filter_data[filter].replace('/', '').lower() == "unanswered"):
                    equality_type = "IS"
                    modifier_opening = ""
                    filter_term = sql.Literal(None)
                    modifier_closing = ""
                else:
                    equality_type = "LIKE"
                    modifier_opening = "LOWER("
                    filter_term = sql.Literal('%%' + filter_data[filter] + '%%')
                    modifier_closing = ")"

                filter_sql += sql.SQL("AND LOWER({filter_column}) {equality_type} {modifier_opening}{filter_term}{modifier_closing} ").format(
                    filter_column = sql.Identifier(filter),
                    modifier_opening = sql.SQL(modifier_opening),
                    equality_type = sql.SQL(equality_type),
                    filter_term = filter_term,
                    modifier_closing = sql.SQL(modifier_closing)
                )
                print(filter_sql)

            elif filter in numeric_headers:
                equality_type = "="
                modifier_opening = ""
                filter_term = filter_data[filter].strip("$").replace(',', '')
                modifier_closing = ""
                if not filter_term.replace('.', '').isdigit():
                    if filter_term.replace('/', '').lower() == "na":
                        equality_type = "IS"
                        filter_term = None
                    else:
                        filter_term = "999999999" # Will search for this hardcoded num which should not return results
                
                filter_sql += sql.SQL("AND {filter_column} {equality_type} {filter_term} ").format(
                    filter_column = sql.Identifier(filter),
                    equality_type = sql.SQL(equality_type),
                    filter_term = sql.Literal(filter_term)
                )
        return filter_sql
        
    @staticmethod
    def sql_field_sort(sort_column, sort_order):
        sort_order = (sort_order or 'asc').lower()
        if sort_order not in ('asc', 'desc'):
            raise ValueError('Sort order must be asc or desc')
        null_position = ""
        if sort_order.lower() == "desc":
            null_position = "LAST"
        elif sort_order.lower() == "asc":
            null_position = "FIRST"
        return sql.SQL("ORDER BY {sort_column} {sort_order} NULLS {null_position} ").format(
            sort_column = sql.Identifier(sort_column),
            sort_order = sql.SQL(sort_order),
            null_position = sql.SQL(null_position)
            )
        
    @staticmethod
    def sql_field_offset(offset):
        return {
            "sql": sql.SQL("OFFSET %s "),
            "data": (offset,)
        }
        
    @staticmethod
    def sql_field_limit(limit):
        return {
            "sql": sql.SQL("LIMIT %s "),
            "data": (limit,)
        }

    @staticmethod
    def get_query_end():
        return sql.SQL(") t;")

    def fetch_from_db(self, sql_query_data, return_type):
        self.my_cursor.execute(sql_query_data["query"], sql_query_data["data"])
        results = self.my_cursor.fetchall()

        if return_type == "data":
            return results
        elif return_type == "count":
            if results[0][0]:
                return len(results[0][0])
            else:
                return 0

    @staticmethod
    def get_json_component(results, data_type):

        if data_type == "total" or data_type == "footer":
            chars_to_strip = 3
        elif data_type == "data":
            if (results[0][0]) != None:
                for result in results[0][0]:
                    for key, value in result.items():
                        if key in current_app.config["NAMES_TO_CAPITALIZE"]:
                            if value != None:
                                result[key] = value.title()
                            else:
                                result[key] = None
            chars_to_strip = 2
        results_str = json.dumps(results)[chars_to_strip:-chars_to_strip]
        if results_str == "null":
            results_str = "[]"

        if data_type == "data":
            results_str = "\"rows\": " + results_str

        if data_type == "footer":
            results_str = "\"footer\": {" + results_str + " }"

        return results_str

    @staticmethod
    def build_table_json(results_len_str, total_count_str, results_str, summary_data_str):
        table_json_str = "{ " + results_len_str + ", " + total_count_str + ", " + results_str + ", " + summary_data_str + " }"
        return table_json_str

    def get_column_options(self, column):
        query= sql.SQL("""
            SELECT DISTINCT {column}
            FROM            {table_name}
            """).format(
                column = sql.Identifier(column),
                table_name = self.table_source()
            )
        self.my_cursor.execute(query)
        results = self.my_cursor.fetchall()
        return results

    @staticmethod
    def get_column_options_dict(column_options, column=""):
        options_dict = {}
        for option in column_options:
            options_dict[option[0]] = option[0]
        return ({column: options_dict}) #Returns result labeled by the column name

    def get_all_column_options(self, column_headers):
        query = sql.SQL("""SELECT """)
        i = 0
        for header in column_headers:
            if i == 0:
                prefix = ""
            else:
                prefix = ","
            query += sql.SQL("""
                {prefix} array_agg(DISTINCT {column}) AS {column}""").format(
                    prefix = sql.SQL(prefix),
                    column = sql.Identifier(header))
            i += 1
        query += sql.SQL("""
            FROM {table};""").format(table=self.table_source())
        self.my_cursor.execute(query)
        results = self.my_cursor.fetchall()
        return results[0]

    @staticmethod
    def format_column_options_json(column_headers, column_options):
    # Returns a single dictionary with all unique values for all columns
        all_options_dict = {}
        i = 0
        for column in column_options:            
            options_dict = {}
            for option in column:
                options_dict[option] = option
            all_options_dict[column_headers[i]] = options_dict
            i += 1
        return all_options_dict
        
def dataset_schema():
    """Return an explicitly selected schema, rejecting invalid identifiers."""
    schema = os.environ.get("PPP_DATASET_SCHEMA")
    if schema is not None and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", schema):
        raise ValueError("PPP_DATASET_SCHEMA must be a SQL identifier")
    return schema


"""Functionality for initial data population in a database"""
class DatabaseNames():

    @staticmethod
    def postgres_name(name):
        return name\
            .split(".")[0]\
            .replace(" ", "_")\
            .replace("-", "")\
            .lower()
