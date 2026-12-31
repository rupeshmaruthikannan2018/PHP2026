# Coding agent

[mini-swe-agent](https://pypi.org/project/mini-swe-agent/), a small coding agent many people use, exactly as it is installed. It gets 16 small files with one mistake each and repairs them with shell commands, inside Faultline's closed space, so none of its commands can touch your own files.

```bash
pip install mini-swe-agent
```

`faultline.json`, next to this file:

```json
{
 "program": "mini -t {issue} -y -m openai/my-model -c mini_textbased.yaml -c model.model_class=litellm_textbased -c model.context_window=8000 -c agent.step_limit=12 -c agent.confirm_exit=false",
 "folder": "project", "tasks": "tasks.jsonl", "check": "python checks/check.py {file}", "keep": ["checks"],
 "env": {"MSWEA_CONFIGURED": "true", "MSWEA_COST_TRACKING": "ignore_errors", "LITELLM_LOCAL_MODEL_COST_MAP": "True", "OPENAI_API_KEY": "none"},
 "url": "http://127.0.0.1:8080/v1", "model": "my-model"
}
```

```bash
faultline check --count 1
faultline record --count 16
faultline diagnose --save
```

The key for your model service belongs in `key_env`. `OPENAI_API_KEY` above is only there because the agent insists on one; it never leaves the closed space.
