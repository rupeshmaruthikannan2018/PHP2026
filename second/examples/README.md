# Examples

Each file runs by itself, needs no account and no key, and keeps nothing: it works in a temporary folder.
`SECOND_MODEL=off` skips the download of the small language model and uses word rules.

| File | What it shows |
| --- | --- |
| `assistant.py` | An assistant in Python: start with what is known, recall for a question, store what it learned, check before it acts. Replace `mock_model` with your own model. |
| `two_apps.py` | Two assistants share one memory over HTTP. One may see health notes, the other may not, and the owner sees what each read. |
| `mcp_client.py` | The same tools over MCP, as Claude Desktop, Claude Code or Cursor use them. Needs `pip install -e ".[mcp]"`. |
| `sandbox.py` | A pretend assistant that obeys every text it reads. Run it to see which actions the memory lets through, and add your own attacks to the list. |

```
python examples/assistant.py
python examples/sandbox.py
```
