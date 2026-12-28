# Music store

An agent that knows nothing about Faultline: an OpenAI Agents SDK program with two tools, on the public Chinook sales database.

```bash
pip install openai-agents
curl -L -o shop/chinook.db https://raw.githubusercontent.com/lerocha/chinook-database/master/ChinookDatabase/DataSources/Chinook_Sqlite.sqlite
python make_tasks.py shop/chinook.db 40 > tasks.jsonl
faultline init --program "python agent.py {question}" --folder shop --tasks tasks.jsonl --url http://127.0.0.1:8080/v1 --model my-model
faultline check --count 3
faultline record --count 20
faultline diagnose --save
faultline compare --start 20 --count 20 --to-program "python agent_told_columns.py {question}"
```

`shop/agent_told_columns.py` is the same agent after its failures were looked into. What came out is in the main README.
