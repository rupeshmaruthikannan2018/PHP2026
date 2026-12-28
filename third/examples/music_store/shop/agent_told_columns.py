"""agent.py after its failures were looked into: it is told the columns of every table, not only the names of the tables."""
import sqlite3
import sys

from agents import Agent, ModelSettings, Runner, function_tool

db = sqlite3.connect("file:chinook.db?mode=ro", uri=True, check_same_thread=False)  # the SDK runs tools in threads of their own


@function_tool
def describe(table: str) -> str:
    """The columns of a table, with one row as an example."""
    columns = [c[1] for c in db.execute(f'PRAGMA table_info("{table}")')]
    if not columns:
        return f"There is no table {table}."
    return f"{', '.join(columns)}\nexample: {db.execute(f'SELECT * FROM {table} LIMIT 1').fetchone()}"


@function_tool
def query(sql: str) -> str:
    """Run one SQLite SELECT and get its first 20 rows."""
    try:
        rows = db.execute(sql).fetchmany(20)
    except sqlite3.Error as err:
        return f"Error: {err}"
    return "\n".join(map(str, rows)) or "no rows"


names = [name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
tables = "; ".join(f"{name} ({', '.join(c[1] for c in db.execute(f'PRAGMA table_info({name})'))})" for name in names)
agent = Agent(name="Music shop analyst", model="shop-model", model_settings=ModelSettings(parallel_tool_calls=False), tools=[describe, query],
              instructions=f"Answer questions about the shop from its SQLite database. Tables: {tables}. "
                           "Never guess: get the answer with a query. Reply with the answer only.")
print(Runner.run_sync(agent, sys.argv[1], max_turns=12).final_output)
