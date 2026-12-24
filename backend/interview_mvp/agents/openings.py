"""Agent work about an opening rather than one candidate: `opening_agent_runs`, leased the way criteria drafts are.

A run ends in proposals. It retries when the model call fails, and gives up after MAX_ATTEMPTS: the step then stays with
the hiring manager, as it is without the agent.
"""

import json
import logging
import os
import time

from ..database import audit, encode, identifier, timestamp
from ..model_client import bedrock_converse
from ..model_telemetry import model_context
from ..operations import agents_paused
from .assessment_design import run_assessment_design
from .job_setup import run_job_setup
from .mode import agent_model_id, agent_switches
from .orchestrator import write_proposals
from .runtime import LeaseLost

logger = logging.getLogger(__name__)
LEASE_SECONDS = 180             # renewed before every model call, which may take up to 65 seconds
MAX_ATTEMPTS = 3
RUNNERS = {"job_setup": run_job_setup, "assessment_design": run_assessment_design}


def queue_opening_run(connection, opening_id, agent, operation_id, payload):
    now = timestamp()
    return connection.execute(
        """INSERT INTO opening_agent_runs (id, operation_id, opening_id, agent, payload, ready_at, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(operation_id) DO NOTHING RETURNING id""",
        (identifier(), operation_id, opening_id, agent, encode(payload), time.time(), now, now)).fetchone() is not None


class OpeningAgentWorker:
    def __init__(self, database, *, converse=None, clock=time.time, environ=os.environ):
        self.database = database
        self.converse = converse
        self.clock = clock
        self.environ = environ

    def _claim(self):
        now = self.clock()
        with self.database.connect(write=True) as connection:
            if agents_paused(connection):
                return None
            # The alias matters: `claim_lock` names the table it locks "tasks".
            for row in connection.execute(f"""SELECT tasks.* FROM opening_agent_runs tasks WHERE status = 'running' AND lease_until <= ?
                                              {connection.claim_lock}""", (now,)).fetchall():
                self._retry(connection, row, "The run was interrupted.")
            row = connection.execute(
                f"""SELECT tasks.* FROM opening_agent_runs tasks JOIN openings o ON o.id = tasks.opening_id
                    WHERE tasks.status = 'queued' AND tasks.ready_at <= ? AND o.state IN ('draft', 'active')
                    ORDER BY tasks.ready_at, tasks.id LIMIT 1{connection.claim_lock}""", (now,)).fetchone()
            if row is None:
                return None
            token = identifier()
            connection.execute("""UPDATE opening_agent_runs SET status = 'running', attempts = attempts + 1, lease_token = ?, lease_until = ?,
                                  updated_at = ? WHERE id = ?""", (token, now + LEASE_SECONDS, timestamp(), row["id"]))
            return dict(row) | {"lease_token": token, "attempts": row["attempts"] + 1, "payload": json.loads(row["payload"])}

    def _retry(self, connection, row, error):
        failed = row["attempts"] >= MAX_ATTEMPTS
        connection.execute(
            """UPDATE opening_agent_runs SET status = ?, ready_at = ?, lease_token = NULL, lease_until = NULL, last_error = ?, updated_at = ?
               WHERE id = ?""", ("failed" if failed else "queued", self.clock() + 30 * 2 ** row["attempts"], error, timestamp(), row["id"]))
        if failed:
            self._nothing(connection, row)

    @staticmethod
    def _nothing(connection, row):
        audit(connection, row["opening_id"], f"system:agent:{row['agent']}", "agent.nothing_prepared",
              "The agent could not finish, so this step is left to a person", None, {"run_id": row["id"], "agent": row["agent"]})

    def _leased(self, run, converse):
        def call(**request):
            with self.database.connect(write=True) as connection:
                if connection.execute("UPDATE opening_agent_runs SET lease_until = ? WHERE id = ? AND lease_token = ? RETURNING id",
                                      (self.clock() + LEASE_SECONDS, run["id"], run["lease_token"])).fetchone() is None:
                    raise LeaseLost("Another worker took this run over")
            return converse(**request)
        return call

    def run_once(self):
        run = self._claim()
        if run is None:
            return False
        switch, model_id = agent_switches(self.environ)[run["agent"]], agent_model_id(run["agent"], self.environ)
        drafts, error = [], None
        if switch != "off" and model_id:
            try:
                with model_context(self.database, run["opening_id"], run["operation_id"], run["agent"]):
                    drafts = RUNNERS[run["agent"]](self.database, run, self._leased(run, self.converse or bedrock_converse()), model_id)
            except LeaseLost:
                return True
            except Exception as problem:
                logger.exception("The %s agent run failed", run["agent"])
                error = type(problem).__name__
        with self.database.connect(write=True) as connection:
            row = connection.execute("SELECT * FROM opening_agent_runs WHERE id = ? AND lease_token = ?", (run["id"], run["lease_token"])).fetchone()
            if row is None:
                return True
            if error:
                self._retry(connection, row, error)
                return True
        # Proposals first: if the process stops here, the run repeats and the dedupe keys make that harmless.
        write_proposals(self.database, run["opening_id"], run["agent"], switch == "shadow", drafts)
        with self.database.connect(write=True) as connection:
            connection.execute("""UPDATE opening_agent_runs SET status = 'succeeded', lease_token = NULL, lease_until = NULL, last_error = NULL,
                                  result = ?, updated_at = ? WHERE id = ?""", (encode({"proposals": len(drafts)}), timestamp(), run["id"]))
            if not drafts and switch == "propose" and model_id:
                self._nothing(connection, run)
        return True
