import json
import re
from contextlib import closing

from flask import current_app

from database import DatabaseConnection

class Data():

    @staticmethod
    def get_data(request):
        if "filter" in request.args:
            if ((request.args["page"] == "data-under-150k") or (request.args["page"] == "all-data") or (request.args["page"] == "all-data-test")):
                selected_state = json.loads(request.args["filter"]).get("state", "")
                state = selected_state if re.fullmatch(r"[A-Z]{2}", selected_state or "") else "unstated"
            elif request.args["page"] == "data-150k-and-up":
                state = "unstated"
        else:
            state = "unstated"

        if ((request.args["page"] == "all-data") or (request.args["page"] == "all-data-test")):
            db_name = current_app.config["DB_NAME_ROOT_ALL_DATA"]
            table_name = current_app.config["DB_NAME_ROOT_ALL_DATA"] + \
                "_" + state.lower()
            print(f"Table name:\n{table_name}")
        elif request.args["page"] == "data-under-150k":
            db_name = current_app.config["DB_NAME_ROOT_UNDER_150K"]
            table_name = current_app.config["DB_NAME_ROOT_UNDER_150K"] + "_" + state.lower()
        elif request.args["page"] == "data-150k-and-up":
            db_name = current_app.config["DB_NAME_ROOT_150K_AND_UP"]
            table_name = current_app.config["DB_NAME_ROOT_150K_AND_UP"]

        with current_app.app_context():
            db = DatabaseConnection(db_name, table_name, all_data=request.args["page"] in ("all-data", "all-data-test"))

        with closing(db):
            if db.dataset_schema:
                totals = db.fetch_lookup_totals(request.args)
                results = db.run_sql_query(
                    request.args, ["search", "filter", "sort", "offset", "limit"], "data")
                rows = json.loads("{" + db.get_json_component(results, "data") + "}")
                return {
                    "total": totals["total"],
                    "totalNotFiltered": totals["totalNotFiltered"],
                    **rows,
                    "footer": {key: totals[key] for key in ("loanamountsum", "jobsreportedsum")},
                }

            filtered_count = db.fetch_filtered_count(request.args, ["search", "filter"])
            filtered_count_str = db.get_json_component(filtered_count, "total")

            total_count = db.fetch_total_count()
            total_count_str = db.get_json_component(total_count, "total")

            results_data = db.run_sql_query(
                request.args, ["search", "filter", "sort", "offset", "limit"], "data")
            results_str = db.get_json_component(results_data, "data")

            summary_data = db.fetch_summary_data(
                request.args, ["search", "filter"])
            summary_data_str = db.get_json_component(summary_data, "footer")

            table_data_json = db.build_table_json(
                filtered_count_str, total_count_str, results_str, summary_data_str)

            return json.loads(table_data_json)
